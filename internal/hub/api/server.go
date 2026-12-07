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
	"os"
	"path"
	"path/filepath"
	"strings"
	"sync"

	"github.com/dengyie/agent-fleet/internal/hub/artifacts"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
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
	assistant  *assistant.Service
	muse       *muse.Service
	monitor    *monitor.Manager
	notifier   *monitor.Notifier
	mcp        *mcp.Service
	nonceCache *protocol.NonceCache
	buildInfo  BuildInfo
	logger     *slog.Logger
	mux        *http.ServeMux

	msgTokenMu sync.Mutex
	msgTokens  map[string]sendMessageResponse
	drainLocks sync.Map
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
		cfg:        deps.Config,
		store:      deps.Store,
		keyRing:    deps.KeyRing,
		hubPrivKey: deps.HubPrivKey,
		hubPubKey:  deps.HubPubKey,
		nodeHub:    deps.NodeHub,
		broker:     deps.Broker,
		artifacts:  deps.Artifacts,
		workflow:   deps.Workflow,
		assistant:  deps.Assistant,
		muse:       deps.Muse,
		monitor:    deps.Monitor,
		notifier:   deps.Notifier,
		mcp:        deps.MCP,
		nonceCache: protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces),
		buildInfo:  deps.BuildInfo,
		logger:     deps.Logger,
		mux:        http.NewServeMux(),
		msgTokens:  make(map[string]sendMessageResponse),
	}
	if s.workflow == nil {
		s.workflow = workflow.NewEngine(s.store, s, s.broker)
	}
	if s.assistant == nil {
		s.assistant = assistant.NewService(assistant.ServiceConfig{
			Store:      s.store,
			KeyRing:    s.keyRing,
			Dispatcher: s,
			Workflows:  s,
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
		if s.mcp == nil {
			s.mcp = mcp.NewService(s.store, s.keyRing)
		}
	} else if s.mcp == nil {
		s.mcp = mcp.NewService(s.store, nil)
	}
	s.registerRoutes()
	return s, nil
}

// SetArtifacts sets the artifact store used by artifact HTTP handlers.
func (s *Server) SetArtifacts(a *artifacts.Store) {
	s.artifacts = a
}

// SetWorkflow sets the workflow engine used by workflow HTTP and WebSocket handlers.
func (s *Server) SetWorkflow(w *workflow.Engine) {
	s.workflow = w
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
	s.notifier = n
}

// SetMCP sets the MCP service used by MCP HTTP handlers.
func (s *Server) SetMCP(m *mcp.Service) {
	s.mcp = m
}

// DispatchStep implements workflow.Dispatcher by delegating to DispatchWorkflowStep.
func (s *Server) DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	return s.DispatchWorkflowStep(ctx, job, step, promptWithContext)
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

	s.tryDispatchCommandCtx(ctx, cmdRec)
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
		s.broker.Publish("session.updated", sess)
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		return "queued:" + item.ID, nil
	}
	if sess.NodeID == "" {
		return "", errors.New("session has no target node")
	}

	argsBytes, err := json.Marshal(protocol.SessionSendArgs{
		SessionID:   sess.ID,
		NativeID:    sess.NativeID,
		Engine:      sess.Engine,
		Project:     sess.Project,
		Text:        text,
		AccountSlot: sess.AccountSlot,
		WorkDir:     sess.WorkDir,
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
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, sess.LastSeq); err == nil {
			markedRunning = true
			if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
				s.broker.Publish("session.updated", updated)
			}
		}
	}

	dispatched := s.tryDispatchCommandCtx(ctx, cmdRec)
	if !dispatched && markedRunning {
		_ = s.store.UpdateSessionStatus(ctx, sess.ID, prevStatus, sess.LastSeq)
		if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
			s.broker.Publish("session.updated", updated)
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
	s.mux.ServeHTTP(w, r)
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
	s.mux.Handle("POST /api/v1/nodes/enroll-token", adminWrap(s.handleCreateEnrollToken))
	s.mux.Handle("POST /api/v1/nodes/{id}/upgrade", adminWrap(s.handleUpgradeNode))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/refresh-quota", authWrap(s.handleRefreshNodeAGYQuota))
	s.mux.Handle("POST /api/v1/nodes/{id}/agy/group", authWrap(s.handleSetNodeAGYGroup))
	s.mux.Handle("DELETE /api/v1/nodes/{id}", adminWrap(s.handleDeleteNode))

	// Operator session & search endpoints.
	s.mux.Handle("GET /api/v1/sessions", authWrap(s.handleListSessions))
	s.mux.Handle("POST /api/v1/sessions", authWrap(s.handleCreateSession))
	s.mux.Handle("GET /api/v1/sessions/search", authWrap(s.handleSearchSessions))
	s.mux.Handle("GET /api/v1/sessions/{id}", authWrap(s.handleGetSession))
	s.mux.Handle("GET /api/v1/sessions/{id}/events", authWrap(s.handleGetSessionEvents))
	s.mux.Handle("POST /api/v1/sessions/{id}/messages", authWrap(s.handleSendSessionMessage))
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
	s.mux.Handle("POST /api/v1/sessions/{id}/approve", authWrap(s.handleApproveSession))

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
	s.mux.Handle("PUT /api/v1/settings/models", authWrap(s.handlePutModelSettings))

	// Phase 2 Workflow orchestration endpoints.
	s.mux.Handle("GET /api/v1/workflows", authWrap(s.handleListWorkflows))
	s.mux.Handle("POST /api/v1/workflows", authWrap(s.handleCreateWorkflow))
	s.mux.Handle("GET /api/v1/workflows/{id}", authWrap(s.handleGetWorkflow))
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

	// Phase 3 Usage Analytics and MCP endpoints.
	s.mux.Handle("GET /api/v1/usage/summary", authWrap(s.handleGetUsageSummary))
	s.mux.Handle("GET /api/v1/mcp/connectors", authWrap(s.handleListMCPConnectors))
	s.mux.Handle("POST /api/v1/mcp/connectors", adminWrap(s.handleUpsertMCPConnector))
	s.mux.Handle("DELETE /api/v1/mcp/connectors/{id}", adminWrap(s.handleDeleteMCPConnector))
	s.mux.Handle("POST /api/v1/mcp/connectors/{id}/probe", adminWrap(s.handleProbeMCPConnector))
	s.mux.Handle("POST /api/v1/mcp", authWrap(s.handleMCPJSONRPC))

	// Signed agf release distribution endpoints.
	s.mux.HandleFunc("GET /api/v1/releases/agf/{target}/manifest.json", s.handleReleaseManifest)
	s.mux.HandleFunc("GET /api/v1/releases/agf/{target}/binary", s.handleReleaseBinary)

	// System info and realtime SSE stream.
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

	webDir := strings.TrimSpace(s.cfg.WebDir)
	if webDir == "" {
		http.NotFound(w, r)
		return
	}
	indexPath := filepath.Join(webDir, "index.html")
	if info, err := os.Stat(indexPath); err != nil || info.IsDir() {
		http.NotFound(w, r)
		return
	}

	cleanURLPath := path.Clean("/" + r.URL.Path)
	rel := strings.TrimPrefix(cleanURLPath, "/")

	if strings.HasPrefix(cleanURLPath, "/assets/") {
		assetPath := filepath.Join(webDir, filepath.FromSlash(rel))
		info, err := os.Stat(assetPath)
		if err != nil || info.IsDir() {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Cache-Control", "public, max-age=31536000, immutable")
		http.ServeFile(w, r, assetPath)
		return
	}

	if rel != "" && rel != "." && rel != "index.html" {
		candidate := filepath.Join(webDir, filepath.FromSlash(rel))
		if info, err := os.Stat(candidate); err == nil && !info.IsDir() {
			http.ServeFile(w, r, candidate)
			return
		}
	}

	w.Header().Set("Cache-Control", "no-cache")
	http.ServeFile(w, r, indexPath)
}

func (s *Server) baseURL(r *http.Request) string {
	if s.cfg.PublicURL != "" {
		return strings.TrimRight(s.cfg.PublicURL, "/")
	}
	scheme := "http"
	if proto := strings.TrimSpace(r.Header.Get("X-Forwarded-Proto")); proto != "" {
		scheme = strings.Split(proto, ",")[0]
		scheme = strings.TrimSpace(scheme)
	} else if r.TLS != nil {
		scheme = "https"
	}
	host := strings.TrimSpace(r.Header.Get("X-Forwarded-Host"))
	if host != "" {
		host = strings.TrimSpace(strings.Split(host, ",")[0])
	} else {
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
		addr = clientIP(r)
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
