package hub

import (
	"context"
	"crypto/ed25519"
	"errors"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maintenanceInterval = 30 * time.Minute
	shutdownTimeout     = 10 * time.Second
)

// App encapsulates the Hub runtime lifecycle (store, keyring, signing key, realtime broker, HTTP/WS server).
type App struct {
	cfg        *config.Config
	store      *store.Store
	keyRing    *hubcrypto.KeyRing
	hubPubKey  ed25519.PublicKey
	hubPrivKey ed25519.PrivateKey
	nodeHub    *realtime.NodeHub
	broker     *realtime.Broker
	server     *api.Server
	httpServer *http.Server
	logger     *slog.Logger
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

	srv, err := api.NewServer(api.ServerDependencies{
		Config:     &cfgCopy,
		Store:      st,
		KeyRing:    kr,
		HubPrivKey: hubPriv,
		HubPubKey:  hubPub,
		NodeHub:    nodeHub,
		Broker:     broker,
		BuildInfo:  buildInfo,
		Logger:     logger,
	})
	if err != nil {
		return nil, fmt.Errorf("create api server: %w", err)
	}

	httpSrv := &http.Server{
		Addr:              cfgCopy.Listen,
		Handler:           srv,
		ReadHeaderTimeout: 15 * time.Second,
	}

	cleanupOnErr = false
	return &App{
		cfg:        &cfgCopy,
		store:      st,
		keyRing:    kr,
		hubPubKey:  hubPub,
		hubPrivKey: hubPriv,
		nodeHub:    nodeHub,
		broker:     broker,
		server:     srv,
		httpServer: httpSrv,
		logger:     logger,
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

// Run starts background cache eviction and serves HTTP/WebSocket traffic until ctx is canceled.
func (a *App) Run(ctx context.Context) error {
	ln, err := net.Listen("tcp", a.cfg.Listen)
	if err != nil {
		return fmt.Errorf("listen %s: %w", a.cfg.Listen, err)
	}

	maintCtx, cancelMaint := context.WithCancel(ctx)
	defer cancelMaint()
	go a.maintenanceLoop(maintCtx)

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
		shutCtx, cancelShut := context.WithTimeout(context.Background(), shutdownTimeout)
		defer cancelShut()
		if err := a.httpServer.Shutdown(shutCtx); err != nil {
			a.logger.Warn("http server shutdown error", "err", err)
		}
		a.nodeHub.CloseAll()
		return a.store.Close()
	case serveErr := <-errCh:
		cancelMaint()
		a.nodeHub.CloseAll()
		_ = a.store.Close()
		return serveErr
	}
}

// Close closes the Hub's store and active node connections.
func (a *App) Close() error {
	if a == nil {
		return nil
	}
	if a.nodeHub != nil {
		a.nodeHub.CloseAll()
	}
	if a.store != nil {
		return a.store.Close()
	}
	return nil
}

func (a *App) maintenanceLoop(ctx context.Context) {
	a.runMaintenanceOnce(ctx)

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

	if expired, err := a.store.DeleteExpiredUserSessions(evictCtx, time.Now().UTC()); err != nil {
		a.logger.Warn("expired user session cleanup failed", "err", err)
	} else if expired > 0 {
		a.logger.Info("cleaned expired user sessions", "deleted", expired)
	}
}
