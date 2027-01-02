package hub

import (
	"context"
	"crypto/ed25519"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/artifacts"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/mcp"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/hub/workflow"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maintenanceInterval       = 10 * time.Minute
	maintenanceStartupDelay   = 15 * time.Second
	turnEventRecoveryInterval = 5 * time.Second
	staleNodeCutoff           = 3 * time.Minute
	staleNodeAlertWindow      = 15 * time.Minute
	staleCommandCutoff        = 2 * time.Hour
	staleSessionCutoff        = 30 * time.Minute
	shutdownTimeout           = 10 * time.Second
)

// App encapsulates the Hub runtime lifecycle (store, keyring, signing key, realtime broker, HTTP/WS server).
type App struct {
	cfg           *config.Config
	store         *store.Store
	keyRing       *hubcrypto.KeyRing
	hubPubKey     ed25519.PublicKey
	hubPrivKey    ed25519.PrivateKey
	nodeHub       *realtime.NodeHub
	broker        *realtime.Broker
	artifactStore *artifacts.Store
	workflow      *workflow.Engine
	assistant     *assistant.Service
	scheduler     *assistant.Scheduler
	muse          *muse.Service
	monitor       *monitor.Manager
	notifier      *monitor.Notifier
	mcp           *mcp.Service
	server        *api.Server
	httpServer    *http.Server
	logger        *slog.Logger
}

// NewApp initializes persistent Hub state and constructs the HTTP/WS server.
func NewApp(cfg *config.Config, buildInfo api.BuildInfo, logger *slog.Logger) (*App, error) {
	if cfg == nil {
		cfg = config.Default()
	}
	cfgCopy := *cfg
	cfgCopy.ApplyDefaults()
	if err := cfgCopy.Validate(); err != nil {
		return nil, err
	}
	if logger == nil {
		logger = slog.Default()
	}

	if err := os.MkdirAll(cfgCopy.DataDir, 0o750); err != nil {
		return nil, fmt.Errorf("create data dir: %w", err)
	}

	st, err := store.Open(cfgCopy.DataDir)
	if err != nil {
		return nil, fmt.Errorf("open store: %w", err)
	}

	cleanupOnErr := true
	defer func() {
		if cleanupOnErr {
			_ = st.Close()
		}
	}()

	keyRingPath := filepath.Join(cfgCopy.DataDir, "hub_aead.key")
	kr, err := hubcrypto.LoadOrCreateKeyRing(keyRingPath)
	if err != nil {
		return nil, fmt.Errorf("load or create keyring: %w", err)
	}

	signingKeyPath := filepath.Join(cfgCopy.DataDir, "hub_signing.key")
	hubPub, hubPriv, err := protocol.LoadOrCreatePrivateKey(signingKeyPath)
	if err != nil {
		return nil, fmt.Errorf("load or create hub signing key: %w", err)
	}

	broker := realtime.NewBroker()
	nodeHub := realtime.NewNodeHub()
	artifactStore := artifacts.NewStore(cfgCopy.ArtifactsDir, st, artifacts.DefaultMaxBytes)
	bridge := &serverBridge{}
	workflowEngine := workflow.NewEngine(st, bridge, broker)
	mcpService := mcp.NewService(st, kr)
	assistantService := assistant.NewService(assistant.ServiceConfig{
		Store:      st,
		KeyRing:    kr,
		Dispatcher: bridge,
		Workflows:  bridge,
		MCP:        mcpService,
	})
	museService := muse.NewService(st, kr, broker)
	notifier := monitor.NewNotifier(monitor.NotifierConfig{
		Store:   st,
		KeyRing: kr,
	})
	monitorManager := monitor.NewManager(monitor.ManagerConfig{
		Store:     st,
		KeyRing:   kr,
		Broker:    broker,
		Notifier:  notifier,
		Inspector: bridge,
	})

	srv, err := api.NewServer(api.ServerDependencies{
		Config:     &cfgCopy,
		Store:      st,
		KeyRing:    kr,
		HubPrivKey: hubPriv,
		HubPubKey:  hubPub,
		NodeHub:    nodeHub,
		Broker:     broker,
		Artifacts:  artifactStore,
		Workflow:   workflowEngine,
		Assistant:  assistantService,
		Muse:       museService,
		Monitor:    monitorManager,
		Notifier:   notifier,
		MCP:        mcpService,
		BuildInfo:  buildInfo,
		Logger:     logger,
	})
	if err != nil {
		return nil, fmt.Errorf("create api server: %w", err)
	}
	bridge.server = srv
	srv.AttachWorkflowTerminalHook()

	scheduler := assistant.NewScheduler(assistant.SchedulerConfig{
		Store:       st,
		Assistant:   assistantService,
		Workflows:   srv,
		NodeCommand: srv,
	})

	httpSrv := &http.Server{
		Addr:              cfgCopy.Listen,
		Handler:           srv,
		ReadHeaderTimeout: 15 * time.Second,
	}

	cleanupOnErr = false
	return &App{
		cfg:           &cfgCopy,
		store:         st,
		keyRing:       kr,
		hubPubKey:     hubPub,
		hubPrivKey:    hubPriv,
		nodeHub:       nodeHub,
		broker:        broker,
		artifactStore: artifactStore,
		workflow:      workflowEngine,
		assistant:     assistantService,
		scheduler:     scheduler,
		muse:          museService,
		monitor:       monitorManager,
		notifier:      notifier,
		mcp:           mcpService,
		server:        srv,
		httpServer:    httpSrv,
		logger:        logger,
	}, nil
}

// Store returns the underlying SQLite Store.
func (a *App) Store() *store.Store { return a.store }

// Server returns the underlying HTTP/WS API server.
func (a *App) Server() *api.Server { return a.server }

// NodeHub returns the connected node WebSocket registry.
func (a *App) NodeHub() *realtime.NodeHub { return a.nodeHub }

// Broker returns the SSE event broker.
func (a *App) Broker() *realtime.Broker { return a.broker }

// HubPublicKey returns the Hub's Ed25519 public key.
func (a *App) HubPublicKey() ed25519.PublicKey { return a.hubPubKey }

// ArtifactStore returns the Hub's content-addressed artifact store.
func (a *App) ArtifactStore() *artifacts.Store { return a.artifactStore }

// Workflow returns the Hub's DAG workflow orchestration engine.
func (a *App) Workflow() *workflow.Engine { return a.workflow }

// Assistant returns the Hub Assistant LLM service.
func (a *App) Assistant() *assistant.Service { return a.assistant }

// Scheduler returns the Hub cron scheduler.
func (a *App) Scheduler() *assistant.Scheduler { return a.scheduler }

// Muse returns the Hub Muse integration service.
func (a *App) Muse() *muse.Service { return a.muse }

// Monitor returns the Hub service health monitor manager.
func (a *App) Monitor() *monitor.Manager { return a.monitor }

// MCP returns the Hub MCP server and connector service.
func (a *App) MCP() *mcp.Service { return a.mcp }

// Run starts background cache eviction and serves HTTP/WebSocket traffic until ctx is canceled.
func (a *App) Run(ctx context.Context) error {
	ln, err := net.Listen("tcp", a.cfg.Listen)
	if err != nil {
		return fmt.Errorf("listen %s: %w", a.cfg.Listen, err)
	}

	maintCtx, cancelMaint := context.WithCancel(ctx)
	defer cancelMaint()
	runCtx, cancelRun := context.WithCancel(ctx)
	defer cancelRun()
	a.httpServer.BaseContext = func(net.Listener) context.Context {
		return runCtx
	}

	if recovered, recoverErr := a.server.RepairPendingTurnEvents(maintCtx); recoverErr != nil {
		a.logger.Warn("turn event recovery on startup was incomplete", "recovered", recovered, "err", recoverErr)
	} else if recovered > 0 {
		a.logger.Info("recovered pending turn events on startup", "count", recovered)
	}
	var bgWG sync.WaitGroup
	bgWG.Add(1)
	go func() {
		defer bgWG.Done()
		a.turnEventRecoveryLoop(maintCtx)
	}()
	bgWG.Add(1)
	go func() {
		defer bgWG.Done()
		a.maintenanceLoop(maintCtx)
	}()
	if a.scheduler != nil {
		bgWG.Add(1)
		go func() {
			defer bgWG.Done()
			if schedErr := a.scheduler.Run(maintCtx); schedErr != nil && !errors.Is(schedErr, context.Canceled) {
				a.logger.Warn("assistant scheduler stopped", "err", schedErr)
			}
		}()
	}
	if a.monitor != nil {
		bgWG.Add(1)
		go func() {
			defer bgWG.Done()
			if monErr := a.monitor.Run(maintCtx); monErr != nil && !errors.Is(monErr, context.Canceled) {
				a.logger.Warn("monitor manager stopped", "err", monErr)
			}
		}()
	}
	if a.muse != nil {
		bgWG.Add(1)
		go func() {
			defer bgWG.Done()
			a.muse.RunAutoApprovalWorker(maintCtx, 5*time.Second)
		}()
	}

	errCh := make(chan error, 1)
	go func() {
		a.logger.Info("fleet-hub listening", "addr", ln.Addr().String(), "data_dir", a.cfg.DataDir)
		if serveErr := a.httpServer.Serve(ln); serveErr != nil && !errors.Is(serveErr, http.ErrServerClosed) {
			errCh <- serveErr
		}
		close(errCh)
	}()

	select {
	case <-ctx.Done():
		a.logger.Info("fleet-hub shutting down")
		cancelMaint()
		cancelRun()
		a.server.BeginShutdown()
		a.httpServer.SetKeepAlivesEnabled(false)
		a.broker.CloseAll()
		a.nodeHub.CloseAll()
		shutCtx, cancelShut := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancelShut()
		if err := a.httpServer.Shutdown(shutCtx); err != nil {
			a.logger.Warn("http server shutdown error", "err", err)
		}
		if err := a.server.WaitNodeWS(shutCtx); err != nil {
			a.logger.Warn("timed out waiting for node websockets", "err", err)
		}
		if err := waitGroupWithContext(&bgWG, shutCtx); err != nil {
			a.logger.Warn("timed out waiting for background loops", "err", err)
		}
		return a.store.Close()
	case serveErr := <-errCh:
		cancelMaint()
		cancelRun()
		a.server.BeginShutdown()
		a.httpServer.SetKeepAlivesEnabled(false)
		a.broker.CloseAll()
		a.nodeHub.CloseAll()
		waitCtx, waitCancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer waitCancel()
		_ = a.server.WaitNodeWS(waitCtx)
		_ = waitGroupWithContext(&bgWG, waitCtx)
		_ = a.store.Close()
		return serveErr
	}
}

func waitGroupWithContext(wg *sync.WaitGroup, ctx context.Context) error {
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	select {
	case <-done:
		return nil
	case <-ctx.Done():
		return ctx.Err()
	}
}

// Close closes the Hub's store and active node connections.
func (a *App) Close() error {
	if a == nil {
		return nil
	}
	if a.server != nil {
		a.server.BeginShutdown()
	}
	if a.nodeHub != nil {
		a.nodeHub.CloseAll()
	}
	if a.server != nil {
		waitCtx, cancel := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancel()
		_ = a.server.WaitNodeWS(waitCtx)
	}
	if a.store != nil {
		return a.store.Close()
	}
	return nil
}

func (a *App) maintenanceLoop(ctx context.Context) {
	startupTimer := time.NewTimer(maintenanceStartupDelay)
	select {
	case <-ctx.Done():
		startupTimer.Stop()
		return
	case <-startupTimer.C:
		a.runMaintenanceOnce(ctx)
	}

	ticker := time.NewTicker(maintenanceInterval)
	defer ticker.Stop()

	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			a.runMaintenanceOnce(ctx)
		}
	}
}

func (a *App) turnEventRecoveryLoop(ctx context.Context) {
	runTurnEventRecoveryLoop(ctx, turnEventRecoveryInterval, func(loopCtx context.Context) {
		if a.server == nil {
			return
		}
		recoveryCtx, cancel := context.WithTimeout(loopCtx, 2*time.Minute)
		defer cancel()
		recovered, err := a.server.RepairPendingTurnEvents(recoveryCtx)
		if err != nil {
			if loopCtx.Err() == nil {
				a.logger.Warn("turn event recovery failed", "recovered", recovered, "err", err)
			}
		} else if recovered > 0 {
			a.logger.Info("recovered pending turn events", "count", recovered)
		}
	})
}

func runTurnEventRecoveryLoop(ctx context.Context, interval time.Duration, runRecovery func(context.Context)) {
	if interval <= 0 {
		interval = turnEventRecoveryInterval
	}
	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			if ctx.Err() != nil {
				return
			}
			runRecovery(ctx)
		}
	}
}

func (a *App) runMaintenanceOnce(ctx context.Context) {
	evictCtx, cancel := context.WithTimeout(ctx, 2*time.Minute)
	defer cancel()

	if deleted, err := a.store.EvictCache(
		evictCtx,
		a.cfg.CacheMaxAge(),
		a.cfg.CacheMaxEventsPerSession,
		a.cfg.CacheMaxBytes,
	); err != nil {
		a.logger.Warn("cache eviction failed", "err", err)
	} else if deleted > 0 {
		a.logger.Info("evicted cached transcript events", "deleted", deleted)
	}

	now := time.Now().UTC()
	if expired, err := a.store.DeleteExpiredUserSessions(evictCtx, now); err != nil {
		a.logger.Warn("expired user session cleanup failed", "err", err)
	} else if expired > 0 {
		a.logger.Info("cleaned expired user sessions", "deleted", expired)
	}

	if a.artifactStore != nil {
		if removed, err := a.artifactStore.RunGC(evictCtx, now); err != nil {
			a.logger.Warn("artifact GC failed", "err", err)
		} else if removed > 0 {
			a.logger.Info("cleaned expired artifact blobs", "removed", removed)
		}
	}

	if pruned, err := a.store.PruneCoreTables(evictCtx, now); err != nil {
		a.logger.Warn("core table pruning failed", "err", err)
	} else if pruned > 0 {
		a.logger.Info("pruned expired core table records", "affected", pruned)
	}
	if a.server != nil {
		if repaired, err := a.server.RepairPendingSessionMessageProjections(evictCtx); err != nil {
			a.logger.Warn("session message projection repair failed", "err", err)
		} else if repaired > 0 {
			a.logger.Info("repaired session message transcript projections", "completed", repaired)
		}
	}

	a.reconcileStaleNodes(evictCtx, now)
	a.reconcileStaleCommands(evictCtx, now)
	a.reconcileStaleSessions(evictCtx, now)
	if err := a.store.CheckpointCoreWAL(evictCtx); err != nil {
		a.logger.Warn("core WAL checkpoint failed", "err", err)
	}
}

func (a *App) reconcileStaleNodes(ctx context.Context, now time.Time) {
	if a.store == nil {
		return
	}
	var activeIDs []string
	if a.nodeHub != nil {
		activeIDs = a.nodeHub.OnlineNodeIDs()
	}
	staleNodes, err := a.store.MarkStaleNodesOffline(ctx, activeIDs, now.Add(-staleNodeCutoff))
	if err != nil {
		a.logger.Warn("stale node reconciliation failed", "err", err)
		return
	}
	if len(staleNodes) == 0 {
		return
	}
	a.logger.Info("marked stale nodes offline", "count", len(staleNodes))
	alertAfter := now.Add(-staleNodeAlertWindow)
	for _, node := range staleNodes {
		if a.broker != nil {
			a.broker.Publish("node.updated", map[string]any{
				"id":     node.ID,
				"name":   node.Name,
				"status": "offline",
			})
		}
		if a.notifier != nil && node.LastSeenAt != nil && node.LastSeenAt.After(alertAfter) {
			nodeName := node.Name
			if nodeName == "" {
				nodeName = node.ID
			}
			if err := a.notifier.Notify(ctx, monitor.AlertEvent{
				Kind:       "node.offline",
				Severity:   "warning",
				Title:      fmt.Sprintf("Node %s offline", nodeName),
				Summary:    fmt.Sprintf("Node %s (%s) heartbeat timed out.", nodeName, node.ID),
				NodeID:     node.ID,
				Status:     "offline",
				OccurredAt: now,
			}); err != nil {
				a.logger.Warn("failed to dispatch node offline alert", "node_id", node.ID, "err", err)
			}
		}
	}
}

func (a *App) reconcileStaleCommands(ctx context.Context, now time.Time) {
	if a.store == nil {
		return
	}
	staleIDs, err := a.store.ReconcileStaleCommandsReturningIDs(ctx, now.Add(-staleCommandCutoff))
	if err != nil {
		a.logger.Warn("stale command reconciliation failed", "err", err)
		return
	}
	if len(staleIDs) > 0 {
		a.logger.Info("reconciled stale commands", "count", len(staleIDs))
		if a.workflow != nil {
			for _, cmdID := range staleIDs {
				if _, wfErr := a.workflow.OnCommandResult(ctx, cmdID, "failed", nil, "command timed out without terminal result from node"); wfErr != nil {
					a.logger.Warn("stale command workflow reconciliation failed", "command_id", cmdID, "err", wfErr)
				}
			}
		}
	}
}

func (a *App) reconcileStaleSessions(ctx context.Context, now time.Time) {
	if a.store == nil {
		return
	}
	affected, err := a.store.ReconcileStaleRunningSessions(ctx, now.Add(-staleSessionCutoff))
	if err != nil {
		a.logger.Warn("stale running session reconciliation failed", "err", err)
		return
	}
	if affected > 0 {
		a.logger.Info("reconciled stale running sessions", "count", affected)
		if a.broker != nil {
			a.broker.Publish("session.updated", map[string]any{
				"reconciled": affected,
			})
		}
	}
}

type serverBridge struct {
	server *api.Server
}

func (b *serverBridge) DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	return b.server.DispatchStep(ctx, job, step, promptWithContext)
}

func (b *serverBridge) CancelStep(ctx context.Context, nodeID, commandID, jobID, stepID string) error {
	return b.server.CancelStep(ctx, nodeID, commandID, jobID, stepID)
}

func (b *serverBridge) DispatchSessionMessage(ctx context.Context, sessionID, text string) (string, error) {
	return b.server.DispatchSessionMessage(ctx, sessionID, text)
}

func (b *serverBridge) CreateQuickJob(ctx context.Context, title, nodeID, engine, project, prompt string) (string, error) {
	return b.server.CreateQuickJob(ctx, title, nodeID, engine, project, prompt)
}

func (b *serverBridge) DispatchNodeCommand(ctx context.Context, nodeID string, payload json.RawMessage) error {
	return b.server.DispatchNodeCommand(ctx, nodeID, payload)
}

func (b *serverBridge) InspectService(ctx context.Context, nodeID string, svc store.ServiceRecord) (string, error) {
	return b.server.InspectService(ctx, nodeID, svc)
}
