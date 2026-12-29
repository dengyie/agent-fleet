package hub

import (
	"bufio"
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"io"
	"log/slog"
	"net/http"
	"net/http/httptest"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type syncLogBuffer struct {
	mu  sync.Mutex
	buf bytes.Buffer
}

func (b *syncLogBuffer) Write(p []byte) (int, error) {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.Write(p)
}

func (b *syncLogBuffer) String() string {
	b.mu.Lock()
	defer b.mu.Unlock()
	return b.buf.String()
}

var listenAddrPattern = regexp.MustCompile(`addr=([^\s]+)`)

func waitForHubListenAddr(t *testing.T, logs *syncLogBuffer, timeout time.Duration) string {
	t.Helper()
	deadline := time.Now().Add(timeout)
	for time.Now().Before(deadline) {
		text := logs.String()
		if strings.Contains(text, "fleet-hub listening") {
			if m := listenAddrPattern.FindStringSubmatch(text); len(m) == 2 {
				return strings.Trim(m[1], `"`)
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	t.Fatalf("timed out waiting for hub listening log; logs:\n%s", logs.String())
	return ""
}

func signedNodeWSHeaders(t *testing.T, priv ed25519.PrivateKey, nodeID string) http.Header {
	t.Helper()
	nonceBytes := make([]byte, 16)
	if _, err := rand.Read(nonceBytes); err != nil {
		t.Fatalf("rand nonce: %v", err)
	}
	nonce := hex.EncodeToString(nonceBytes)
	ts := time.Now().UTC()
	sig, err := protocol.SignHandshake(priv, nodeID, ts, nonce)
	if err != nil {
		t.Fatalf("SignHandshake: %v", err)
	}
	h := make(http.Header)
	h.Set("X-Node-ID", nodeID)
	h.Set("X-Node-Timestamp", strconv.FormatInt(ts.Unix(), 10))
	h.Set("X-Node-Nonce", nonce)
	h.Set("X-Node-Signature", sig)
	return h
}

func TestAppGracefulShutdownWithActiveNodeWSDoesNotRaceStoreClose(t *testing.T) {
	dataDir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.Listen = "127.0.0.1:0"

	logBuf := &syncLogBuffer{}
	logger := slog.New(slog.NewTextHandler(logBuf, nil))

	app, err := NewApp(cfg, api.BuildInfo{Version: "test-shutdown"}, logger)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}

	var offlineWebhookHits atomic.Int32
	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, _ *http.Request) {
		offlineWebhookHits.Add(1)
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	if err := monitor.SaveNotificationSettings(context.Background(), app.Store(), app.keyRing, monitor.NotificationSettings{
		WebhookURL:          webhookSrv.URL,
		NotifyOnNodeOffline: true,
	}); err != nil {
		t.Fatalf("SaveNotificationSettings: %v", err)
	}

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	nodeID := "node-shutdown-race-test"
	if _, err := app.Store().UpsertNode(context.Background(), store.NodeRecord{
		ID:        nodeID,
		Name:      "shutdown-test-node",
		PublicKey: protocol.EncodePublicKey(nodePub),
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	defer cancelRun()
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- app.Run(runCtx)
	}()

	listenAddr := waitForHubListenAddr(t, logBuf, 5*time.Second)

	wsCtx, cancelWS := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelWS()
	wsURL := "ws://" + listenAddr + "/api/v1/node/ws"
	conn, _, err := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: signedNodeWSHeaders(t, nodePriv, nodeID),
	})
	if err != nil {
		t.Fatalf("dial node ws: %v", err)
	}
	defer conn.CloseNow()

	helloFrame, err := protocol.NewFrame(protocol.FrameHello, "hello-1", protocol.HelloPayload{
		NodeID:   nodeID,
		NodeName: "shutdown-test-node",
	})
	if err != nil {
		t.Fatalf("NewFrame hello: %v", err)
	}
	rawHello, err := json.Marshal(helloFrame)
	if err != nil {
		t.Fatalf("marshal hello: %v", err)
	}
	if err := conn.Write(wsCtx, websocket.MessageText, rawHello); err != nil {
		t.Fatalf("write hello frame: %v", err)
	}

	// Wait until the Hub marks the node online in both NodeHub and SQLite.
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if app.NodeHub().IsOnline(nodeID) {
			rec, getErr := app.Store().GetNode(context.Background(), nodeID)
			if getErr == nil && rec.Status == "online" {
				break
			}
		}
		time.Sleep(10 * time.Millisecond)
	}
	if !app.NodeHub().IsOnline(nodeID) {
		t.Fatalf("expected node %s to be online in NodeHub before shutdown", nodeID)
	}

	// Keep a reader pumping the client side so the WebSocket close handshake completes promptly.
	clientDone := make(chan struct{})
	go func() {
		defer close(clientDone)
		readCtx, readCancel := context.WithTimeout(context.Background(), 5*time.Second)
		defer readCancel()
		for {
			if _, _, readErr := conn.Read(readCtx); readErr != nil {
				return
			}
		}
	}()

	// Trigger graceful Hub shutdown while the node WebSocket is active.
	cancelRun()

	select {
	case runErr := <-runErrCh:
		if runErr != nil {
			t.Fatalf("app.Run returned error on shutdown: %v", runErr)
		}
	case <-time.After(8 * time.Second):
		t.Fatal("timed out waiting for app.Run shutdown")
	}

	select {
	case <-clientDone:
	case <-time.After(2 * time.Second):
		t.Fatal("expected active client WebSocket to observe close on Hub shutdown")
	}

	// Give any hypothetically leaked goroutine a brief window so assertions catch regressions.
	time.Sleep(50 * time.Millisecond)

	logs := logBuf.String()
	if !strings.Contains(logs, "fleet-hub shutting down") {
		t.Fatalf("expected shutdown log entry, got:\n%s", logs)
	}
	for _, forbidden := range []string{
		"sql: database is closed",
		"failed to mark node offline",
		"timed out waiting for node websockets",
	} {
		if strings.Contains(logs, forbidden) {
			t.Fatalf("unexpected error %q in shutdown logs:\n%s", forbidden, logs)
		}
	}
	if hits := offlineWebhookHits.Load(); hits != 0 {
		t.Fatalf("expected Hub shutdown to skip node.offline notifications, got %d hits", hits)
	}

	// Re-open the store after App.Run returned to verify the node was persisted as offline before Close.
	reopened, err := store.Open(dataDir)
	if err != nil {
		t.Fatalf("reopen store after shutdown: %v", err)
	}
	defer reopened.Close()

	nodeRec, err := reopened.GetNode(context.Background(), nodeID)
	if err != nil {
		t.Fatalf("GetNode after shutdown: %v", err)
	}
	if nodeRec.Status != "offline" {
		t.Fatalf("persisted node status after Hub shutdown = %q, want \"offline\"", nodeRec.Status)
	}
}

func TestAppBeginShutdownRejectsNewNodeWSAndCloseDrainsActiveWS(t *testing.T) {
	dataDir := t.TempDir()
	cfg := config.Default()
	cfg.DataDir = dataDir

	logBuf := &syncLogBuffer{}
	logger := slog.New(slog.NewTextHandler(logBuf, nil))

	app, err := NewApp(cfg, api.BuildInfo{Version: "test-close"}, logger)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair: %v", err)
	}
	nodeID := "node-close-drain-test"
	if _, err := app.Store().UpsertNode(context.Background(), store.NodeRecord{
		ID:        nodeID,
		Name:      "close-drain-node",
		PublicKey: protocol.EncodePublicKey(nodePub),
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	ts := httptest.NewServer(app.Server())
	defer ts.Close()

	wsCtx, cancelWS := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancelWS()
	wsURL := "ws" + strings.TrimPrefix(ts.URL, "http") + "/api/v1/node/ws"
	conn, _, err := websocket.Dial(wsCtx, wsURL, &websocket.DialOptions{
		HTTPHeader: signedNodeWSHeaders(t, nodePriv, nodeID),
	})
	if err != nil {
		t.Fatalf("dial node ws: %v", err)
	}
	defer conn.CloseNow()

	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) && !app.NodeHub().IsOnline(nodeID) {
		time.Sleep(10 * time.Millisecond)
	}
	if !app.NodeHub().IsOnline(nodeID) {
		t.Fatalf("expected node %s online before Close()", nodeID)
	}

	// Close() must call BeginShutdown(), CloseAll(), WaitNodeWS(), and then store.Close().
	if err := app.Close(); err != nil {
		t.Fatalf("app.Close(): %v", err)
	}

	// Subsequent /api/v1/node/ws requests must be rejected cleanly with 503 shutting_down.
	req, err := http.NewRequest(http.MethodGet, ts.URL+"/api/v1/node/ws", nil)
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	resp, err := ts.Client().Do(req)
	if err != nil {
		t.Fatalf("GET /api/v1/node/ws after BeginShutdown: %v", err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusServiceUnavailable {
		t.Fatalf("GET /api/v1/node/ws after BeginShutdown status = %d, want 503", resp.StatusCode)
	}

	logs := logBuf.String()
	if strings.Contains(logs, "sql: database is closed") || strings.Contains(logs, "failed to mark node offline") {
		t.Fatalf("unexpected store closed error in Close() logs:\n%s", logs)
	}
}

func TestAppShutdownWithActiveSSEExitsQuickly(t *testing.T) {
	cfg := config.Default()
	cfg.DataDir = t.TempDir()
	cfg.Listen = "127.0.0.1:0"
	cfg.CookieSecure = false

	logBuf := &syncLogBuffer{}
	logger := slog.New(slog.NewTextHandler(logBuf, nil))
	app, err := NewApp(cfg, api.BuildInfo{Version: "test-sse-shutdown"}, logger)
	if err != nil {
		t.Fatalf("NewApp: %v", err)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	runDone := make(chan error, 1)
	go func() {
		runDone <- app.Run(runCtx)
	}()

	addr := waitForHubListenAddr(t, logBuf, 5*time.Second)
	baseURL := "http://" + addr

	httpClient := &http.Client{Transport: &http.Transport{}}
	defer httpClient.CloseIdleConnections()

	// Setup admin user and authenticate.
	setupBody := `{"username":"admin","password":"StrongPassword123!"}`
	setupResp, err := httpClient.Post(baseURL+"/api/v1/auth/setup", "application/json", strings.NewReader(setupBody))
	if err != nil {
		cancelRun()
		t.Fatalf("setup admin: %v", err)
	}
	cookies := setupResp.Cookies()
	_, _ = io.Copy(io.Discard, setupResp.Body)
	_ = setupResp.Body.Close()
	if setupResp.StatusCode != http.StatusOK {
		cancelRun()
		t.Fatalf("setup status = %d", setupResp.StatusCode)
	}

	sseReq, err := http.NewRequest(http.MethodGet, baseURL+"/api/v1/stream", nil)
	if err != nil {
		cancelRun()
		t.Fatalf("NewRequest stream: %v", err)
	}
	for _, c := range cookies {
		sseReq.AddCookie(c)
	}
	sseResp, err := httpClient.Do(sseReq)
	if err != nil {
		cancelRun()
		t.Fatalf("open SSE stream: %v", err)
	}
	defer sseResp.Body.Close()
	if sseResp.StatusCode != http.StatusOK {
		cancelRun()
		t.Fatalf("SSE status = %d", sseResp.StatusCode)
	}
	if _, err := bufio.NewReader(sseResp.Body).ReadString('\n'); err != nil {
		cancelRun()
		t.Fatalf("read initial SSE line: %v", err)
	}

	start := time.Now()
	cancelRun()

	select {
	case runErr := <-runDone:
		elapsed := time.Since(start)
		if runErr != nil {
			t.Fatalf("app.Run returned error on shutdown: %v", runErr)
		}
		if elapsed > 5*time.Second {
			t.Fatalf("app.Run shutdown took %v (> 5s) with active SSE stream; logs:\n%s", elapsed, logBuf.String())
		}
	case <-time.After(6 * time.Second):
		t.Fatalf("app.Run hung past 6s with active SSE stream; logs:\n%s", logBuf.String())
	}
}
