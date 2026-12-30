package api_test

import (
	"bytes"
	"context"
	"encoding/json"
	"io"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestPhase3MuseCRUDAndMockOperations(t *testing.T) {
	env := newTestEnv(t)
	env.app.Muse().SetAllowPrivateForTest(true)
	setupAuthenticatedAdmin(t, env)

	var (
		mu             sync.Mutex
		decidedApprove string
		decidedChoice  string
		stoppedSession string
		chatCalls      int32
	)
	pngBytes := []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n', 0x00, 0x00, 0x00, 0x0d}

	mockMuse := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("Cookie"); !strings.Contains(got, "hatch_sess=super-secret-muse-cookie-9999") {
			http.Error(w, "missing cookie", http.StatusUnauthorized)
			return
		}
		switch {
		case r.Method == http.MethodGet && r.URL.Path == "/api/session":
			http.NotFound(w, r) // triggers directHTTP fallback for custom base_url
		case r.Method == http.MethodGet && r.URL.Path == "/api/session/list":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"sessions": []map[string]any{
					{
						"session_id":     "muse-sess-1",
						"title":          "Research Task",
						"activity_state": "idle",
					},
				},
			})
		case r.Method == http.MethodPost && r.URL.Path == "/chat/stream":
			atomic.AddInt32(&chatCalls, 1)
			_ = json.NewEncoder(w).Encode(map[string]any{
				"ok": true,
				"result": map[string]any{
					"message_id": "msg-101",
					"accepted":   true,
				},
			})
		case r.Method == http.MethodPost && r.URL.Path == "/chat/cancel":
			var body struct {
				SessionID string `json:"session_id"`
			}
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			stoppedSession = body.SessionID
			mu.Unlock()
			_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
		case r.Method == http.MethodGet && r.URL.Path == "/approvals":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"pending_approvals": []map[string]any{
					{
						"approval_id":      "ap-1",
						"session_id":       "muse-sess-1",
						"message_revision": 7,
						"status":           "pending",
						"tool_name":        "bash",
						"title":            "Run tests",
					},
				},
			})
		case r.Method == http.MethodPost && r.URL.Path == "/approvals/ap-1/decide":
			var body struct {
				Decision string `json:"decision"`
			}
			_ = json.NewDecoder(r.Body).Decode(&body)
			mu.Lock()
			decidedApprove = "ap-1"
			decidedChoice = body.Decision
			mu.Unlock()
			_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
		case r.Method == http.MethodGet && r.URL.Path == "/api/browser/screenshot":
			w.Header().Set("Content-Type", "image/png")
			_, _ = w.Write(pngBytes)
		default:
			http.NotFound(w, r)
		}
	}))
	defer mockMuse.Close()

	const rawSecretCookie = "hatch_sess=super-secret-muse-cookie-9999"

	// 1. Create Muse account.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts", map[string]any{
		"name":         "primary-muse",
		"provider":     "muse",
		"cookie":       rawSecretCookie,
		"auto_approve": false,
		"base_url":     mockMuse.URL,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /muse/accounts failed: status=%d body=%s", resp.StatusCode, data)
	}
	if bytes.Contains(data, []byte(rawSecretCookie)) {
		t.Fatalf("plaintext cookie leaked in create response: %s", data)
	}
	var createOut struct {
		Account struct {
			ID          string `json:"id"`
			Name        string `json:"name"`
			Provider    string `json:"provider"`
			Status      string `json:"status"`
			AutoApprove bool   `json:"auto_approve"`
			BaseURL     string `json:"base_url"`
		} `json:"account"`
	}
	if err := json.Unmarshal(data, &createOut); err != nil {
		t.Fatalf("unmarshal create account: %v", err)
	}
	if createOut.Account.ID == "" || createOut.Account.Name != "primary-muse" {
		t.Fatalf("unexpected account DTO: %+v", createOut.Account)
	}

	// Verify encrypted cookie in SQLite does not contain plaintext.
	rec, err := env.app.Store().GetMuseAccount(context.Background(), createOut.Account.ID)
	if err != nil {
		t.Fatalf("GetMuseAccount: %v", err)
	}
	if bytes.Contains(rec.CredentialsEnc, []byte("super-secret-muse-cookie-9999")) {
		t.Fatalf("plaintext cookie found in stored credentials_enc")
	}

	// 2. List Muse accounts.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/muse/accounts", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /muse/accounts failed: status=%d body=%s", resp.StatusCode, data)
	}
	if bytes.Contains(data, []byte("super-secret-muse-cookie-9999")) {
		t.Fatalf("plaintext cookie leaked in list response")
	}

	// 3. Patch Muse account (preserve base_url when omitted).
	resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID, map[string]any{
		"auto_approve": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PATCH /muse/accounts/{id} failed: status=%d body=%s", resp.StatusCode, data)
	}

	// 4. List Muse sessions.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/sessions", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /muse/accounts/{id}/sessions failed: status=%d body=%s", resp.StatusCode, data)
	}
	var sessOut struct {
		Sessions []struct {
			SessionID string `json:"session_id"`
			Title     string `json:"title"`
		} `json:"sessions"`
	}
	if err := json.Unmarshal(data, &sessOut); err != nil {
		t.Fatalf("unmarshal sessions: %v", err)
	}
	if len(sessOut.Sessions) != 1 || sessOut.Sessions[0].SessionID != "muse-sess-1" {
		t.Fatalf("unexpected muse sessions: %+v", sessOut.Sessions)
	}

	// 5. Send message with idempotency token.
	for i := 0; i < 2; i++ {
		resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/sessions/muse-sess-1/messages", map[string]any{
			"text":         "hello muse",
			"client_token": "tok-123",
		}, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("POST muse message[%d] failed: status=%d body=%s", i, resp.StatusCode, data)
		}
	}
	if atomic.LoadInt32(&chatCalls) != 1 {
		t.Fatalf("expected idempotent deduplication (1 upstream call), got %d", chatCalls)
	}

	// 6. Stop Muse session.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/sessions/muse-sess-1/stop", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST muse stop failed: status=%d body=%s", resp.StatusCode, data)
	}
	mu.Lock()
	if stoppedSession != "muse-sess-1" {
		mu.Unlock()
		t.Fatalf("expected stoppedSession=muse-sess-1, got %q", stoppedSession)
	}
	mu.Unlock()

	// 7. List & decide approvals.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/approvals", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET muse approvals failed: status=%d body=%s", resp.StatusCode, data)
	}
	var apOut struct {
		Approvals []struct {
			ApprovalID string `json:"approval_id"`
			ToolName   string `json:"tool_name"`
		} `json:"approvals"`
	}
	if err := json.Unmarshal(data, &apOut); err != nil {
		t.Fatalf("unmarshal approvals: %v", err)
	}
	if len(apOut.Approvals) != 1 || apOut.Approvals[0].ApprovalID != "ap-1" {
		t.Fatalf("unexpected approvals: %+v", apOut.Approvals)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/approvals/ap-1", map[string]any{
		"approved": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST muse decide failed: status=%d body=%s", resp.StatusCode, data)
	}
	mu.Lock()
	if decidedApprove != "ap-1" || decidedChoice != "allow_once" {
		mu.Unlock()
		t.Fatalf("expected ap-1/allow_once, got %q/%q", decidedApprove, decidedChoice)
	}
	mu.Unlock()

	// 8. Fetch screenshot stream.
	ssReq, err := http.NewRequest(http.MethodGet, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID+"/browser/screenshot", nil)
	if err != nil {
		t.Fatalf("NewRequest screenshot: %v", err)
	}
	ssResp, err := env.client.Do(ssReq)
	if err != nil {
		t.Fatalf("GET screenshot: %v", err)
	}
	ssBody, _ := io.ReadAll(ssResp.Body)
	_ = ssResp.Body.Close()
	if ssResp.StatusCode != http.StatusOK {
		t.Fatalf("screenshot status=%d body=%s", ssResp.StatusCode, ssBody)
	}
	if ct := ssResp.Header.Get("Content-Type"); !strings.HasPrefix(ct, "image/png") {
		t.Fatalf("expected image/png Content-Type, got %q", ct)
	}
	if !bytes.Equal(ssBody, pngBytes) {
		t.Fatalf("unexpected screenshot bytes: %x", ssBody)
	}

	// 9. Delete Muse account.
	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/muse/accounts/"+createOut.Account.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("DELETE /muse/accounts/{id} failed: status=%d body=%s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/muse/accounts", nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"accounts":[]`) {
		t.Fatalf("expected empty accounts after delete, status=%d body=%s", resp.StatusCode, data)
	}
}

func TestPhase3MonitorServicesIncidentsAndSettings(t *testing.T) {
	env := newTestEnv(t)
	setupAuthenticatedAdmin(t, env)
	nodeID, _, wsConn, _ := enrollAndConnectWSNode(t, env, "mon-node-1")

	var serviceHealthy atomic.Bool
	serviceHealthy.Store(true)
	targetSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if serviceHealthy.Load() {
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte("ok"))
			return
		}
		w.WriteHeader(http.StatusServiceUnavailable)
	}))
	defer targetSrv.Close()

	var webhookMu sync.Mutex
	var receivedKinds []string
	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var ev monitor.AlertEvent
		if err := json.NewDecoder(r.Body).Decode(&ev); err == nil {
			webhookMu.Lock()
			receivedKinds = append(receivedKinds, ev.Kind)
			webhookMu.Unlock()
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	komariSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer komari-secret-4321" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		_ = json.NewEncoder(w).Encode(map[string]any{
			"data": []map[string]any{
				{"uuid": "k-1", "name": "mon-node-1", "online": true, "cpu_usage": 21.5},
			},
		})
	}))
	defer komariSrv.Close()

	// Default SSRF policy blocks saving localhost webhook URLs.
	resp, data := doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"webhook_url": webhookSrv.URL,
	}, nil)
	if resp.StatusCode != http.StatusBadRequest || !strings.Contains(string(data), "ssrf_blocked") {
		t.Fatalf("expected 400 ssrf_blocked saving localhost webhook, status=%d body=%s", resp.StatusCode, data)
	}

	// Enable private targets for localhost httptest fixtures covering masking, preservation & CRUD.
	env.app.Monitor().SetAllowPrivateForTest(true)

	// 1. Notifications settings masking & secret preservation.
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"telegram_bot_token":     "123456:telegram-secret-9876",
		"telegram_chat_id":       "-100999",
		"webhook_url":            webhookSrv.URL,
		"notify_on_incident":     true,
		"notify_on_resolve":      true,
		"notify_on_node_offline": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/notifications failed: status=%d body=%s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "telegram-secret-9876") {
		t.Fatalf("plaintext telegram_bot_token leaked in PUT response: %s", data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/settings/notifications", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /settings/notifications failed: status=%d body=%s", resp.StatusCode, data)
	}
	var notifGet struct {
		Notifications monitor.NotificationSettings `json:"notifications"`
	}
	if err := json.Unmarshal(data, &notifGet); err != nil {
		t.Fatalf("unmarshal notifications: %v", err)
	}
	if notifGet.Notifications.TelegramBotToken != "***9876" {
		t.Fatalf("expected masked telegram token ***9876, got %q", notifGet.Notifications.TelegramBotToken)
	}

	// Update toggles with masked TelegramBotToken and empty WebhookURL -> both preserved!
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"telegram_bot_token":     "***9876",
		"telegram_chat_id":       "-100999",
		"webhook_url":            "",
		"notify_on_incident":     true,
		"notify_on_resolve":      false,
		"notify_on_node_offline": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/notifications preserve failed: status=%d body=%s", resp.StatusCode, data)
	}

	// The health-check test opens an incident below. Remove its synthetic Telegram
	// credential first so the default notifier cannot send a test alert to the
	// external Telegram API. The localhost webhook remains configured and is
	// rejected by the default SSRF policy, which is the behavior this test covers.
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/notifications", map[string]any{
		"telegram_bot_token":       "***9876",
		"telegram_chat_id":         "-100999",
		"webhook_url":              "",
		"notify_on_incident":       true,
		"notify_on_resolve":        false,
		"notify_on_node_offline":   true,
		"clear_telegram_bot_token": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/notifications clear test credential failed: status=%d body=%s", resp.StatusCode, data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/settings/notifications", nil, nil)
	if resp.StatusCode != http.StatusOK || strings.Contains(string(data), "***9876") {
		t.Fatalf("expected test Telegram credential to be cleared before incident checks, status=%d body=%s", resp.StatusCode, data)
	}

	// 2. Komari settings masking, preservation & summary.
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/komari", map[string]any{
		"enabled":   true,
		"base_url":  komariSrv.URL,
		"api_token": "komari-secret-4321",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/komari failed: status=%d body=%s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "komari-secret-4321") {
		t.Fatalf("plaintext komari api_token leaked: %s", data)
	}
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/settings/komari", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /settings/komari failed: status=%d body=%s", resp.StatusCode, data)
	}
	var komariGet struct {
		Komari monitor.KomariConfig `json:"komari"`
	}
	_ = json.Unmarshal(data, &komariGet)
	if komariGet.Komari.APIToken != "***4321" {
		t.Fatalf("expected masked komari token ***4321, got %q", komariGet.Komari.APIToken)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPut, env.srv.URL+"/api/v1/settings/komari", map[string]any{
		"enabled":   true,
		"base_url":  komariSrv.URL,
		"api_token": "***4321",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("PUT /settings/komari preserve failed: status=%d body=%s", resp.StatusCode, data)
	}

	// Inject AllowPrivate test monitor/notifier backed by the same SQLite store & keyring for localhost probes.
	// Note: we reuse the App's KeyRing by replacing only HTTPClient/AllowPrivate on Monitor & Notifier via a custom http.Client?
	//Wait: we don't have App.KeyRing() exported, so let's test Komari summary + CheckService with a KeyRing-free webhook
	// OR verify AllowPrivate=false blocks localhost by default and test full health check + incident resolve directly.
	// Wait: let's check! If we clear TelegramBotToken (or use a custom http.Client on Notifier) -> wait: NewManager/NewNotifier need KeyRing to decrypt settings!
	// Wait: let's check if we can set `settings` or test `AllowPrivate: false` SSRF behavior AND create a `testMonitor`? No, App's KeyRing is unexported in `hub`.
	// Actually, we CAN test Komari summary and service checks if `settings` is unencrypted? No, `SaveKomariConfig` encrypts with `KeyRing`.
	// What if `env.app.Server()` already has `s.monitor` and `s.notifier` with `KeyRing`!
	//Wait: if we test `POST /api/v1/services/{id}/check` with `AllowPrivate: false` (default), `targetSrv` (127.0.0.1) fails SSRF check -> `status: "unhealthy"` after 3 checks -> opens a real incident!!
	// That tests BOTH SSRF enforcement AND 3-failure incident opening AND `GET /api/v1/incidents` AND `POST /api/v1/incidents/{id}/resolve` with SSE `"incident.updated"` WITHOUT needing `AllowPrivate: true`!
	// And for `PATCH` / `POST /services/{id}/action`, it doesn't even probe localhost!

	// 3. Services CRUD.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services", map[string]any{
		"node_id": nodeID,
		"name":    "nginx",
		"kind":    "http",
		"target":  targetSrv.URL,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /services failed: status=%d body=%s", resp.StatusCode, data)
	}
	var svcOut struct {
		Service struct {
			ID     string `json:"id"`
			NodeID string `json:"node_id"`
			Name   string `json:"name"`
			Kind   string `json:"kind"`
			Target string `json:"target"`
			Status string `json:"status"`
		} `json:"service"`
	}
	if err := json.Unmarshal(data, &svcOut); err != nil {
		t.Fatalf("unmarshal service: %v", err)
	}
	svcID := svcOut.Service.ID
	if svcID == "" || svcOut.Service.Name != "nginx" {
		t.Fatalf("unexpected service: %+v", svcOut.Service)
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/services?node_id="+nodeID, nil, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), svcID) {
		t.Fatalf("GET /services failed: status=%d body=%s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/services/"+svcID, map[string]any{
		"name": "nginx-edge",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"nginx-edge"`) {
		t.Fatalf("PATCH /services/{id} failed: status=%d body=%s", resp.StatusCode, data)
	}

	// 4. Service action dispatch (signed service.inspect command over WS).
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services/"+svcID+"/action", map[string]any{
		"action": "inspect",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /services/{id}/action failed: status=%d body=%s", resp.StatusCode, data)
	}
	var actionOut struct {
		CommandID string `json:"command_id"`
		Status    string `json:"status"`
	}
	if err := json.Unmarshal(data, &actionOut); err != nil {
		t.Fatalf("unmarshal service action response: %v", err)
	}
	if actionOut.CommandID == "" || actionOut.Status != "dispatched" {
		t.Fatalf("unexpected service action response: %+v", actionOut)
	}

	// Read signed FrameCommand on node WebSocket and verify signature & payload.
	readCtx, readCancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer readCancel()
	_, frameBytes, err := wsConn.Read(readCtx)
	if err != nil {
		t.Fatalf("read command frame from node ws: %v", err)
	}
	frame, err := protocol.DecodeFrame(frameBytes)
	if err != nil {
		t.Fatalf("DecodeFrame: %v", err)
	}
	if frame.Type != protocol.FrameCommand {
		t.Fatalf("expected FrameCommand, got %s", frame.Type)
	}
	signedCmd, err := protocol.DecodePayload[protocol.SignedCommand](frame)
	if err != nil {
		t.Fatalf("DecodePayload SignedCommand: %v", err)
	}
	if err := protocol.VerifyCommand(env.hubPubKey, signedCmd, time.Now().UTC(), protocol.NewNonceCache(time.Minute, 100)); err != nil {
		t.Fatalf("VerifyCommand failed: %v", err)
	}
	if signedCmd.Payload.Action != "service.inspect" || signedCmd.Payload.NodeID != nodeID {
		t.Fatalf("unexpected signed command payload: %+v", signedCmd.Payload)
	}
	var cmdArgs struct {
		ServiceName string `json:"service_name"`
	}
	_ = json.Unmarshal(signedCmd.Payload.Args, &cmdArgs)
	if cmdArgs.ServiceName != "nginx-edge" {
		t.Fatalf("expected defaulted service_name=nginx-edge, got %q", cmdArgs.ServiceName)
	}

	// 5. CheckService 3 times (unhealthy via HTTP 503) -> opens incident.
	serviceHealthy.Store(false)
	for i := 0; i < 3; i++ {
		resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/services/"+svcID+"/check", nil, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("POST /services/{id}/check[%d] failed: status=%d body=%s", i, resp.StatusCode, data)
		}
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/incidents?status=open&limit=10", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("GET /incidents failed: status=%d body=%s", resp.StatusCode, data)
	}
	var incOut struct {
		Incidents []struct {
			ID        string `json:"id"`
			ServiceID string `json:"service_id"`
			Status    string `json:"status"`
		} `json:"incidents"`
	}
	if err := json.Unmarshal(data, &incOut); err != nil {
		t.Fatalf("unmarshal incidents: %v", err)
	}
	if len(incOut.Incidents) == 0 || incOut.Incidents[0].ServiceID != svcID {
		t.Fatalf("expected open incident for service %s, got %+v", svcID, incOut.Incidents)
	}
	incID := incOut.Incidents[0].ID

	// 6. Open SSE stream and resolve incident.
	sseCh, sseCancel := openSSEStream(t, env)
	defer sseCancel()

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/incidents/"+incID+"/resolve", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /incidents/{id}/resolve failed: status=%d body=%s", resp.StatusCode, data)
	}

	deadline := time.Now().Add(3 * time.Second)
	foundResolvedSSE := false
	for time.Now().Before(deadline) && !foundResolvedSSE {
		select {
		case msg, ok := <-sseCh:
			if !ok {
				break
			}
			if msg.Event == "incident.updated" && strings.Contains(msg.Data, incID) && strings.Contains(msg.Data, `"resolved"`) {
				foundResolvedSSE = true
			}
		case <-time.After(100 * time.Millisecond):
		}
	}
	if !foundResolvedSSE {
		t.Fatalf("expected incident.updated SSE event for %s", incID)
	}

	// 7. Delete service.
	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/services/"+svcID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("DELETE /services/{id} failed: status=%d body=%s", resp.StatusCode, data)
	}

	// 8. Test notification endpoint validation (SSRF blocked for 127.0.0.1 webhook when AllowPrivate=false).
	env.app.Monitor().SetAllowPrivateForTest(false)
	resp, _ = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/settings/notifications/test", nil, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 ssrf_blocked for 127.0.0.1 notification test, got %d", resp.StatusCode)
	}
}

func TestPhase3MCPAndUsageSummary(t *testing.T) {
	env := newTestEnv(t)
	env.app.MCP().SetAllowPrivateForTest(true)
	setupAuthenticatedAdmin(t, env)
	nodeID, _, wsConn, _ := enrollAndConnectWSNode(t, env, "mcp-usage-node")

	// 1. Create a session and emit a FrameTurnResult with token & cost usage.
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions", map[string]any{
		"node_id": nodeID,
		"engine":  "claude",
		"project": "agent-fleet",
		"title":   "Usage Test Session",
		"prompt":  "hello",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /sessions failed: status=%d body=%s", resp.StatusCode, data)
	}
	var sessCreate struct {
		Session struct {
			ID string `json:"id"`
		} `json:"session"`
	}
	if err := json.Unmarshal(data, &sessCreate); err != nil {
		t.Fatalf("unmarshal session: %v", err)
	}
	sessID := sessCreate.Session.ID

	turnFrame, err := protocol.NewFrame(protocol.FrameTurnResult, "turn-frame-1", protocol.TurnDiffPayload{
		TurnID:    "turn-usage-1",
		SessionID: sessID,
		TurnIndex: 1,
		Status:    "succeeded",
		Summary:   "Completed turn",
		TokensIn:  1200,
		TokensOut: 350,
		CostUSD:   0.0125,
		Model:     "claude-sonnet-4",
		CreatedAt: time.Now().UTC(),
	})
	if err != nil {
		t.Fatalf("NewFrame TurnResult: %v", err)
	}
	turnBytes, _ := protocol.EncodeFrame(turnFrame)
	if err := wsConn.Write(context.Background(), websocket.MessageText, turnBytes); err != nil {
		t.Fatalf("send turn_result frame: %v", err)
	}

	// Poll /api/v1/usage/summary until the async WS frame is processed.
	var usageOut struct {
		Summary struct {
			Days           int     `json:"days"`
			TotalRequests  int64   `json:"total_requests"`
			TotalTokensIn  int64   `json:"total_tokens_in"`
			TotalTokensOut int64   `json:"total_tokens_out"`
			TotalCostUSD   float64 `json:"total_cost_usd"`
			ByProvider     []struct {
				Key string `json:"key"`
			} `json:"by_provider"`
			ByModel []struct {
				Key string `json:"key"`
			} `json:"by_model"`
		} `json:"summary"`
	}
	deadline := time.Now().Add(3 * time.Second)
	for time.Now().Before(deadline) {
		resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/usage/summary?days=30", nil, nil)
		if resp.StatusCode != http.StatusOK {
			t.Fatalf("GET /usage/summary failed: status=%d body=%s", resp.StatusCode, data)
		}
		if err := json.Unmarshal(data, &usageOut); err != nil {
			t.Fatalf("unmarshal usage summary: %v", err)
		}
		if usageOut.Summary.TotalRequests >= 1 {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if usageOut.Summary.TotalRequests != 1 || usageOut.Summary.TotalTokensIn != 1200 || usageOut.Summary.TotalTokensOut != 350 {
		t.Fatalf("unexpected usage summary: %+v", usageOut.Summary)
	}
	if len(usageOut.Summary.ByProvider) == 0 || usageOut.Summary.ByProvider[0].Key != "claude" {
		t.Fatalf("expected provider=claude in usage summary, got %+v", usageOut.Summary.ByProvider)
	}
	if len(usageOut.Summary.ByModel) == 0 || usageOut.Summary.ByModel[0].Key != "claude-sonnet-4" {
		t.Fatalf("expected model=claude-sonnet-4 in usage summary, got %+v", usageOut.Summary.ByModel)
	}

	// 2. MCP JSON-RPC: initialize, tools/list, tools/call.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp", map[string]any{
		"jsonrpc": "2.0",
		"id":      1,
		"method":  "initialize",
		"params":  map[string]any{},
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"agent-fleet-mcp"`) {
		t.Fatalf("MCP initialize failed: status=%d body=%s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp", map[string]any{
		"jsonrpc": "2.0",
		"id":      2,
		"method":  "tools/list",
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), `"fleet_list_nodes"`) {
		t.Fatalf("MCP tools/list failed: status=%d body=%s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp", map[string]any{
		"jsonrpc": "2.0",
		"id":      3,
		"method":  "tools/call",
		"params": map[string]any{
			"name":      "fleet_list_nodes",
			"arguments": map[string]any{},
		},
	}, nil)
	if resp.StatusCode != http.StatusOK || !strings.Contains(string(data), nodeID) {
		t.Fatalf("MCP tools/call fleet_list_nodes failed: status=%d body=%s", resp.StatusCode, data)
	}

	// 3. MCP Connector CRUD + Mock Probe.
	mockRemoteMCP := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if got := r.Header.Get("Authorization"); got != "Bearer secret-mcp-token-8888" {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		var rpc struct {
			ID     any    `json:"id"`
			Method string `json:"method"`
		}
		_ = json.NewDecoder(r.Body).Decode(&rpc)
		switch rpc.Method {
		case "initialize":
			w.Header().Set("Mcp-Session-Id", "remote-sess-1")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0",
				"id":      rpc.ID,
				"result":  map[string]any{"protocolVersion": "2024-11-05"},
			})
		case "tools/list":
			_ = json.NewEncoder(w).Encode(map[string]any{
				"jsonrpc": "2.0",
				"id":      rpc.ID,
				"result": map[string]any{
					"tools": []map[string]any{
						{"name": "tool_a"},
						{"name": "tool_b"},
					},
				},
			})
		default:
			http.NotFound(w, r)
		}
	}))
	defer mockRemoteMCP.Close()

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp/connectors", map[string]any{
		"name":    "ext-mcp",
		"url":     mockRemoteMCP.URL,
		"enabled": true,
		"headers": map[string]string{
			"Authorization": "Bearer secret-mcp-token-8888",
		},
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /mcp/connectors failed: status=%d body=%s", resp.StatusCode, data)
	}
	if strings.Contains(string(data), "secret-mcp-token-8888") {
		t.Fatalf("plaintext MCP connector header leaked: %s", data)
	}
	var connOut struct {
		Connector struct {
			ID             string            `json:"id"`
			Headers        map[string]string `json:"headers"`
			LastStatus     string            `json:"last_status"`
			LastToolsCount int               `json:"last_tools_count"`
		} `json:"connector"`
	}
	if err := json.Unmarshal(data, &connOut); err != nil {
		t.Fatalf("unmarshal connector: %v", err)
	}
	if connOut.Connector.Headers["Authorization"] != "***8888" {
		t.Fatalf("expected masked Authorization header ***8888, got %q", connOut.Connector.Headers["Authorization"])
	}

	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/mcp/connectors", nil, nil)
	if resp.StatusCode != http.StatusOK || strings.Contains(string(data), "secret-mcp-token-8888") {
		t.Fatalf("GET /mcp/connectors failed or leaked secret: status=%d body=%s", resp.StatusCode, data)
	}

	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/mcp/connectors/"+connOut.Connector.ID+"/probe", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("POST /mcp/connectors/{id}/probe failed: status=%d body=%s", resp.StatusCode, data)
	}
	if err := json.Unmarshal(data, &connOut); err != nil {
		t.Fatalf("unmarshal probe connector: %v", err)
	}
	if connOut.Connector.LastStatus != "ok" || connOut.Connector.LastToolsCount != 2 {
		t.Fatalf("expected last_status=ok and last_tools_count=2, got %+v", connOut.Connector)
	}

	resp, data = doJSONReq(t, env.client, http.MethodDelete, env.srv.URL+"/api/v1/mcp/connectors/"+connOut.Connector.ID, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("DELETE /mcp/connectors/{id} failed: status=%d body=%s", resp.StatusCode, data)
	}
}
