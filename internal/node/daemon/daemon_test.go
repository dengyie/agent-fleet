package daemon_test

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	hubcfg "github.com/dengyie/agent-fleet/internal/hub/config"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/node/cli"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestDaemonRunOnceHeartbeatAndWSCommands(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair node: %v", err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair hub: %v", err)
	}

	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatalf("SavePrivateKey: %v", err)
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	hbReceived := make(chan daemon.HeartbeatPayload, 1)
	wsDone := make(chan error, 1)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/heartbeat", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "method not allowed", http.StatusMethodNotAllowed)
			return
		}
		if err := verifyRequestHandshake(r, nodePub, "node-1", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		var payload daemon.HeartbeatPayload
		if err := json.NewDecoder(r.Body).Decode(&payload); err != nil {
			http.Error(w, err.Error(), http.StatusBadRequest)
			return
		}
		hbReceived <- payload
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte(`{"ok":true}`))
	})

	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-1", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 5*time.Second)
		defer cancel()

		// 1. Expect FrameHello
		_, raw, err := conn.Read(ctx)
		if err != nil {
			wsDone <- err
			return
		}
		helloFrame, err := protocol.DecodeFrame(raw)
		if err != nil || helloFrame.Type != protocol.FrameHello {
			wsDone <- err
			return
		}

		// 2. Send signed echo command with secret that must be redacted
		cmdPayload := protocol.CommandPayload{
			CommandID: "cmd-1",
			NodeID:    "node-1",
			Action:    "echo",
			Args:      json.RawMessage(`{"note":"token sk-1234567890abcdef123456"}`),
			Nonce:     "cmd-nonce-1",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		}
		signedCmd, err := protocol.SignCommand(hubPriv, cmdPayload)
		if err != nil {
			wsDone <- err
			return
		}
		cmdFrame, err := protocol.NewFrame(protocol.FrameCommand, "frame-cmd-1", signedCmd)
		if err != nil {
			wsDone <- err
			return
		}
		cmdBytes, _ := protocol.EncodeFrame(cmdFrame)
		if err := conn.Write(ctx, websocket.MessageText, cmdBytes); err != nil {
			wsDone <- err
			return
		}

		// Expect CommandAck then CommandResult
		var gotAck, gotResult bool
		for !gotAck || !gotResult {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, err := protocol.DecodeFrame(msg)
			if err != nil {
				wsDone <- err
				return
			}
			switch f.Type {
			case protocol.FrameCommandAck:
				ack, err := protocol.DecodePayload[protocol.CommandAck](f)
				if err != nil || ack.Status != "accepted" {
					wsDone <- err
					return
				}
				gotAck = true
			case protocol.FrameCommandResult:
				res, err := protocol.DecodePayload[protocol.CommandResult](f)
				if err != nil || res.Status != "succeeded" {
					wsDone <- err
					return
				}
				if strings.Contains(string(res.Output), "sk-1234567890") {
					t.Errorf("command result output was not redacted: %s", string(res.Output))
				}
				gotResult = true
			}
		}

		// 3. Send RPCRequest for session.read_history
		rpcFrame, _ := protocol.NewFrame(protocol.FrameRPCRequest, "rpc-1", protocol.RPCRequest{
			Method: "session.read_history",
			Params: json.RawMessage(`{"session_id":"sess-1","limit":500}`),
		})
		rpcBytes, _ := protocol.EncodeFrame(rpcFrame)
		if err := conn.Write(ctx, websocket.MessageText, rpcBytes); err != nil {
			wsDone <- err
			return
		}
		for {
			_, rpcRespRaw, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			rpcRespFrame, err := protocol.DecodeFrame(rpcRespRaw)
			if err != nil {
				wsDone <- err
				return
			}
			if rpcRespFrame.Type == protocol.FrameSessionSync || rpcRespFrame.Type == protocol.FrameHeartbeat {
				continue
			}
			if rpcRespFrame.Type != protocol.FrameRPCResponse || rpcRespFrame.ID != "rpc-1" {
				t.Errorf("unexpected frame while waiting for rpc response: %s (%s)", rpcRespFrame.Type, rpcRespFrame.ID)
				wsDone <- err
				return
			}
			rpcResp, err := protocol.DecodePayload[protocol.RPCResponse](rpcRespFrame)
			if err != nil || !rpcResp.OK {
				wsDone <- err
				return
			}
			break
		}
		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-1",
		NodeName:       "test-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: dir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}

	d, err := daemon.New(cfg, "0.1.0-test")
	if err != nil {
		t.Fatalf("New daemon: %v", err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	if err := d.RunOnceHeartbeat(ctx); err != nil {
		t.Fatalf("RunOnceHeartbeat: %v", err)
	}
	select {
	case hb := <-hbReceived:
		if hb.NodeID != "node-1" || hb.NodeName != "test-box" {
			t.Fatalf("unexpected heartbeat payload: %+v", hb)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for heartbeat")
	}

	runCtx, cancelRun := context.WithCancel(ctx)
	runErr := make(chan error, 1)
	go func() {
		runErr <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws session failed: %v", err)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for ws exchange")
	}

	cancelRun()
	if err := <-runErr; err != nil {
		t.Fatalf("Run returned error: %v", err)
	}
}

func verifyRequestHandshake(r *http.Request, pub []byte, expectedNodeID string, nonces *protocol.NonceCache) error {
	nodeID := r.Header.Get("X-Node-ID")
	tsStr := r.Header.Get("X-Node-Timestamp")
	nonce := r.Header.Get("X-Node-Nonce")
	sig := r.Header.Get("X-Node-Signature")
	if nodeID != expectedNodeID {
		return protocol.ErrInvalidSignature
	}
	tsUnix, err := strconv.ParseInt(tsStr, 10, 64)
	if err != nil {
		return err
	}
	return protocol.VerifyHandshake(pub, nodeID, tsUnix, nonce, sig, time.Now().UTC(), nonces)
}

func TestFullHubAndDaemonE2E(t *testing.T) {
	hubDataDir := t.TempDir()
	nodeDir := t.TempDir()
	projDir := t.TempDir()

	hcfg := hubcfg.Default()
	hcfg.DataDir = hubDataDir
	hcfg.WebDir = ""
	hcfg.CookieSecure = false

	app, err := hub.NewApp(hcfg, api.BuildInfo{
		Version:   "v6-e2e",
		Commit:    "e2e",
		BuildDate: "2026-12-07",
	}, nil)
	if err != nil {
		t.Fatalf("hub.NewApp: %v", err)
	}

	ts := httptest.NewServer(app.Server())
	t.Cleanup(func() {
		ts.Close()
		_ = app.Close()
	})

	jar, err := cookiejar.New(nil)
	if err != nil {
		t.Fatalf("cookiejar: %v", err)
	}
	client := &http.Client{Jar: jar, Timeout: 10 * time.Second}

	// 1. Admin setup + enroll token creation.
	status, body := doJSONRequest(t, client, http.MethodPost, ts.URL+"/api/v1/auth/setup", map[string]string{
		"username": "admin",
		"password": "e2e-strong-password",
	})
	if status != http.StatusOK {
		t.Fatalf("auth setup status=%d body=%s", status, body)
	}

	status, body = doJSONRequest(t, client, http.MethodPost, ts.URL+"/api/v1/nodes/enroll-token", map[string]string{
		"label": "e2e-box",
	})
	if status != http.StatusOK {
		t.Fatalf("enroll-token status=%d body=%s", status, body)
	}
	var tokenResp struct {
		Token string `json:"token"`
	}
	if err := json.Unmarshal(body, &tokenResp); err != nil || tokenResp.Token == "" {
		t.Fatalf("decode enroll-token: err=%v body=%s", err, body)
	}

	// 2. Real cli.RunNodeInit -> POST /api/v1/nodes/enroll -> writes node.yaml & node.key.
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()

	configPath := filepath.Join(nodeDir, "node.yaml")
	if err := cli.RunNodeInit(ctx, ts.URL, tokenResp.Token, "e2e-box", configPath, []nodecfg.ProjectConfig{
		{Name: "proj", Path: projDir},
	}); err != nil {
		t.Fatalf("cli.RunNodeInit: %v", err)
	}

	ncfg, err := nodecfg.Load(configPath)
	if err != nil {
		t.Fatalf("nodecfg.Load: %v", err)
	}
	if ncfg.NodeID == "" || ncfg.HubPublicKey != protocol.EncodePublicKey(app.HubPublicKey()) {
		t.Fatalf("unexpected node config after init: %+v", ncfg)
	}

	// 3. Start real daemon.Daemon over WebSocket.
	d, err := daemon.New(ncfg, "0.1.0-e2e")
	if err != nil {
		t.Fatalf("daemon.New: %v", err)
	}

	runCtx, cancelRun := context.WithCancel(ctx)
	defer cancelRun()
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	type listedNode struct {
		ID         string                 `json:"id"`
		Name       string                 `json:"name"`
		Status     string                 `json:"status"`
		Telemetry  protocol.NodeTelemetry `json:"telemetry"`
		LastSeenAt *time.Time             `json:"last_seen_at"`
	}
	fetchNodes := func() []listedNode {
		t.Helper()
		st, raw := doJSONRequest(t, client, http.MethodGet, ts.URL+"/api/v1/nodes", nil)
		if st != http.StatusOK {
			t.Fatalf("GET /api/v1/nodes status=%d body=%s", st, raw)
		}
		var out struct {
			Nodes []listedNode `json:"nodes"`
		}
		if err := json.Unmarshal(raw, &out); err != nil {
			t.Fatalf("unmarshal /api/v1/nodes: %v", err)
		}
		return out.Nodes
	}
	findNode := func(nodes []listedNode) (listedNode, bool) {
		for _, n := range nodes {
			if n.ID == ncfg.NodeID {
				return n, true
			}
		}
		return listedNode{}, false
	}

	// Wait for daemon hello telemetry and online status in GET /api/v1/nodes.
	var onlineNode listedNode
	deadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(deadline) {
		if n, ok := findNode(fetchNodes()); ok && n.Status == "online" && n.Telemetry.AgentVersion == "0.1.0-e2e" {
			onlineNode = n
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if onlineNode.Status != "online" || onlineNode.Telemetry.OS != runtime.GOOS || onlineNode.Telemetry.Arch != runtime.GOARCH || onlineNode.Telemetry.CPUCores <= 0 {
		t.Fatalf("node did not reach expected online+telemetry state: %+v", onlineNode)
	}
	if len(onlineNode.Telemetry.Projects) != 1 || onlineNode.Telemetry.Projects[0] != "proj" {
		t.Fatalf("unexpected telemetry projects: %+v", onlineNode.Telemetry.Projects)
	}

	// 4. Hub pushes a Hub Ed25519-signed ping command and receives succeeded result.
	hubPriv, err := protocol.LoadPrivateKey(filepath.Join(hubDataDir, "hub_signing.key"))
	if err != nil {
		t.Fatalf("LoadPrivateKey hub_signing.key: %v", err)
	}
	cmdRec, _, err := app.Store().CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "e2e-ping-tok-1",
		NodeID:      ncfg.NodeID,
		Action:      "ping",
		Status:      "pending",
	})
	if err != nil {
		t.Fatalf("CreateOrGetCommand: %v", err)
	}
	signedPing, err := protocol.SignCommand(hubPriv, protocol.CommandPayload{
		CommandID: cmdRec.ID,
		NodeID:    ncfg.NodeID,
		Action:    "ping",
		Nonce:     "e2e-ping-nonce-1",
		IssuedAt:  time.Now().UTC(),
		ExpiresAt: time.Now().UTC().Add(time.Minute),
	})
	if err != nil {
		t.Fatalf("SignCommand: %v", err)
	}
	if err := app.NodeHub().SendCommand(ctx, ncfg.NodeID, signedPing); err != nil {
		t.Fatalf("NodeHub.SendCommand: %v", err)
	}

	var finishedCmd store.CommandRecord
	cmdDeadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(cmdDeadline) {
		rec, err := app.Store().GetCommand(ctx, cmdRec.ID)
		if err != nil {
			t.Fatalf("GetCommand: %v", err)
		}
		if rec.Status == "succeeded" || rec.Status == "failed" || rec.Status == "rejected" {
			finishedCmd = rec
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if finishedCmd.Status != "succeeded" || !strings.Contains(string(finishedCmd.Output), `"pong":true`) {
		t.Fatalf("expected succeeded ping command, got: %+v (output=%s)", finishedCmd, string(finishedCmd.Output))
	}

	// 5. Hub performs session.read_history RPC roundtrip via NodeHub.CallNode.
	rpcResp, err := app.NodeHub().CallNode(ctx, ncfg.NodeID, "session.read_history", protocol.ReadHistoryRequest{
		SessionID: "sess-e2e-1",
		Engine:    protocol.EngineClaudeCode,
		Limit:     50,
	}, 5*time.Second)
	if err != nil {
		t.Fatalf("NodeHub.CallNode: %v", err)
	}
	if !rpcResp.OK {
		t.Fatalf("expected RPCResponse OK=true, got error=%q", rpcResp.Error)
	}
	var hist protocol.ReadHistoryResponse
	if err := json.Unmarshal(rpcResp.Result, &hist); err != nil {
		t.Fatalf("unmarshal ReadHistoryResponse: %v", err)
	}
	if hist.SessionID != "sess-e2e-1" {
		t.Fatalf("unexpected ReadHistoryResponse session_id=%q", hist.SessionID)
	}

	// 6. RunOnceHeartbeat updates node via POST /api/v1/node/heartbeat.
	var prevSeen time.Time
	if onlineNode.LastSeenAt != nil {
		prevSeen = *onlineNode.LastSeenAt
	}
	time.Sleep(25 * time.Millisecond)
	if err := d.RunOnceHeartbeat(ctx); err != nil {
		t.Fatalf("RunOnceHeartbeat: %v", err)
	}
	afterHB, ok := findNode(fetchNodes())
	if !ok || afterHB.LastSeenAt == nil || !afterHB.LastSeenAt.After(prevSeen) {
		t.Fatalf("expected last_seen_at to advance after RunOnceHeartbeat: prev=%v after=%+v", prevSeen, afterHB)
	}

	// 7. Clean shutdown marks node offline.
	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run returned error: %v", err)
	}

	var offlineNode listedNode
	offDeadline := time.Now().Add(5 * time.Second)
	for time.Now().Before(offDeadline) {
		if n, ok := findNode(fetchNodes()); ok && n.Status == "offline" {
			offlineNode = n
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if offlineNode.Status != "offline" {
		t.Fatalf("expected node status offline after clean shutdown, got %+v", offlineNode)
	}
}

func doJSONRequest(t *testing.T, client *http.Client, method, url string, body any) (int, []byte) {
	t.Helper()
	var reader io.Reader
	if body != nil {
		raw, err := json.Marshal(body)
		if err != nil {
			t.Fatalf("marshal body: %v", err)
		}
		reader = bytes.NewReader(raw)
	}
	req, err := http.NewRequest(method, url, reader)
	if err != nil {
		t.Fatalf("NewRequest: %v", err)
	}
	if body != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := client.Do(req)
	if err != nil {
		t.Fatalf("%s %s: %v", method, url, err)
	}
	defer resp.Body.Close()
	data, err := io.ReadAll(resp.Body)
	if err != nil {
		t.Fatalf("read response: %v", err)
	}
	return resp.StatusCode, data
}

func TestMain(m *testing.M) {
	if os.Getenv("GO_WANT_HELPER_PROCESS") == "1" {
		runDaemonHelperProcess()
		return
	}
	os.Exit(m.Run())
}

func runDaemonHelperProcess() {
	if os.Getenv("AGF_DAEMON_ACP_HELPER") == "1" {
		runDaemonACPFixture()
		return
	}
	if len(os.Args) > 1 && os.Args[1] == "--sandbox-stream-test" {
		_, _ = os.Stdout.WriteString("step stdout line 1 sk-proj-abcdefghijklmnopqrstuvwxyz123456\n")
		_, _ = os.Stderr.WriteString("step stderr line 1 ghp_abcdefghijklmnopqrstuvwxyz123456\n")
		os.Exit(0)
	}
	if os.Getenv("AGF_DAEMON_SLOW_STEP") == "1" {
		_, _ = os.Stdout.WriteString(`{"type":"system","subtype":"init","session_id":"wf-slow-1"}` + "\n")
		time.Sleep(15 * time.Second)
		os.Exit(0)
	}
	if os.Getenv("AGF_DAEMON_LOGIN_HELPER") == "1" {
		_, _ = os.Stdout.WriteString("Open URL: https://accounts.google.com/o/oauth2/v2/auth?client_id=daemon-test&state=xyz\n")
		time.Sleep(15 * time.Second)
		os.Exit(0)
	}
	if os.Getenv("AGF_DAEMON_RECONNECT_HELPER") == "1" {
		b, _ := json.Marshal(map[string]any{
			"type":       "system",
			"subtype":    "init",
			"session_id": "reconnect-native-1",
		})
		_, _ = os.Stdout.Write(append(b, '\n'))
		if started := os.Getenv("AGF_DAEMON_GATE_STARTED_FILE"); started != "" {
			_ = os.WriteFile(started, []byte("started"), 0o600)
		}
		release := os.Getenv("AGF_DAEMON_GATE_RELEASE_FILE")
		deadline := time.Now().Add(15 * time.Second)
		for release != "" && time.Now().Before(deadline) {
			if _, err := os.Stat(release); err == nil {
				break
			}
			time.Sleep(15 * time.Millisecond)
		}
		for _, line := range []map[string]any{
			{
				"type": "assistant",
				"message": map[string]any{
					"model": "claude-sonnet-4-5",
					"content": []any{
						map[string]any{"type": "text", "text": "Survived reconnect"},
					},
					"usage": map[string]any{"input_tokens": 11, "output_tokens": 7},
				},
			},
			{
				"type":           "result",
				"subtype":        "success",
				"session_id":     "reconnect-native-1",
				"result":         "Finished after reconnect",
				"total_cost_usd": 0.001,
				"usage":          map[string]any{"input_tokens": 11, "output_tokens": 7},
			},
		} {
			lb, _ := json.Marshal(line)
			_, _ = os.Stdout.Write(append(lb, '\n'))
		}
		os.Exit(0)
	}
	for i := 1; i < len(os.Args)-1; i++ {
		if os.Args[i] == "usage" && os.Args[i+1] == "--json" {
			_, _ = os.Stdout.WriteString(`{"conversation_id":"","status":"SUCCESS","command":{"name":"usage","data":{"groups":[{"name":"Gemini Models","description":"Models within this group: Gemini 4 Neon","buckets":[{"id":"gemini-weekly","window":"weekly","remaining_fraction":0.80,"reset_time":"2026-12-12T21:54:13Z"},{"id":"gemini-5h","window":"5h","remaining_fraction":0.90,"reset_time":"2026-12-07T16:57:22Z"}]},{"name":"Claude and GPT models","description":"Models within this group: Claude Opus 5.5","buckets":[{"id":"3p-weekly","window":"weekly","remaining_fraction":0.75,"reset_time":"2026-12-09T00:53:56Z"},{"id":"3p-5h","window":"5h","remaining_fraction":1,"reset_time":"1970-01-01T00:00:00Z"}]}]}}}` + "\n")
			os.Exit(0)
		}
	}
	if os.Getenv("AGF_DAEMON_AGY_HELPER") == "1" {
		home := os.Getenv("HOME")
		slot := "0"
		for n := 1; n <= 10; n++ {
			if strings.Contains(home, "slot-"+strconv.Itoa(n)) {
				slot = strconv.Itoa(n)
				break
			}
		}
		dec := json.NewDecoder(os.Stdin)
		sid := "agy-daemon-slot-" + slot
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				os.Exit(0)
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":1,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				result = fmt.Sprintf(`{"sessionId":%q,"models":{"currentModelId":"gemini-2.5-pro","availableModels":[{"modelId":"gemini-2.5-pro"}]},"modes":{"availableModes":[{"id":"default"},{"id":"auto"},{"id":"plan"}]}}`, sid)
			case "session/prompt":
				fmt.Fprintf(os.Stdout, `{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":%q,"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"agy ran on slot-%s"}}}}`+"\n", sid, slot)
				result = `{"stopReason":"end_turn"}`
			}
			if req["id"] != nil {
				fmt.Fprintf(os.Stdout, `{"jsonrpc":"2.0","id":%v,"result":%s}`+"\n", req["id"], result)
			}
		}
	}
	lines := []map[string]any{
		{
			"type":       "system",
			"subtype":    "init",
			"session_id": "claude-daemon-native-1",
			"model":      "claude-sonnet-4-5",
		},
		{
			"type": "assistant",
			"message": map[string]any{
				"model": "claude-sonnet-4-5",
				"content": []any{
					map[string]any{"type": "text", "text": "Daemon turn complete with secret sk-1234567890abcdef123456"},
				},
				"usage": map[string]any{"input_tokens": 42, "output_tokens": 18},
			},
		},
		{
			"type":           "result",
			"subtype":        "success",
			"session_id":     "claude-daemon-native-1",
			"result":         "Finished daemon turn",
			"total_cost_usd": 0.002,
			"usage":          map[string]any{"input_tokens": 42, "output_tokens": 18},
		},
	}
	for _, line := range lines {
		b, _ := json.Marshal(line)
		_, _ = os.Stdout.Write(append(b, '\n'))
	}
	os.Exit(0)
}

func TestDaemonSessionStartStreamTurnAndSessionSync(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatalf("mkdir projDir: %v", err)
	}
	selectedDir := filepath.Join(projDir, "selected")
	if err := os.Mkdir(selectedDir, 0o755); err != nil {
		t.Fatalf("mkdir selectedDir: %v", err)
	}
	claudeHome := filepath.Join(dir, "claude-home")
	claudeProjDir := filepath.Join(claudeHome, "projects", "repo")
	if err := os.MkdirAll(claudeProjDir, 0o755); err != nil {
		t.Fatalf("mkdir claudeProjDir: %v", err)
	}
	historyLine := `{"type":"user","sessionId":"hist-native-1","cwd":` + strconv.Quote(projDir) + `,"timestamp":"2026-12-07T08:00:00Z","message":{"role":"user","content":"hello from history"}}` + "\n"
	if err := os.WriteFile(filepath.Join(claudeProjDir, "hist-native-1.jsonl"), []byte(historyLine), 0o644); err != nil {
		t.Fatalf("write history jsonl: %v", err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair node: %v", err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair hub: %v", err)
	}

	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatalf("SavePrivateKey: %v", err)
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	wsDone := make(chan error, 1)
	var sawSync, sawStream, sawTurn bool

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-agent-1", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
		defer cancel()

		// Expect FrameHello with AGYSlots populated.
		_, raw, err := conn.Read(ctx)
		if err != nil {
			wsDone <- err
			return
		}
		helloFrame, err := protocol.DecodeFrame(raw)
		if err != nil || helloFrame.Type != protocol.FrameHello {
			wsDone <- err
			return
		}
		hello, err := protocol.DecodePayload[protocol.HelloPayload](helloFrame)
		if err != nil || len(hello.Telemetry.AGYSlots) != 11 {
			t.Errorf("expected 11 AGYSlots (0..10) in hello telemetry, got len=%d err=%v", len(hello.Telemetry.AGYSlots), err)
		}

		// Trigger session.start command using helper claude binary.
		startArgs, _ := json.Marshal(protocol.SessionStartArgs{
			SessionID: "sess-ws-1",
			Engine:    protocol.EngineClaudeCode,
			Project:   "repo",
			WorkDir:   selectedDir,
			Prompt:    "run test turn",
		})
		signedStart, err := protocol.SignCommand(hubPriv, protocol.CommandPayload{
			CommandID: "cmd-start-1",
			NodeID:    "node-agent-1",
			SessionID: "sess-ws-1",
			Action:    "session.start",
			Args:      startArgs,
			Nonce:     "nonce-start-1",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		})
		if err != nil {
			wsDone <- err
			return
		}
		startFrame, _ := protocol.NewFrame(protocol.FrameCommand, "f-start", signedStart)
		startBytes, _ := protocol.EncodeFrame(startFrame)
		if err := conn.Write(ctx, websocket.MessageText, startBytes); err != nil {
			wsDone <- err
			return
		}

		var gotResult bool
		for !(sawSync && sawStream && sawTurn && gotResult) {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, err := protocol.DecodeFrame(msg)
			if err != nil {
				wsDone <- err
				return
			}
			switch f.Type {
			case protocol.FrameSessionSync:
				sp, err := protocol.DecodePayload[protocol.SessionSyncPayload](f)
				if err != nil {
					wsDone <- err
					return
				}
				if sp.NodeID == "node-agent-1" && len(sp.AGYSlots) == 11 {
					sawSync = true
				}
			case protocol.FrameStreamEvent:
				ev, err := protocol.DecodePayload[protocol.TranscriptEvent](f)
				if err != nil {
					wsDone <- err
					return
				}
				if strings.Contains(string(ev.Payload), "sk-1234567890") {
					t.Errorf("stream event was not redacted: %s", string(ev.Payload))
				}
				if ev.SessionID == "sess-ws-1" {
					sawStream = true
				}
			case protocol.FrameTurnResult:
				turn, err := protocol.DecodePayload[protocol.TurnDiffPayload](f)
				if err != nil {
					wsDone <- err
					return
				}
				if turn.SessionID == "sess-ws-1" && turn.CommandID == "cmd-start-1" && turn.Status == "succeeded" {
					sawTurn = true
				}
			case protocol.FrameCommandResult:
				res, err := protocol.DecodePayload[protocol.CommandResult](f)
				if err != nil {
					wsDone <- err
					return
				}
				if res.CommandID == "cmd-start-1" {
					if res.Status != "succeeded" {
						t.Errorf("expected succeeded command result, got %+v", res)
					}
					var out struct {
						NativeID string `json:"native_id"`
						WorkDir  string `json:"work_dir"`
					}
					canonicalSelected, _ := filepath.EvalSymlinks(selectedDir)
					if err := json.Unmarshal(res.Output, &out); err != nil || out.NativeID != "claude-daemon-native-1" || out.WorkDir != canonicalSelected {
						t.Errorf("unexpected command output: %s (err=%v)", string(res.Output), err)
					}
					gotResult = true
				}
			}
		}

		// Verify RPC session.read_history delegates to agentMgr.ReadHistory.
		rpcFrame, _ := protocol.NewFrame(protocol.FrameRPCRequest, "rpc-hist-1", protocol.RPCRequest{
			Method: "session.read_history",
			Params: json.RawMessage(`{"session_id":"sess-ws-1","native_id":"hist-native-1","engine":"claude_code","limit":20}`),
		})
		rpcBytes, _ := protocol.EncodeFrame(rpcFrame)
		if err := conn.Write(ctx, websocket.MessageText, rpcBytes); err != nil {
			wsDone <- err
			return
		}
		for {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, err := protocol.DecodeFrame(msg)
			if err != nil {
				wsDone <- err
				return
			}
			if f.Type != protocol.FrameRPCResponse || f.ID != "rpc-hist-1" {
				continue
			}
			resp, err := protocol.DecodePayload[protocol.RPCResponse](f)
			if err != nil || !resp.OK {
				t.Errorf("expected OK rpc response, got %+v err=%v", resp, err)
				wsDone <- err
				return
			}
			var hist protocol.ReadHistoryResponse
			if err := json.Unmarshal(resp.Result, &hist); err != nil || len(hist.Events) != 1 {
				t.Errorf("expected 1 historical event, got %s err=%v", string(resp.Result), err)
			}
			break
		}
		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-agent-1",
		NodeName:       "agent-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}

	d, err := daemon.New(cfg, "0.2.0-test")
	if err != nil {
		t.Fatalf("daemon.New: %v", err)
	}

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	runCtx, cancelRun := context.WithCancel(ctx)
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws exchange failed: %v", err)
		}
	case <-time.After(8 * time.Second):
		t.Fatalf("timed out waiting for ws exchange (sawSync=%v sawStream=%v sawTurn=%v)", sawSync, sawStream, sawTurn)
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}

func TestDaemonCommandSurvivesWSReconnectAndFlushesResults(t *testing.T) {
	for _, finishWhileDisconnected := range []bool{false, true} {
		name := "completes_after_reconnect"
		if finishWhileDisconnected {
			name = "completes_while_disconnected_and_flushes"
		}
		t.Run(name, func(t *testing.T) {
			dir := t.TempDir()
			projDir := filepath.Join(dir, "repo")
			if err := os.MkdirAll(projDir, 0o755); err != nil {
				t.Fatalf("mkdir projDir: %v", err)
			}
			startedFile := filepath.Join(dir, "turn-started")
			releaseFile := filepath.Join(dir, "turn-release")

			t.Setenv("GO_WANT_HELPER_PROCESS", "1")
			t.Setenv("AGF_DAEMON_RECONNECT_HELPER", "1")
			t.Setenv("AGF_DAEMON_GATE_STARTED_FILE", startedFile)
			t.Setenv("AGF_DAEMON_GATE_RELEASE_FILE", releaseFile)
			t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
			t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
			t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
			t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
			t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
			t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(dir, "missing-bridge.json"))
			t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
			t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
			t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))

			nodePub, nodePriv, err := protocol.GenerateKeyPair()
			if err != nil {
				t.Fatalf("GenerateKeyPair node: %v", err)
			}
			hubPub, hubPriv, err := protocol.GenerateKeyPair()
			if err != nil {
				t.Fatalf("GenerateKeyPair hub: %v", err)
			}
			keyPath := filepath.Join(dir, "node.key")
			if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
				t.Fatalf("SavePrivateKey: %v", err)
			}

			nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
			var connSeq atomic.Int32
			conn1Dropped := make(chan struct{})
			conn2Done := make(chan error, 1)

			var mu sync.Mutex
			var conn2Order []protocol.FrameType

			mux := http.NewServeMux()
			mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
				if err := verifyRequestHandshake(r, nodePub, "node-reconn-1", nonces); err != nil {
					http.Error(w, err.Error(), http.StatusUnauthorized)
					return
				}
				conn, err := websocket.Accept(w, r, nil)
				if err != nil {
					return
				}

				seq := connSeq.Add(1)
				ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
				defer cancel()

				// Both connections must open with FrameHello.
				_, rawHello, err := conn.Read(ctx)
				if err != nil {
					conn.CloseNow()
					if seq >= 2 {
						conn2Done <- fmt.Errorf("conn2 read hello: %w", err)
					}
					return
				}
				helloFrame, err := protocol.DecodeFrame(rawHello)
				if err != nil || helloFrame.Type != protocol.FrameHello {
					conn.CloseNow()
					if seq >= 2 {
						conn2Done <- fmt.Errorf("conn2 expected FrameHello, got %+v (%v)", helloFrame.Type, err)
					}
					return
				}

				if seq == 1 {
					defer conn.CloseNow()
					startArgs, _ := json.Marshal(protocol.SessionStartArgs{
						SessionID: "sess-reconn-1",
						Engine:    protocol.EngineClaudeCode,
						Project:   "repo",
						Prompt:    "pause across ws drop",
					})
					signedStart, err := protocol.SignCommand(hubPriv, protocol.CommandPayload{
						CommandID: "cmd-reconn-1",
						NodeID:    "node-reconn-1",
						SessionID: "sess-reconn-1",
						Action:    "session.start",
						Args:      startArgs,
						Nonce:     "nonce-reconn-1",
						IssuedAt:  time.Now().UTC(),
						ExpiresAt: time.Now().UTC().Add(time.Minute),
					})
					if err != nil {
						t.Errorf("SignCommand: %v", err)
						return
					}
					startFrame, _ := protocol.NewFrame(protocol.FrameCommand, "f-reconn-1", signedStart)
					startBytes, _ := protocol.EncodeFrame(startFrame)
					if err := conn.Write(ctx, websocket.MessageText, startBytes); err != nil {
						t.Errorf("write FrameCommand: %v", err)
						return
					}

					// Wait for CommandAck on conn1 and helper process reaching paused gate.
					gotAck := false
					for !gotAck {
						_, msg, err := conn.Read(ctx)
						if err != nil {
							t.Errorf("conn1 read waiting ack: %v", err)
							return
						}
						f, err := protocol.DecodeFrame(msg)
						if err != nil {
							continue
						}
						if f.Type == protocol.FrameCommandAck {
							ack, err := protocol.DecodePayload[protocol.CommandAck](f)
							if err == nil && ack.CommandID == "cmd-reconn-1" && ack.Status == "accepted" {
								gotAck = true
							}
						}
					}

					gateDeadline := time.Now().Add(4 * time.Second)
					for time.Now().Before(gateDeadline) {
						if _, err := os.Stat(startedFile); err == nil {
							break
						}
						time.Sleep(15 * time.Millisecond)
					}
					if _, err := os.Stat(startedFile); err != nil {
						t.Errorf("helper did not enter paused turn before conn1 close")
						return
					}

					// Drop WS1 while turn is still running.
					_ = conn.Close(websocket.StatusGoingAway, "simulated ws disconnect")
					close(conn1Dropped)

					if finishWhileDisconnected {
						// Release turn immediately so TurnResult and CommandResult queue offline.
						if err := os.WriteFile(releaseFile, []byte("release"), 0o600); err != nil {
							t.Errorf("write releaseFile: %v", err)
						}
					}
					return
				}

				// Second WS connection: if turn was still held, release now after reconnect.
				defer conn.CloseNow()
				if !finishWhileDisconnected {
					if _, err := os.Stat(releaseFile); err == nil {
						conn2Done <- fmt.Errorf("release file should not exist yet")
						return
					}
					if err := os.WriteFile(releaseFile, []byte("release"), 0o600); err != nil {
						conn2Done <- fmt.Errorf("write releaseFile on conn2: %w", err)
						return
					}
				}

				var gotTurn, gotCmdRes bool
				for !gotTurn || !gotCmdRes {
					_, msg, err := conn.Read(ctx)
					if err != nil {
						conn2Done <- fmt.Errorf("conn2 read: %w", err)
						return
					}
					f, err := protocol.DecodeFrame(msg)
					if err != nil {
						conn2Done <- fmt.Errorf("conn2 decode: %w", err)
						return
					}
					switch f.Type {
					case protocol.FrameTurnResult:
						turn, err := protocol.DecodePayload[protocol.TurnDiffPayload](f)
						if err != nil {
							conn2Done <- err
							return
						}
						if turn.CommandID == "cmd-reconn-1" && turn.SessionID == "sess-reconn-1" {
							if turn.Status != "succeeded" {
								conn2Done <- fmt.Errorf("expected turn succeeded, got %+v", turn)
								return
							}
							mu.Lock()
							conn2Order = append(conn2Order, f.Type)
							mu.Unlock()
							gotTurn = true
						}
					case protocol.FrameCommandResult:
						res, err := protocol.DecodePayload[protocol.CommandResult](f)
						if err != nil {
							conn2Done <- err
							return
						}
						if res.CommandID == "cmd-reconn-1" {
							if res.Status != "succeeded" {
								conn2Done <- fmt.Errorf("expected command succeeded after reconnect, got %+v", res)
								return
							}
							var out struct {
								NativeID string `json:"native_id"`
							}
							if uerr := json.Unmarshal(res.Output, &out); uerr != nil || out.NativeID != "reconnect-native-1" {
								conn2Done <- fmt.Errorf("unexpected command output on conn2: %s (%v)", string(res.Output), uerr)
								return
							}
							mu.Lock()
							conn2Order = append(conn2Order, f.Type)
							mu.Unlock()
							gotCmdRes = true
						}
					}
				}
				conn2Done <- nil
			})

			srv := httptest.NewServer(mux)
			defer srv.Close()

			cfg := &nodecfg.NodeConfig{
				HubURL:         srv.URL,
				NodeID:         "node-reconn-1",
				NodeName:       "reconn-box",
				PrivateKeyPath: keyPath,
				HubPublicKey:   protocol.EncodePublicKey(hubPub),
				Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
				ProxyMode:      nodecfg.ProxyModeDirect,
			}
			d, err := daemon.New(cfg, "0.2.0-test")
			if err != nil {
				t.Fatalf("daemon.New: %v", err)
			}

			runCtx, cancelRun := context.WithCancel(context.Background())
			runErrCh := make(chan error, 1)
			go func() {
				runErrCh <- d.Run(runCtx)
			}()

			select {
			case <-conn1Dropped:
			case <-time.After(6 * time.Second):
				cancelRun()
				t.Fatal("timed out waiting for conn1 drop")
			}

			select {
			case err := <-conn2Done:
				if err != nil {
					cancelRun()
					t.Fatalf("conn2 failed: %v", err)
				}
			case <-time.After(8 * time.Second):
				cancelRun()
				t.Fatal("timed out waiting for conn2 reconnect and flushed results")
			}

			mu.Lock()
			gotOrder := append([]protocol.FrameType(nil), conn2Order...)
			mu.Unlock()
			if len(gotOrder) != 2 || gotOrder[0] != protocol.FrameTurnResult || gotOrder[1] != protocol.FrameCommandResult {
				t.Fatalf("expected [turn_result, command_result] in order on conn2, got %v", gotOrder)
			}

			cancelRun()
			if err := <-runErrCh; err != nil {
				t.Fatalf("daemon.Run error: %v", err)
			}
		})
	}
}
