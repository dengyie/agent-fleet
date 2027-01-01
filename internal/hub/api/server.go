package api

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log/slog"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/artifacts"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	hubsession "github.com/dengyie/agent-fleet/internal/hub/session"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/hub/workflow"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const maxJSONBodyBytes = 1 << 20 // 1 MiB

// BuildInfo carries Hub binary version metadata exposed by /healthz and /api/v1/system/info.
type BuildInfo struct {
	Version   string `json:"version"`
	Commit    string `json:"commit"`
	BuildDate string `json:"build_date"`
}

// ServerDependencies groups the runtime dependencies required by the Hub HTTP/WS API server.
type ServerDependencies struct {
	Config     *config.Config
	Store      *store.Store
	KeyRing    *hubcrypto.KeyRing
	HubPrivKey ed25519.PrivateKey
	HubPubKey  ed25519.PublicKey
	NodeHub    *realtime.NodeHub
	Broker     *realtime.Broker
	Artifacts  *artifacts.Store
	Workflow   *workflow.Engine
	Assistant  *assistant.Service
	Muse       *muse.Service
	Monitor    *monitor.Manager
	Notifier   *monitor.Notifier
	MCP        *mcp.Service
	BuildInfo  BuildInfo
	Logger     *slog.Logger
}

// Server serves the Hub REST API, SSE stream, Node WebSocket endpoint, and optional SPA static files.
type Server struct {
	cfg        *config.Config
	store      *store.Store
	keyRing    *hubcrypto.KeyRing
	hubPrivKey ed25519.PrivateKey
	hubPubKey  ed25519.PublicKey
	nodeHub    *realtime.NodeHub
	broker     *realtime.Broker
	artifacts  *artifacts.Store
	workflow   *workflow.Engine
	sessions   *hubsession.Service
	assistant  *assistant.Service
	muse       *muse.Service
	monitor    *monitor.Manager
	notifier   *monitor.Notifier
	mcp        *mcp.Service
	nonceCache *protocol.NonceCache
	buildInfo  BuildInfo
	logger     *slog.Logger
	mux        *http.ServeMux

	drainLocks *keyedLockMap

	securityTelemetryMu sync.Mutex
	securityTelemetryAt map[string]time.Time

	rateLimitMu sync.Mutex
	rateLimits  map[string]*rateLimitBucket

	trustedProxies []netip.Prefix

	releaseHashMu sync.RWMutex
	releaseHashes map[string]cachedReleaseHash

	approvalsMu      sync.RWMutex
	pendingApprovals map[string]map[string]protocol.ApprovalRequestPayload
	questionsMu      sync.RWMutex
	pendingQuestions map[string]map[string]pendingQuestion
	terminalsMu      sync.RWMutex
	activeTerminals  map[string]activeTerminalMeta
	notifierMu       sync.RWMutex

	wsShutdownMu sync.Mutex
	shuttingDown bool
	wsWG         sync.WaitGroup

	// Test hook invoked before each entry inside processSessionSyncPayload.
	sessionSyncEntryHook func(ctx context.Context, nodeID string, index int)
}

type keyedLockEntry struct {
	mu   sync.Mutex
	refs int
}

type rateLimitBucket struct {
	windowStart time.Time
	count       int
}

type cachedReleaseHash struct {
	size            int64
	modTimeUnixNano int64
	sha256          string
}

func (s *Server) allowRateLimited(r *http.Request, scope string, limit int, window time.Duration) bool {
	if limit <= 0 || window <= 0 {
		return true
	}
	key := scope + "\x00" + s.requestClientIP(r)
	now := time.Now().UTC()

	s.rateLimitMu.Lock()
	defer s.rateLimitMu.Unlock()
	if s.rateLimits == nil {
		s.rateLimits = make(map[string]*rateLimitBucket)
	}
	if len(s.rateLimits) >= 4096 {
		for k, b := range s.rateLimits {
			if now.Sub(b.windowStart) >= window {
				delete(s.rateLimits, k)
			}
		}
	}
	b, ok := s.rateLimits[key]
	if !ok || now.Sub(b.windowStart) >= window {
		s.rateLimits[key] = &rateLimitBucket{windowStart: now, count: 1}
		return true
	}
	if b.count >= limit {
		return false
	}
	b.count++
	return true
}

type keyedLockMap struct {
	mu      sync.Mutex
	entries map[string]*keyedLockEntry
}

func newKeyedLockMap() *keyedLockMap {
	return &keyedLockMap{entries: make(map[string]*keyedLockEntry)}
}

func (m *keyedLockMap) lock(key string) func() {
	m.mu.Lock()
	entry, ok := m.entries[key]
	if !ok {
		entry = &keyedLockEntry{}
		m.entries[key] = entry
	}
	entry.refs++
	m.mu.Unlock()

	entry.mu.Lock()
	return func() {
		entry.mu.Unlock()
		m.mu.Lock()
		entry.refs--
		if entry.refs <= 0 {
			delete(m.entries, key)
		}
		m.mu.Unlock()
	}
}

// NewServer constructs a configured HTTP/WS API Server and registers all routes.
func NewServer(deps ServerDependencies) (*Server, error) {
	if deps.Config == nil {
		return nil, errors.New("config is required")
	}
	if deps.Store == nil {
		return nil, errors.New("store is required")
	}
	if len(deps.HubPrivKey) != ed25519.PrivateKeySize || len(deps.HubPubKey) != ed25519.PublicKeySize {
		return nil, errors.New("valid hub ed25519 keypair is required")
	}
	if deps.NodeHub == nil {
		deps.NodeHub = realtime.NewNodeHub()
	}
	if deps.Broker == nil {
		deps.Broker = realtime.NewBroker()
	}
	if deps.Logger == nil {
		deps.Logger = slog.Default()
	}
	if deps.BuildInfo.Version == "" {
		deps.BuildInfo.Version = "dev"
	}
	if deps.BuildInfo.Commit == "" {
		deps.BuildInfo.Commit = "none"
	}

	if deps.Artifacts == nil {
		artDir := strings.TrimSpace(deps.Config.ArtifactsDir)
		if artDir == "" && strings.TrimSpace(deps.Config.DataDir) != "" {
			artDir = filepath.Join(deps.Config.DataDir, "artifacts")
		}
		if artDir != "" {
			deps.Artifacts = artifacts.NewStore(artDir, deps.Store, artifacts.DefaultMaxBytes)
		}
	}

	s := &Server{
		cfg:                 deps.Config,
		store:               deps.Store,
		keyRing:             deps.KeyRing,
		hubPrivKey:          deps.HubPrivKey,
		hubPubKey:           deps.HubPubKey,
		nodeHub:             deps.NodeHub,
		broker:              deps.Broker,
		artifacts:           deps.Artifacts,
		workflow:            deps.Workflow,
		assistant:           deps.Assistant,
		muse:                deps.Muse,
		monitor:             deps.Monitor,
		notifier:            deps.Notifier,
		mcp:                 deps.MCP,
		nonceCache:          protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces),
		buildInfo:           deps.BuildInfo,
		logger:              deps.Logger,
		mux:                 http.NewServeMux(),
		drainLocks:          newKeyedLockMap(),
		securityTelemetryAt: make(map[string]time.Time),
		rateLimits:          make(map[string]*rateLimitBucket),
		trustedProxies:      parseTrustedProxies(deps.Config.TrustedProxies),
		releaseHashes:       make(map[string]cachedReleaseHash),
		pendingApprovals:    make(map[string]map[string]protocol.ApprovalRequestPayload),
		pendingQuestions:    make(map[string]map[string]pendingQuestion),
		activeTerminals:     make(map[string]activeTerminalMeta),
	}
	if err := s.restorePendingQuestions(context.Background()); err != nil {
		return nil, fmt.Errorf("restore pending questions: %w", err)
	}
	if err := s.restorePendingApprovals(context.Background()); err != nil {
		return nil, fmt.Errorf("restore pending approvals: %w", err)
	}
	if s.workflow == nil {
		s.workflow = workflow.NewEngine(s.store, s, s.broker)
	}
	if s.mcp == nil {
		s.mcp = mcp.NewService(s.store, s.keyRing)
	}
	sessionService, err := hubsession.NewService(s.store, s, s, sessionPublisher{server: s}, s, []byte(s.hubPrivKey))
	if err != nil {
		return nil, fmt.Errorf("construct session service: %w", err)
	}
	s.sessions = sessionService
	if s.assistant == nil {
		s.assistant = assistant.NewService(assistant.ServiceConfig{
			Store:      s.store,
			KeyRing:    s.keyRing,
			Dispatcher: s,
			Workflows:  s,
			MCP:        s.mcp,
		})
	}
	if s.keyRing != nil {
		if s.muse == nil {
			s.muse = muse.NewService(s.store, s.keyRing, s.broker)
		}
		if s.notifier == nil {
			s.notifier = monitor.NewNotifier(monitor.NotifierConfig{
				Store:   s.store,
				KeyRing: s.keyRing,
			})
		}
		if s.monitor == nil {
			s.monitor = monitor.NewManager(monitor.ManagerConfig{
				Store:     s.store,
				KeyRing:   s.keyRing,
				Broker:    s.broker,
				Notifier:  s.notifier,
				Inspector: s,
			})
		}
	}
	s.AttachWorkflowTerminalHook()
	s.registerRoutes()
	return s, nil
}

func (s *Server) restorePendingQuestions(ctx context.Context) error {
	rows, err := s.store.ListPendingSessionQuestions(ctx)
	if err != nil {
		return err
	}
	for _, row := range rows {
		var req protocol.QuestionRequestPayload
		if err := json.Unmarshal(row.QuestionJSON, &req); err != nil {
			return fmt.Errorf("decode pending question %s/%s: %w", row.SessionID, row.RequestID, err)
		}
		if req.SessionID != row.SessionID || req.RequestID != row.RequestID || row.Generation == "" {
			return fmt.Errorf("invalid pending question identity %s/%s", row.SessionID, row.RequestID)
		}
		s.addPendingQuestion(req, row.Generation)
	}
	return nil
}

// SetArtifacts sets the artifact store used by artifact HTTP handlers.
func (s *Server) SetArtifacts(a *artifacts.Store) {
	s.artifacts = a
}

// SetWorkflow sets the workflow engine used by workflow HTTP and WebSocket handlers.
func (s *Server) SetWorkflow(w *workflow.Engine) {
	s.workflow = w
	s.AttachWorkflowTerminalHook()
}

// AttachWorkflowTerminalHook binds the workflow engine's terminal hook to dispatch alerts via s.notifier.
func (s *Server) AttachWorkflowTerminalHook() {
	if s == nil || s.workflow == nil {
		return
	}
	s.workflow.SetTerminalHook(s.handleWorkflowTerminal)
}

// BeginShutdown stops accepting new node WebSocket connections so active
// connection cleanup handlers can drain before the underlying store is closed.
func (s *Server) BeginShutdown() {
	if s == nil {
		return
	}
	s.wsShutdownMu.Lock()
	s.shuttingDown = true
	s.wsShutdownMu.Unlock()
}

func (s *Server) enterNodeWS() bool {
	if s == nil {
		return false
	}
	s.wsShutdownMu.Lock()
	defer s.wsShutdownMu.Unlock()
	if s.shuttingDown {
		return false
	}
	s.wsWG.Add(1)
	return true
}

func (s *Server) isShuttingDown() bool {
	if s == nil {
		return true
	}
	s.wsShutdownMu.Lock()
	down := s.shuttingDown
	s.wsShutdownMu.Unlock()
	return down
}

func (s *Server) spawnNodeWSTask(fn func()) {
	if !s.enterNodeWS() {
		return
	}
	go func() {
		defer s.wsWG.Done()
		fn()
	}()
}

// WaitNodeWS waits for all active node WebSocket handlers to finish cleanup,
// or returns ctx.Err() if ctx expires first.
func (s *Server) WaitNodeWS(ctx context.Context) error {
	if s == nil {
		return nil
	}
	done := make(chan struct{})
	go func() {
		s.wsWG.Wait()
		close(done)
	}()
	if ctx == nil {
		<-done
		return nil
	}
	select {
	case <-done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

func (s *Server) currentNotifier() *monitor.Notifier {
	if s == nil {
		return nil
	}
	s.notifierMu.RLock()
	n := s.notifier
	s.notifierMu.RUnlock()
	return n
}

func (s *Server) handleWorkflowTerminal(ctx context.Context, job store.JobRecord) {
	notifier := s.currentNotifier()
	if notifier == nil {
		return
	}

	status := strings.ToLower(strings.TrimSpace(job.Status))
	var severity, label string
	switch status {
	case "succeeded":
		severity = "info"
		label = "成功"
	case "failed":
		severity = "error"
		label = "失败"
	case "cancelled":
		severity = "warning"
		label = "已取消"
	default:
		return
	}

	title := strings.TrimSpace(job.Title)
	if title == "" {
		title = job.ID
	}

	var summaryParts []string
	if errMsg := strings.TrimSpace(job.Error); errMsg != "" {
		summaryParts = append(summaryParts, errMsg)
	}
	if job.NodeID != "" {
		summaryParts = append(summaryParts, "node="+job.NodeID)
	}
	if job.Kind != "" {
		summaryParts = append(summaryParts, "kind="+job.Kind)
	}
	summary := protocol.RedactText(strings.Join(summaryParts, " · "))

	var linkURL string
	if pub := strings.TrimSpace(s.cfg.PublicURL); pub != "" {
		linkURL = strings.TrimRight(pub, "/") + "/workflows"
	}

	ev := monitor.AlertEvent{
		Kind:       "workflow." + status,
		Severity:   severity,
		Title:      fmt.Sprintf("工作流%s: %s", label, title),
		Summary:    summary,
		JobID:      job.ID,
		NodeID:     job.NodeID,
		Status:     status,
		LinkURL:    linkURL,
		OccurredAt: time.Now().UTC(),
	}
	if err := notifier.Notify(ctx, ev); err != nil {
		s.logger.Warn("failed to dispatch workflow terminal notification", "job_id", job.ID, "status", status, "err", err)
	}
}

// SetAssistant sets the assistant service used by assistant HTTP handlers.
func (s *Server) SetAssistant(a *assistant.Service) {
	s.assistant = a
}

// SetMuse sets the Muse service used by Muse HTTP handlers.
func (s *Server) SetMuse(m *muse.Service) {
	s.muse = m
}

// SetMonitor sets the monitor manager used by service monitoring HTTP and WS handlers.
func (s *Server) SetMonitor(m *monitor.Manager) {
	s.monitor = m
}

// SetNotifier sets the monitor notifier used by notification test HTTP handlers.
func (s *Server) SetNotifier(n *monitor.Notifier) {
	s.notifierMu.Lock()
	s.notifier = n
	s.notifierMu.Unlock()
}

// SetMCP sets the MCP service used by MCP HTTP handlers and the Hub Assistant.
func (s *Server) SetMCP(m *mcp.Service) {
	s.mcp = m
	if s.assistant != nil {
		s.assistant.SetMCP(m)
	}
}

// DispatchStep implements workflow.Dispatcher by delegating to DispatchWorkflowStep.
func (s *Server) DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	return s.DispatchWorkflowStep(ctx, job, step, promptWithContext)
}

// CancelStep implements workflow.Dispatcher by dispatching a signed workflow.cancel_step command.
func (s *Server) CancelStep(ctx context.Context, nodeID, commandID, jobID, stepID string) error {
	nodeID = strings.TrimSpace(nodeID)
	commandID = strings.TrimSpace(commandID)
	if nodeID == "" || commandID == "" {
		return nil
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return fmt.Errorf("target node %q: %w", nodeID, err)
	}

	argsBytes, err := json.Marshal(protocol.WorkflowCancelStepArgs{
		CommandID: commandID,
		JobID:     jobID,
		StepID:    stepID,
	})
	if err != nil {
		return fmt.Errorf("marshal workflow.cancel_step args: %w", err)
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "wf-cancel-" + stepID + "-" + uuid.NewString(),
		NodeID:      nodeID,
		Action:      "workflow.cancel_step",
		Args:        argsBytes,
		Status:      "pending",
	})
	if err != nil {
		return err
	}

	s.tryDispatchCommandCtx(ctx, cmdRec)
	return nil
}

// DispatchWorkflowStep persists and dispatches a signed workflow.run_step command to the target node.
func (s *Server) DispatchWorkflowStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	nodeID := strings.TrimSpace(step.NodeID)
	if nodeID == "" {
		nodeID = strings.TrimSpace(job.NodeID)
	}
	if nodeID == "" {
		return "", errors.New("workflow step requires target node_id")
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return "", fmt.Errorf("target node %q: %w", nodeID, err)
	}

	stepArgs := map[string]any{
		"job_id":   job.ID,
		"step_id":  step.ID,
		"step_key": step.StepKey,
		"engine":   step.Engine,
		"project":  step.Project,
		"prompt":   promptWithContext,
	}
	if job.SessionID != "" {
		stepArgs["session_id"] = job.SessionID
	}
	argsBytes, err := json.Marshal(stepArgs)
	if err != nil {
		return "", fmt.Errorf("marshal workflow.run_step args: %w", err)
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          strings.TrimSpace(step.CommandID),
		ClientToken: "wf-step-" + step.ID + "-" + uuid.NewString(),
		NodeID:      nodeID,
		SessionID:   job.SessionID,
		Action:      "workflow.run_step",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   job.CreatedBy,
	})
	if err != nil {
		return "", err
	}

	if !s.tryDispatchCommandCtx(ctx, cmdRec) {
		return cmdRec.ID, fmt.Errorf("failed to dispatch workflow step to node %q: %w", nodeID, realtime.ErrNodeOffline)
	}
	return cmdRec.ID, nil
}

// CreateQuickJob implements assistant.WorkflowCreator by creating and starting a single-task workflow job.
func (s *Server) CreateQuickJob(ctx context.Context, title, nodeID, engine, project, prompt string) (string, error) {
	if s.workflow == nil {
		return "", errors.New("workflow engine is not configured")
	}
	job, _, err := s.workflow.CreateAndStartJob(ctx, workflow.CreateJobRequest{
		Title:   title,
		Kind:    workflow.KindTask,
		NodeID:  nodeID,
		Engine:  engine,
		Project: project,
		Prompt:  prompt,
	})
	if err != nil {
		return "", err
	}
	return job.ID, nil
}

// DispatchSessionMessage implements assistant.CommandDispatcher by sending or queueing an instruction to an agent session.
func (s *Server) DispatchSessionMessage(ctx context.Context, sessionID, text string) (string, error) {
	sessionID = strings.TrimSpace(sessionID)
	text = strings.TrimSpace(text)
	if sessionID == "" {
		return "", errors.New("session_id is required")
	}
	if text == "" {
		return "", errors.New("text is required")
	}

	sess, err := s.store.GetSession(ctx, sessionID)
	if err != nil {
		return "", err
	}
	if sess.Status == protocol.StatusRunning {
		item, err := s.store.EnqueuePrompt(ctx, store.PromptQueueItem{
			SessionID: sess.ID,
			Prompt:    text,
			Status:    "queued",
		})
		if err != nil {
			return "", err
		}
		s.broker.Publish("session.updated", toSessionDTO(sess))
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		return "queued:" + item.ID, nil
	}
	if sess.NodeID == "" {
		return "", errors.New("session has no target node")
	}

	lastSeq, err := s.appendUserMessageEvent(ctx, sess.ID, text)
	if err != nil {
		s.logger.Warn("failed to append user message event", "session_id", sess.ID, "err", err)
		lastSeq = sess.LastSeq
	}

	argsBytes, err := json.Marshal(protocol.SessionSendArgs{
		SessionID:                  sess.ID,
		NativeID:                   sess.NativeID,
		Engine:                     sess.Engine,
		Project:                    sess.Project,
		Text:                       text,
		AccountSlot:                sess.AccountSlot,
		AccountSlotExplicit:        sess.AccountSlotExplicit,
		RotationGroup:              sess.RotationGroup,
		Model:                      sess.Model,
		Effort:                     sess.Effort,
		Mode:                       sess.Mode,
		WorkDir:                    sess.WorkDir,
		StartSeq:                   lastSeq,
		EnableBidirectionalControl: true,
	})
	if err != nil {
		return "", err
	}
	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "asst-" + uuid.NewString(),
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
	})
	if err != nil {
		return "", err
	}

	prevStatus := sess.Status
	markedRunning := false
	if s.nodeHub.IsOnline(sess.NodeID) && prevStatus != protocol.StatusRunning {
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, lastSeq); err == nil {
			markedRunning = true
			if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
		}
	}

	dispatched := s.tryDispatchCommandCtx(ctx, cmdRec)
	if !dispatched && markedRunning {
		_ = s.store.UpdateSessionStatus(ctx, sess.ID, prevStatus, lastSeq)
		if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
			s.broker.Publish("session.updated", toSessionDTO(updated))
		}
	}
	return cmdRec.ID, nil
}

// DispatchNodeCommand implements assistant.NodeCommandDispatcher by signing and sending a command to nodeID.
func (s *Server) DispatchNodeCommand(ctx context.Context, nodeID string, payload json.RawMessage) error {
	nodeID = strings.TrimSpace(nodeID)
	if nodeID == "" {
		return errors.New("node_id is required")
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return fmt.Errorf("target node %q: %w", nodeID, err)
	}

	var probe struct {
		Action    string          `json:"action"`
		SessionID string          `json:"session_id"`
		Args      json.RawMessage `json:"args"`
	}
	if len(payload) > 0 {
		if err := json.Unmarshal(payload, &probe); err != nil {
			return fmt.Errorf("invalid node command payload: %w", err)
		}
	}
	action := strings.TrimSpace(probe.Action)
	if action == "" {
		return errors.New("node_command payload requires action")
	}
	args := probe.Args
	if len(args) == 0 {
		args = payload
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "sched-" + uuid.NewString(),
		NodeID:      nodeID,
		SessionID:   strings.TrimSpace(probe.SessionID),
		Action:      action,
		Args:        args,
		Status:      "pending",
	})
	if err != nil {
		return err
	}
	if !s.tryDispatchCommandCtx(ctx, cmdRec) {
		return fmt.Errorf("node %q is offline", nodeID)
	}
	return nil
}

// ServeHTTP implements http.Handler.
func (s *Server) ServeHTTP(w http.ResponseWriter, r *http.Request) {
	setSecurityHeaders(w)
	if s.shouldEnforceCSRFOrigin(r) && !s.isAllowedOrigin(r) {
		writeError(w, http.StatusForbidden, "csrf_origin_mismatch", "cross-origin request blocked")
		return
	}
	s.mux.ServeHTTP(w, r)
}

func setSecurityHeaders(w http.ResponseWriter) {
	h := w.Header()
	h.Set("X-Content-Type-Options", "nosniff")
	h.Set("X-Frame-Options", "DENY")
	h.Set("Referrer-Policy", "same-origin")
	h.Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-src 'self' blob:; frame-ancestors 'none'; base-uri 'self'")
}

func (s *Server) shouldEnforceCSRFOrigin(r *http.Request) bool {
	switch r.Method {
	case http.MethodPost, http.MethodPut, http.MethodPatch, http.MethodDelete:
	default:
		return false
	}
	if !strings.HasPrefix(r.URL.Path, "/api/") {
		return false
	}
	if r.URL.Path == "/api/v1/nodes/enroll" || r.URL.Path == "/api/v1/node/heartbeat" {
		return false
	}
	authHdr := strings.TrimSpace(r.Header.Get("Authorization"))
	if len(authHdr) >= 7 && strings.EqualFold(authHdr[:7], "Bearer ") && strings.HasPrefix(strings.TrimSpace(authHdr[7:]), "af_") {
		return false
	}
	return true
}

func (s *Server) isAllowedOrigin(r *http.Request) bool {
	origin := strings.TrimSpace(r.Header.Get("Origin"))
	if origin == "" {
		return true
	}
	originURL, err := url.Parse(origin)
	if err != nil || originURL.Scheme == "" || originURL.Host == "" {
		return false
	}

	trusted := s.isTrustedProxy(r)
	reqScheme := "http"
	if trusted {
		if proto := strings.TrimSpace(r.Header.Get("X-Forwarded-Proto")); proto != "" {
			reqScheme = strings.TrimSpace(strings.Split(proto, ",")[0])
		} else if r.TLS != nil {
			reqScheme = "https"
		}
	} else if r.TLS != nil {
		reqScheme = "https"
	}

	if r.Host != "" && strings.EqualFold(originURL.Scheme, reqScheme) && strings.EqualFold(originURL.Host, r.Host) {
		return true
	}
	if trusted {
		if fwdHost := strings.TrimSpace(r.Header.Get("X-Forwarded-Host")); fwdHost != "" {
			firstFwd := strings.TrimSpace(strings.Split(fwdHost, ",")[0])
			if firstFwd != "" && strings.EqualFold(originURL.Scheme, reqScheme) && strings.EqualFold(originURL.Host, firstFwd) {
				return true
			}
		}
	}
	if pub := strings.TrimSpace(s.cfg.PublicURL); pub != "" {
		if pubURL, err := url.Parse(pub); err == nil && pubURL.Scheme != "" && pubURL.Host != "" {
			if strings.EqualFold(originURL.Scheme, pubURL.Scheme) && strings.EqualFold(originURL.Host, pubURL.Host) {
				return true
			}
		}
	}
	return false
}

func (s *Server) registerRoutes() {
	requireAuth := auth.RequireAuth(s.store)
	authWrap := func(h http.HandlerFunc) http.Handler {
		return requireAuth(h)
	}
	adminWrap := func(h http.HandlerFunc) http.Handler {
		return requireAuth(auth.RequireAdmin(h))
	}

	s.mux.HandleFunc("GET /healthz", s.handleHealthz)

	// Auth endpoints.
	s.mux.HandleFunc("GET /api/v1/auth/me", s.handleAuthMe)
	s.mux.HandleFunc("POST /api/v1/auth/setup", s.handleAuthSetup)
	s.mux.HandleFunc("POST /api/v1/auth/login", s.handleAuthLogin)
	s.mux.HandleFunc("POST /api/v1/auth/logout", s.handleAuthLogout)
	s.mux.HandleFunc("POST /api/v1/auth/cli/start", s.handleCLIStart)
	s.mux.Handle("GET /api/v1/auth/cli/options", authWrap(s.handleCLIOptions))
	s.mux.Handle("POST /api/v1/auth/cli/approve", authWrap(s.handleCLIApprove))
	s.mux.HandleFunc("POST /api/v1/auth/cli/poll", s.handleCLIPoll)
	s.mux.HandleFunc("POST /api/v1/auth/cli/cancel", s.handleCLICancel)

	// Node enrollment and daemon WS/heartbeat endpoints.
	s.mux.HandleFunc("POST /api/v1/nodes/enroll", s.handleNodeEnroll)
	s.mux.HandleFunc("GET /api/v1/node/ws", s.handleNodeWS)
	s.mux.HandleFunc("POST /api/v1/node/heartbeat", s.handleNodeHeartbeat)

	// Operator node endpoints.
	s.mux.Handle("GET /api/v1/nodes", authWrap(s.handleListNodes))
	s.mux.Handle("GET /api/v1/nodes/{id}", authWrap(s.handleGetNode))
	s.mux.Handle("GET /api/v1/nodes/{id}/capabilities", authWrap(s.handleGetNodeCapabilities))
	s.mux.Handle("GET /api/v1/nodes/{id}/fs", authWrap(s.handleListNodeFS))
	s.mux.Handle("PUT /api/v1/nodes/{id}/projects", adminWrap(s.handleUpdateNodeProjects))
	s.mux.Handle("POST /api/v1/nodes/enroll-token", adminWrap(s.handleCreateEnrollToken))
	s.mux.Handle("POST /api/v1/nodes/{id}/upgrade", adminWrap(s.handleUpgradeNode))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/refresh-quota", authWrap(s.handleRefreshNodeAGYQuota))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/group", authWrap(s.handleSetNodeAGYGroup))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/login/start", adminWrap(s.handleStartNodeAGYLogin))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/login/respond", adminWrap(s.handleRespondNodeAGYLogin))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/login/cancel", adminWrap(s.handleCancelNodeAGYLogin))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/logout", adminWrap(s.handleLogoutNodeAGY))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/slot-config", adminWrap(s.handleSetNodeAGYSlotConfig))
	s.mux.Handle("PUT /api/v1/nodes/{id}/agy/policy", adminWrap(s.handleSetNodeAGYPolicy))
	s.mux.Handle("DELETE /api/v1/nodes/{id}", adminWrap(s.handleDeleteNode))

	// Operator command status endpoint.
	s.mux.Handle("GET /api/v1/commands/{id}", authWrap(s.handleGetCommand))

	// Operator session & search endpoints.
	s.mux.Handle("GET /api/v1/sessions", authWrap(s.handleListSessions))
	s.mux.Handle("POST /api/v1/sessions", authWrap(s.handleCreateSession))
	s.mux.Handle("POST /api/v1/sessions/archive-batch", authWrap(s.handleArchiveSessionsBatch))
	s.mux.Handle("GET /api/v1/sessions/search", authWrap(s.handleSearchSessions))
	s.mux.Handle("GET /api/v1/sessions/{id}", authWrap(s.handleGetSession))
	s.mux.Handle("PATCH /api/v1/sessions/{id}", authWrap(s.handleRenameSession))
	s.mux.Handle("POST /api/v1/sessions/{id}/archive", authWrap(s.handleArchiveSession))
	s.mux.Handle("POST /api/v1/sessions/{id}/worktree/cleanup", authWrap(s.handleCleanupSessionWorktree))
	s.mux.Handle("GET /api/v1/sessions/{id}/events", authWrap(s.handleGetSessionEvents))
	s.mux.Handle("GET /api/v1/sessions/{id}/files", authWrap(s.handleSearchSessionFiles))
	s.mux.Handle("POST /api/v1/sessions/{id}/messages", authWrap(s.handleSendSessionMessage))
	s.mux.Handle("POST /api/v1/sessions/{id}/steer", authWrap(s.handleSteerSession))
	s.mux.Handle("PATCH /api/v1/sessions/{id}/runtime", authWrap(s.handleUpdateSessionRuntime))
	s.mux.Handle("GET /api/v1/sessions/{id}/queue", authWrap(s.handleListQueue))
	s.mux.Handle("POST /api/v1/sessions/{id}/queue", authWrap(s.handleEnqueuePrompt))
	s.mux.Handle("PATCH /api/v1/sessions/{id}/queue/{itemId}", authWrap(s.handleUpdateQueueItem))
	s.mux.Handle("DELETE /api/v1/sessions/{id}/queue/{itemId}", authWrap(s.handleDeleteQueueItem))
	s.mux.Handle("POST /api/v1/sessions/{id}/stop", authWrap(s.handleStopSession))
	s.mux.Handle("GET /api/v1/sessions/{id}/turns", authWrap(s.handleListTurns))
	s.mux.Handle("GET /api/v1/sessions/{id}/comments", authWrap(s.handleListComments))
	s.mux.Handle("POST /api/v1/sessions/{id}/comments", authWrap(s.handleCreateComment))
	s.mux.Handle("PATCH /api/v1/sessions/{id}/comments/{commentId}", authWrap(s.handleUpdateComment))
	s.mux.Handle("POST /api/v1/sessions/{id}/comments/send-to-queue", authWrap(s.handleSendCommentsToQueue))
	s.mux.Handle("GET /api/v1/sessions/{id}/approvals", authWrap(s.handleListSessionApprovals))
	s.mux.Handle("POST /api/v1/sessions/{id}/approve", authWrap(s.handleApproveSession))
	s.mux.Handle("GET /api/v1/sessions/{id}/questions", authWrap(s.handleListSessionQuestions))
	s.mux.Handle("POST /api/v1/sessions/{id}/answer", authWrap(s.handleAnswerSessionQuestion))

	// Session Git workbench & checkpoint revert endpoints.
	s.mux.Handle("GET /api/v1/sessions/{id}/git/status", authWrap(s.handleSessionGitStatus))
	s.mux.Handle("POST /api/v1/sessions/{id}/git/checkout", authWrap(s.handleSessionGitCheckout))
	s.mux.Handle("POST /api/v1/sessions/{id}/git/commit", authWrap(s.handleSessionGitCommit))
	s.mux.Handle("POST /api/v1/sessions/{id}/git/push", authWrap(s.handleSessionGitPush))
	s.mux.Handle("POST /api/v1/sessions/{id}/turns/{turnId}/revert", authWrap(s.handleRevertSessionTurn))
	s.mux.Handle("POST /api/v1/sessions/{id}/git/revert-ref", authWrap(s.handleSessionGitRevertRef))

	// Session interactive terminal broker endpoints.
	s.mux.Handle("POST /api/v1/sessions/{id}/terminals", authWrap(s.handleOpenSessionTerminal))
	s.mux.Handle("GET /api/v1/sessions/{id}/terminals", authWrap(s.handleListSessionTerminals))
	s.mux.Handle("GET /api/v1/terminals/{tid}/snapshot", authWrap(s.handleGetTerminalSnapshot))
	s.mux.Handle("POST /api/v1/terminals/{tid}/input", authWrap(s.handleTerminalInput))
	s.mux.Handle("POST /api/v1/terminals/{tid}/resize", authWrap(s.handleTerminalResize))
	s.mux.Handle("DELETE /api/v1/terminals/{tid}", authWrap(s.handleCloseTerminal))

	// Provider account management (admin-only).
	s.mux.Handle("GET /api/v1/provider-accounts", adminWrap(s.handleListProviderAccounts))
	s.mux.Handle("POST /api/v1/provider-accounts", adminWrap(s.handleUpsertProviderAccount))
	s.mux.Handle("DELETE /api/v1/provider-accounts/{id}", adminWrap(s.handleDeleteProviderAccount))

	// Phase 2 Hub Assistant, memories, schedules, and model settings endpoints.
	s.mux.Handle("GET /api/v1/assistant/sessions", authWrap(s.handleListAssistantSessions))
	s.mux.Handle("POST /api/v1/assistant/sessions", authWrap(s.handleCreateAssistantSession))
	s.mux.Handle("GET /api/v1/assistant/sessions/{id}/messages", authWrap(s.handleListAssistantMessages))
	s.mux.Handle("POST /api/v1/assistant/sessions/{id}/messages", authWrap(s.handleSendAssistantMessage))
	s.mux.Handle("GET /api/v1/memories", authWrap(s.handleListMemories))
	s.mux.Handle("POST /api/v1/memories", authWrap(s.handleUpsertMemory))
	s.mux.Handle("PUT /api/v1/memories/{id}", authWrap(s.handleUpdateMemory))
	s.mux.Handle("DELETE /api/v1/memories/{id}", authWrap(s.handleDeleteMemory))
	s.mux.Handle("GET /api/v1/schedules", authWrap(s.handleListSchedules))
	s.mux.Handle("POST /api/v1/schedules", authWrap(s.handleCreateSchedule))
	s.mux.Handle("PATCH /api/v1/schedules/{id}", authWrap(s.handleUpdateSchedule))
	s.mux.Handle("DELETE /api/v1/schedules/{id}", authWrap(s.handleDeleteSchedule))
	s.mux.Handle("GET /api/v1/settings/models", authWrap(s.handleGetModelSettings))
	s.mux.Handle("PUT /api/v1/settings/models", adminWrap(s.handlePutModelSettings))

	// Phase 2 Workflow orchestration endpoints.
	s.mux.Handle("GET /api/v1/workflows", authWrap(s.handleListWorkflows))
	s.mux.Handle("POST /api/v1/workflows", authWrap(s.handleCreateWorkflow))
	s.mux.Handle("GET /api/v1/workflows/{id}", authWrap(s.handleGetWorkflow))
	s.mux.Handle("GET /api/v1/workflows/{id}/logs", authWrap(s.handleGetWorkflowLogs))
	s.mux.Handle("POST /api/v1/workflows/{id}/accept", authWrap(s.handleAcceptWorkflow))
	s.mux.Handle("POST /api/v1/workflows/{id}/reject", authWrap(s.handleRejectWorkflow))
	s.mux.Handle("POST /api/v1/workflows/{id}/cancel", authWrap(s.handleCancelWorkflow))
	s.mux.Handle("POST /api/v1/workflows/{id}/retry", authWrap(s.handleRetryWorkflow))

	// Phase 2 Artifact endpoints.
	s.mux.Handle("GET /api/v1/artifacts", authWrap(s.handleListArtifacts))
	s.mux.Handle("POST /api/v1/artifacts", authWrap(s.handleUploadArtifact))
	s.mux.Handle("GET /api/v1/artifacts/{id}/preview", authWrap(s.handlePreviewArtifact))
	s.mux.Handle("GET /api/v1/artifacts/{id}/download", authWrap(s.handleDownloadArtifact))

	// Phase 3 Muse integration endpoints.
	s.mux.Handle("GET /api/v1/muse/accounts", authWrap(s.handleListMuseAccounts))
	s.mux.Handle("POST /api/v1/muse/accounts", authWrap(s.handleUpsertMuseAccount))
	s.mux.Handle("PATCH /api/v1/muse/accounts/{id}", authWrap(s.handleUpdateMuseAccount))
	s.mux.Handle("DELETE /api/v1/muse/accounts/{id}", authWrap(s.handleDeleteMuseAccount))
	s.mux.Handle("GET /api/v1/muse/accounts/{id}/sessions", authWrap(s.handleListMuseSessions))
	s.mux.Handle("GET /api/v1/muse/accounts/{id}/sessions/{sid}/messages", authWrap(s.handleGetMuseSessionMessages))
	s.mux.Handle("POST /api/v1/muse/accounts/{id}/sessions/{sid}/messages", authWrap(s.handleSendMuseMessage))
	s.mux.Handle("POST /api/v1/muse/accounts/{id}/sessions/{sid}/stop", authWrap(s.handleStopMuseSession))
	s.mux.Handle("GET /api/v1/muse/accounts/{id}/approvals", authWrap(s.handleListMuseApprovals))
	s.mux.Handle("POST /api/v1/muse/accounts/{id}/approvals/{aid}", authWrap(s.handleDecideMuseApproval))
	s.mux.Handle("GET /api/v1/muse/accounts/{id}/browser/screenshot", authWrap(s.handleGetMuseScreenshot))

	// Phase 3 Service Monitor, Incidents, Alerting, and Komari endpoints.
	s.mux.Handle("GET /api/v1/services", authWrap(s.handleListServices))
	s.mux.Handle("POST /api/v1/services", authWrap(s.handleCreateService))
	s.mux.Handle("PATCH /api/v1/services/{id}", authWrap(s.handleUpdateService))
	s.mux.Handle("DELETE /api/v1/services/{id}", authWrap(s.handleDeleteService))
	s.mux.Handle("POST /api/v1/services/{id}/check", authWrap(s.handleCheckService))
	s.mux.Handle("POST /api/v1/services/{id}/action", authWrap(s.handleServiceAction))
	s.mux.Handle("GET /api/v1/incidents", authWrap(s.handleListIncidents))
	s.mux.Handle("POST /api/v1/incidents/{id}/resolve", authWrap(s.handleResolveIncident))
	s.mux.Handle("GET /api/v1/settings/notifications", adminWrap(s.handleGetNotificationSettings))
	s.mux.Handle("PUT /api/v1/settings/notifications", adminWrap(s.handlePutNotificationSettings))
	s.mux.Handle("POST /api/v1/settings/notifications/test", adminWrap(s.handleTestNotificationSettings))
	s.mux.Handle("GET /api/v1/settings/komari", adminWrap(s.handleGetKomariSettings))
	s.mux.Handle("PUT /api/v1/settings/komari", adminWrap(s.handlePutKomariSettings))
	s.mux.Handle("GET /api/v1/monitor/komari/summary", authWrap(s.handleGetKomariSummary))

	// Phase 3 Usage Analytics, API Keys, and MCP endpoints.
	s.mux.Handle("GET /api/v1/usage/summary", authWrap(s.handleGetUsageSummary))
	s.mux.Handle("GET /api/v1/api-keys", authWrap(s.handleListAPIKeys))
	s.mux.Handle("POST /api/v1/api-keys", authWrap(s.handleCreateAPIKey))
	s.mux.Handle("DELETE /api/v1/api-keys/{id}", authWrap(s.handleDeleteAPIKey))
	s.mux.Handle("GET /api/v1/mcp/connectors", authWrap(s.handleListMCPConnectors))
	s.mux.Handle("POST /api/v1/mcp/connectors", adminWrap(s.handleUpsertMCPConnector))
	s.mux.Handle("DELETE /api/v1/mcp/connectors/{id}", adminWrap(s.handleDeleteMCPConnector))
	s.mux.Handle("POST /api/v1/mcp/connectors/{id}/probe", adminWrap(s.handleProbeMCPConnector))
	s.mux.Handle("POST /api/v1/mcp", authWrap(s.handleMCPJSONRPC))

	// Signed agf release distribution endpoints.
	s.mux.HandleFunc("GET /api/v1/releases/agf/{target}/manifest.json", s.handleReleaseManifest)
	s.mux.HandleFunc("GET /api/v1/releases/agf/{target}/binary", s.handleReleaseBinary)

	// System info and realtime SSE stream.
	s.mux.Handle("GET /api/v1/audit", adminWrap(s.handleListAuditLogs))
	s.mux.Handle("GET /api/v1/system/info", authWrap(s.handleSystemInfo))
	s.mux.Handle("GET /api/v1/stream", authWrap(s.handleStream))

	// Unknown /api/* routes must return JSON 404 rather than SPA index.html.
	s.mux.HandleFunc("/api/", s.handleAPINotFound)

	// Static SPA fallback for non-API routes.
	s.mux.HandleFunc("/", s.handleStaticSPA)
}

func (s *Server) handleHealthz(w http.ResponseWriter, _ *http.Request) {
	writeJSON(w, http.StatusOK, map[string]any{
		"ok":      true,
		"version": s.buildInfo.Version,
	})
}

func (s *Server) handleAPINotFound(w http.ResponseWriter, _ *http.Request) {
	writeError(w, http.StatusNotFound, "not_found", "endpoint not found")
}

func (s *Server) handleStaticSPA(w http.ResponseWriter, r *http.Request) {
	if r.Method != http.MethodGet && r.Method != http.MethodHead {
		writeError(w, http.StatusMethodNotAllowed, "method_not_allowed", "method not allowed")
		return
	}
	if strings.HasPrefix(r.URL.Path, "/api/") {
		s.handleAPINotFound(w, r)
		return
	}
	if strings.Contains(r.URL.Path, `\`) || strings.Contains(r.URL.Path, "..") ||
		strings.Contains(r.URL.RawPath, `\`) || strings.Contains(r.URL.RawPath, "..") {
		http.NotFound(w, r)
		return
	}

	webDir := strings.TrimSpace(s.cfg.WebDir)
	if webDir == "" {
		http.NotFound(w, r)
		return
	}
	absWebDir, err := filepath.Abs(webDir)
	if err != nil {
		http.NotFound(w, r)
		return
	}
	indexPath := filepath.Join(absWebDir, "index.html")
	if info, err := os.Stat(indexPath); err != nil || info.IsDir() {
		http.NotFound(w, r)
		return
	}

	cleanURLPath := path.Clean("/" + r.URL.Path)
	rel := strings.TrimPrefix(cleanURLPath, "/")

	if strings.HasPrefix(cleanURLPath, "/assets/") {
		assetPath, ok := resolveSafeWebFile(absWebDir, rel)
		if !ok {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
		http.ServeFile(w, r, assetPath)
		return
	}

	if rel != "" && rel != "." && rel != "index.html" {
		if candidate, ok := resolveSafeWebFile(absWebDir, rel); ok {
			http.ServeFile(w, r, candidate)
			return
		}
	}

	w.Header().Set("Cache-Control", "no-cache")
	http.ServeFile(w, r, indexPath)
}

func resolveSafeWebFile(absWebDir, rel string) (string, bool) {
	if rel == "" || strings.Contains(rel, `\`) || strings.Contains(rel, "..") {
		return "", false
	}
	candidate := filepath.Join(absWebDir, filepath.FromSlash(rel))
	absCandidate, err := filepath.Abs(candidate)
	if err != nil {
		return "", false
	}
	relCheck, err := filepath.Rel(absWebDir, absCandidate)
	if err != nil || relCheck == ".." || strings.HasPrefix(relCheck, ".."+string(filepath.Separator)) {
		return "", false
	}
	info, err := os.Stat(absCandidate)
	if err != nil || info.IsDir() {
		return "", false
	}
	return absCandidate, true
}

func (s *Server) baseURL(r *http.Request) string {
	if s.cfg.PublicURL != "" {
		return strings.TrimRight(s.cfg.PublicURL, "/")
	}
	trusted := s.isTrustedProxy(r)
	scheme := "http"
	if trusted {
		if proto := strings.TrimSpace(r.Header.Get("X-Forwarded-Proto")); proto != "" {
			scheme = strings.Split(proto, ",")[0]
			scheme = strings.TrimSpace(scheme)
		} else if r.TLS != nil {
			scheme = "https"
		}
	} else if r.TLS != nil {
		scheme = "https"
	}
	var host string
	if trusted {
		if fwd := strings.TrimSpace(r.Header.Get("X-Forwarded-Host")); fwd != "" {
			host = strings.TrimSpace(strings.Split(fwd, ",")[0])
		}
	}
	if host == "" {
		host = r.Host
	}
	if host == "" {
		host = "127.0.0.1:8790"
	}
	return scheme + "://" + host
}

func (s *Server) recordAudit(ctx context.Context, r *http.Request, actor *store.User, action, targetType, targetID string, detail any) {
	var actorID, actorName string
	if actor != nil {
		actorID = actor.ID
		actorName = actor.Username
	}
	var detailJSON json.RawMessage
	if detail != nil {
		if b, err := json.Marshal(detail); err == nil {
			detailJSON = b
		}
	}
	var addr string
	if r != nil {
		addr = s.requestClientIP(r)
	}
	_ = s.store.AppendAudit(ctx, store.AuditEntry{
		ActorID:    actorID,
		ActorName:  actorName,
		Action:     action,
		TargetType: targetType,
		TargetID:   targetID,
		Detail:     detailJSON,
		RemoteAddr: addr,
	})
}

func writeJSON(w http.ResponseWriter, status int, v any) {
	w.Header().Set("Content-Type", "application/json; charset=utf-8")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(v)
}

func writeError(w http.ResponseWriter, status int, code, message string) {
	writeJSON(w, status, map[string]string{
		"error":   code,
		"message": message,
	})
}

func decodeJSON(r *http.Request, dst any) error {
	if r.Body == nil {
		return errors.New("empty request body")
	}
	dec := json.NewDecoder(io.LimitReader(r.Body, maxJSONBodyBytes))
	if err := dec.Decode(dst); err != nil {
		return err
	}
	return nil
}

func decodeOptionalJSON(r *http.Request, dst any) error {
	if r.Body == nil {
		return nil
	}
	raw, err := io.ReadAll(io.LimitReader(r.Body, maxJSONBodyBytes))
	if err != nil {
		return err
	}
	if len(strings.TrimSpace(string(raw))) == 0 {
		return nil
	}
	return json.Unmarshal(raw, dst)
}

func parseTrustedProxies(raw []string) []netip.Prefix {
	defaults := []string{"127.0.0.1/8", "::1/128"}
	out := make([]netip.Prefix, 0, len(defaults)+len(raw))
	for _, entry := range append(defaults, raw...) {
		trimmed := strings.TrimSpace(entry)
		if trimmed == "" {
			continue
		}
		if p, err := netip.ParsePrefix(trimmed); err == nil {
			out = append(out, p)
			continue
		}
		if addr, err := netip.ParseAddr(trimmed); err == nil {
			out = append(out, netip.PrefixFrom(addr.Unmap(), addr.Unmap().BitLen()))
		}
	}
	return out
}

func (s *Server) isTrustedProxy(r *http.Request) bool {
	if r == nil {
		return false
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err != nil {
		host = r.RemoteAddr
	}
	addr, err := netip.ParseAddr(strings.TrimSpace(host))
	if err != nil {
		return false
	}
	addr = addr.Unmap()
	proxies := s.trustedProxies
	if len(proxies) == 0 {
		return addr.IsLoopback()
	}
	for _, p := range proxies {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

func (s *Server) requestClientIP(r *http.Request) string {
	if s.isTrustedProxy(r) {
		if xff := strings.TrimSpace(r.Header.Get("X-Forwarded-For")); xff != "" {
			first := strings.TrimSpace(strings.Split(xff, ",")[0])
			if first != "" {
				return first
			}
		}
		if xri := strings.TrimSpace(r.Header.Get("X-Real-IP")); xri != "" {
			return xri
		}
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err == nil && host != "" {
		return host
	}
	return r.RemoteAddr
}

func clientIP(r *http.Request) string {
	if xff := strings.TrimSpace(r.Header.Get("X-Forwarded-For")); xff != "" {
		first := strings.TrimSpace(strings.Split(xff, ",")[0])
		if first != "" {
			return first
		}
	}
	if xri := strings.TrimSpace(r.Header.Get("X-Real-IP")); xri != "" {
		return xri
	}
	host, _, err := net.SplitHostPort(r.RemoteAddr)
	if err == nil && host != "" {
		return host
	}
	return r.RemoteAddr
}

func randomHex(nBytes int) (string, error) {
	buf := make([]byte, nBytes)
	if _, err := rand.Read(buf); err != nil {
		return "", err
	}
	return hex.EncodeToString(buf), nil
}
