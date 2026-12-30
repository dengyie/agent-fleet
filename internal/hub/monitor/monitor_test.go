package monitor

import (
	"context"
	"crypto/rand"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

func openMonitorTestDeps(t *testing.T) (*store.Store, *hubcrypto.KeyRing, *realtime.Broker) {
	t.Helper()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() {
		if err := st.Close(); err != nil {
			t.Errorf("close store: %v", err)
		}
	})

	key := make([]byte, hubcrypto.KeySize)
	if _, err := rand.Read(key); err != nil {
		t.Fatalf("generate key: %v", err)
	}
	kr, err := hubcrypto.NewKeyRing(key)
	if err != nil {
		t.Fatalf("new keyring: %v", err)
	}
	return st, kr, realtime.NewBroker()
}

type roundTripFunc func(*http.Request) (*http.Response, error)

func (f roundTripFunc) RoundTrip(r *http.Request) (*http.Response, error) {
	return f(r)
}

type staticInspector struct {
	state string
	err   error
}

func (s staticInspector) InspectService(_ context.Context, _ string, _ store.ServiceRecord) (string, error) {
	return s.state, s.err
}

func TestSSRFProtection(t *testing.T) {
	blockedURLs := []string{
		"http://127.0.0.1",
		"http://127.0.0.1:8080/healthz",
		"http://[::1]:8080/healthz",
		"http://[::ffff:127.0.0.1]/healthz",
		"http://169.254.169.254/latest/meta-data/",
		"http://10.0.0.1/status",
		"http://172.16.5.4/status",
		"http://192.168.1.10/status",
		"http://0.0.0.0/status",
		"file:///etc/passwd",
		"ftp://example.com/resource",
	}

	for _, raw := range blockedURLs {
		if _, err := ValidateProbeURL(raw, false); !errors.Is(err, ErrSSRFBlocked) {
			t.Fatalf("expected ErrSSRFBlocked for %q, got %v", raw, err)
		}
	}

	// Non-HTTP schemes remain blocked even when allowPrivate=true.
	if _, err := ValidateProbeURL("file:///etc/passwd", true); !errors.Is(err, ErrSSRFBlocked) {
		t.Fatalf("expected file:// blocked even with allowPrivate=true, got %v", err)
	}

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	// Dialer Control hook blocks loopback dial when allowPrivate=false.
	strictClient := SafeHTTPClient(2*time.Second, false)
	if _, err := strictClient.Get(srv.URL); err == nil || !errors.Is(err, ErrSSRFBlocked) {
		t.Fatalf("expected SafeHTTPClient(allowPrivate=false) dial to block loopback, got %v", err)
	}

	// CheckRedirect blocks 302 redirects to loopback/metadata IPs.
	redirectClient := SafeHTTPClient(2*time.Second, false)
	redirectClient.Transport = roundTripFunc(func(req *http.Request) (*http.Response, error) {
		resp := &http.Response{
			StatusCode: http.StatusFound,
			Header:     make(http.Header),
			Body:       http.NoBody,
			Request:    req,
		}
		resp.Header.Set("Location", "http://127.0.0.1:9000/internal")
		return resp, nil
	})
	if _, err := redirectClient.Get("http://93.184.216.34/start"); err == nil || !errors.Is(err, ErrSSRFBlocked) {
		t.Fatalf("expected redirect to loopback to be blocked with ErrSSRFBlocked, got %v", err)
	}

	// Controlled httptest server is allowed when allowPrivate=true.
	if _, err := ValidateProbeURL(srv.URL, true); err != nil {
		t.Fatalf("ValidateProbeURL(allowPrivate=true): %v", err)
	}
	permissiveClient := SafeHTTPClient(2*time.Second, true)
	resp, err := permissiveClient.Get(srv.URL)
	if err != nil {
		t.Fatalf("SafeHTTPClient(allowPrivate=true) Get: %v", err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 OK, got %d", resp.StatusCode)
	}
}

func TestEncryptedSettingsAndMasking(t *testing.T) {
	st, kr, _ := openMonitorTestDeps(t)
	ctx := context.Background()

	notifCfg := NotificationSettings{
		TelegramBotToken:    "123456:ABC-DEF-SECRET-9876",
		TelegramChatID:      "-100999",
		WebhookURL:          "https://hooks.example.com/alert",
		NotifyOnIncident:    true,
		NotifyOnResolve:     true,
		NotifyOnNodeOffline: false,
	}
	if err := SaveNotificationSettings(ctx, st, kr, notifCfg); err != nil {
		t.Fatalf("SaveNotificationSettings: %v", err)
	}

	rawSetting, err := st.GetSetting(ctx, SettingsKeyNotifications)
	if err != nil {
		t.Fatalf("GetSetting(notifications): %v", err)
	}
	if !rawSetting.Encrypted || strings.Contains(string(rawSetting.ValueJSON), "SECRET-9876") {
		t.Fatalf("expected encrypted notification setting without plaintext secret, got %+v", rawSetting)
	}

	loadedNotif, err := LoadNotificationSettings(ctx, st, kr)
	if err != nil {
		t.Fatalf("LoadNotificationSettings: %v", err)
	}
	if loadedNotif != notifCfg {
		t.Fatalf("loaded notification settings mismatch: got %+v want %+v", loadedNotif, notifCfg)
	}
	maskedNotif := MaskedNotificationSettings(loadedNotif)
	if maskedNotif.TelegramBotToken != "***9876" {
		t.Fatalf("expected masked bot token ***9876, got %q", maskedNotif.TelegramBotToken)
	}
	if !strings.HasPrefix(maskedNotif.WebhookURL, "***") || strings.Contains(maskedNotif.WebhookURL, "hooks.example.com") {
		t.Fatalf("expected masked webhook url, got %q", maskedNotif.WebhookURL)
	}

	komariCfg := KomariConfig{
		Enabled:  true,
		BaseURL:  "https://komari.example.com/",
		APIToken: "komari-secret-4321",
	}
	if err := SaveKomariConfig(ctx, st, kr, komariCfg); err != nil {
		t.Fatalf("SaveKomariConfig: %v", err)
	}
	loadedKomari, err := LoadKomariConfig(ctx, st, kr)
	if err != nil {
		t.Fatalf("LoadKomariConfig: %v", err)
	}
	if !loadedKomari.Enabled || loadedKomari.BaseURL != "https://komari.example.com" || loadedKomari.APIToken != komariCfg.APIToken {
		t.Fatalf("loaded komari mismatch: %+v", loadedKomari)
	}
	if masked := MaskedKomariConfig(loadedKomari); masked.APIToken != "***4321" {
		t.Fatalf("expected masked komari token ***4321, got %q", masked.APIToken)
	}
}

func TestFourDimensionsAndStaleTTL(t *testing.T) {
	st, kr, broker := openMonitorTestDeps(t)
	ctx := context.Background()

	appSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(http.StatusOK)
	}))
	defer appSrv.Close()

	komariSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewEncoder(w).Encode(map[string]any{
			"status": "success",
			"data": []map[string]any{
				{"uuid": "k-1", "name": "edge-node-1", "online": true},
			},
		})
	}))
	defer komariSrv.Close()

	if err := SaveKomariConfig(ctx, st, kr, KomariConfig{
		Enabled: true,
		BaseURL: komariSrv.URL,
	}); err != nil {
		t.Fatalf("SaveKomariConfig: %v", err)
	}

	now := time.Date(2026, 12, 7, 10, 0, 0, 0, time.UTC)
	node, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:         "node-4d",
		Name:       "edge-node-1",
		PublicKey:  "pk-4d",
		Status:     "online",
		LastSeenAt: &now,
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	svc, err := st.UpsertService(ctx, store.ServiceRecord{
		NodeID: node.ID,
		Name:   "gateway-api",
		Kind:   "http",
		Target: appSrv.URL,
	})
	if err != nil {
		t.Fatalf("UpsertService: %v", err)
	}

	currentTime := now
	mgr := NewManager(ManagerConfig{
		Store:        st,
		KeyRing:      kr,
		Broker:       broker,
		Inspector:    staticInspector{state: "running"},
		Interval:     30 * time.Second,
		AllowPrivate: true,
		Now:          func() time.Time { return currentTime },
	})

	// All 4 dimensions healthy.
	res, err := mgr.CheckService(ctx, svc.ID)
	if err != nil {
		t.Fatalf("CheckService(healthy): %v", err)
	}
	meta := parseServiceMeta(res.MetaJSON)
	if res.Status != StatusHealthy ||
		meta.Dimensions.HostReachability != StatusHealthy ||
		meta.Dimensions.ProcessState != StatusHealthy ||
		meta.Dimensions.ApplicationHealth != StatusHealthy ||
		meta.Dimensions.ExternalAvailability != StatusHealthy ||
		meta.Dimensions.OverallStatus != StatusHealthy {
		t.Fatalf("expected all 4 dimensions healthy, got status=%q dims=%+v", res.Status, meta.Dimensions)
	}

	// Advance time past 2*interval (60s) without node heartbeat -> HostReachability degrades.
	currentTime = now.Add(90 * time.Second)
	resDegraded, err := mgr.CheckService(ctx, svc.ID)
	if err != nil {
		t.Fatalf("CheckService(degraded host): %v", err)
	}
	metaDegraded := parseServiceMeta(resDegraded.MetaJSON)
	if metaDegraded.Dimensions.HostReachability != StatusDegraded ||
		metaDegraded.Dimensions.ApplicationHealth != StatusHealthy ||
		resDegraded.Status != StatusDegraded {
		t.Fatalf("expected degraded host & overall status, got status=%q dims=%+v", resDegraded.Status, metaDegraded.Dimensions)
	}

	// Node goes offline -> HostReachability unhealthy -> OverallStatus unhealthy.
	if err := st.SetNodeStatus(ctx, node.ID, "offline"); err != nil {
		t.Fatalf("SetNodeStatus: %v", err)
	}
	resOffline, err := mgr.CheckService(ctx, svc.ID)
	if err != nil {
		t.Fatalf("CheckService(offline node): %v", err)
	}
	if resOffline.Status != StatusUnhealthy {
		t.Fatalf("expected unhealthy when node offline, got %q", resOffline.Status)
	}

	// EvaluateStale transitions services older than 2*interval to unknown cleanly.
	staleCount, err := mgr.EvaluateStale(ctx, currentTime.Add(65*time.Second))
	if err != nil {
		t.Fatalf("EvaluateStale: %v", err)
	}
	if staleCount != 1 {
		t.Fatalf("expected 1 stale service transitioned, got %d", staleCount)
	}
	gotStale, err := st.GetService(ctx, svc.ID)
	if err != nil {
		t.Fatalf("GetService after EvaluateStale: %v", err)
	}
	if gotStale.Status != StatusUnknown {
		t.Fatalf("expected status unknown after stale TTL, got %q", gotStale.Status)
	}
	if gotStale.LastCheckedAt == nil || !gotStale.LastCheckedAt.Equal(currentTime) {
		t.Fatalf("expected LastCheckedAt preserved (%v), got %v", currentTime, gotStale.LastCheckedAt)
	}
}

func TestIncidentEngineAndNotifier(t *testing.T) {
	st, kr, broker := openMonitorTestDeps(t)
	ctx := context.Background()

	_, evCh, unsub := broker.Subscribe()
	defer unsub()

	var (
		webhookEvents  []AlertEvent
		telegramBodies []map[string]string
	)
	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var ev AlertEvent
		if err := json.NewDecoder(r.Body).Decode(&ev); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		webhookEvents = append(webhookEvents, ev)
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	telegramSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasPrefix(r.URL.Path, "/bot") || !strings.HasSuffix(r.URL.Path, "/sendMessage") {
			w.WriteHeader(http.StatusNotFound)
			return
		}
		var body map[string]string
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		telegramBodies = append(telegramBodies, body)
		w.WriteHeader(http.StatusOK)
	}))
	defer telegramSrv.Close()

	if err := SaveNotificationSettings(ctx, st, kr, NotificationSettings{
		TelegramBotToken:    "tg-token-12345",
		TelegramChatID:      "424242",
		WebhookURL:          webhookSrv.URL,
		NotifyOnIncident:    true,
		NotifyOnResolve:     true,
		NotifyOnNodeOffline: true,
	}); err != nil {
		t.Fatalf("SaveNotificationSettings: %v", err)
	}

	var statusCode atomic.Int32
	statusCode.Store(http.StatusServiceUnavailable)
	targetSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.WriteHeader(int(statusCode.Load()))
	}))
	defer targetSrv.Close()

	now := time.Date(2026, 12, 7, 11, 0, 0, 0, time.UTC)
	node, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:         "node-inc-1",
		Name:       "inc-node",
		PublicKey:  "pk-inc",
		Status:     "online",
		LastSeenAt: &now,
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	svc, err := st.UpsertService(ctx, store.ServiceRecord{
		NodeID: node.ID,
		Name:   "orders-api",
		Kind:   "http",
		Target: targetSrv.URL,
	})
	if err != nil {
		t.Fatalf("UpsertService: %v", err)
	}

	notifier := NewNotifier(NotifierConfig{
		Store:           st,
		KeyRing:         kr,
		TelegramBaseURL: telegramSrv.URL,
		AllowPrivate:    true,
	})
	mgr := NewManager(ManagerConfig{
		Store:        st,
		KeyRing:      kr,
		Broker:       broker,
		Notifier:     notifier,
		Interval:     30 * time.Second,
		AllowPrivate: true,
		Now:          func() time.Time { return now },
	})

	collectIncidentSSE := func() []store.IncidentRecord {
		var out []store.IncidentRecord
		for {
			select {
			case ev := <-evCh:
				if ev.Type == "incident.updated" {
					var inc store.IncidentRecord
					if err := json.Unmarshal(ev.Data, &inc); err != nil {
						t.Fatalf("unmarshal incident.updated SSE: %v", err)
					}
					out = append(out, inc)
				}
			default:
				return out
			}
		}
	}

	// Failure 1 & 2: must NOT open incident or notify.
	for i := 1; i <= 2; i++ {
		if _, err := mgr.CheckService(ctx, svc.ID); err != nil {
			t.Fatalf("CheckService fail %d: %v", i, err)
		}
		if _, err := st.FindOpenIncidentByService(ctx, svc.ID); !errors.Is(err, store.ErrNotFound) {
			t.Fatalf("fail %d should not open incident, got %v", i, err)
		}
		if len(webhookEvents) != 0 || len(telegramBodies) != 0 {
			t.Fatalf("fail %d should not notify", i)
		}
	}

	// Failure 3: opens incident, emits SSE, notifies both Webhook and Telegram.
	if _, err := mgr.CheckService(ctx, svc.ID); err != nil {
		t.Fatalf("CheckService fail 3: %v", err)
	}
	openInc, err := st.FindOpenIncidentByService(ctx, svc.ID)
	if err != nil {
		t.Fatalf("expected open incident on 3rd failure: %v", err)
	}
	if openInc.Severity != "critical" || openInc.Status != "open" {
		t.Fatalf("unexpected open incident: %+v", openInc)
	}
	if len(webhookEvents) != 1 || webhookEvents[0].Kind != "incident.opened" {
		t.Fatalf("expected 1 webhook incident.opened event, got %+v", webhookEvents)
	}
	if len(telegramBodies) != 1 || telegramBodies[0]["chat_id"] != "424242" {
		t.Fatalf("expected 1 telegram message to chat 424242, got %+v", telegramBodies)
	}
	sseEvents := collectIncidentSSE()
	if len(sseEvents) != 1 || sseEvents[0].ID != openInc.ID || sseEvents[0].Status != "open" {
		t.Fatalf("expected 1 open incident.updated SSE event, got %+v", sseEvents)
	}

	// Pass 1: incident stays open, no resolve notification.
	statusCode.Store(http.StatusOK)
	if _, err := mgr.CheckService(ctx, svc.ID); err != nil {
		t.Fatalf("CheckService pass 1: %v", err)
	}
	if _, err := st.FindOpenIncidentByService(ctx, svc.ID); err != nil {
		t.Fatalf("expected incident to remain open after 1 pass: %v", err)
	}
	if len(webhookEvents) != 1 || len(telegramBodies) != 1 {
		t.Fatalf("pass 1 should not send resolve notification")
	}

	// Pass 2: auto-resolves incident, emits SSE, notifies both Webhook and Telegram.
	if _, err := mgr.CheckService(ctx, svc.ID); err != nil {
		t.Fatalf("CheckService pass 2: %v", err)
	}
	if _, err := st.FindOpenIncidentByService(ctx, svc.ID); !errors.Is(err, store.ErrNotFound) {
		t.Fatalf("expected incident resolved after 2 passes, got %v", err)
	}
	if len(webhookEvents) != 2 || webhookEvents[1].Kind != "incident.resolved" {
		t.Fatalf("expected webhook incident.resolved event, got %+v", webhookEvents)
	}
	if len(telegramBodies) != 2 {
		t.Fatalf("expected 2nd telegram message on resolve, got %+v", telegramBodies)
	}
	sseResolve := collectIncidentSSE()
	if len(sseResolve) != 1 || sseResolve[0].ID != openInc.ID || sseResolve[0].Status != "resolved" {
		t.Fatalf("expected resolved incident.updated SSE event, got %+v", sseResolve)
	}

	// TestNotification delivers "test" event.
	if err := notifier.TestNotification(ctx); err != nil {
		t.Fatalf("TestNotification: %v", err)
	}
	if len(webhookEvents) != 3 || webhookEvents[2].Kind != "test" || len(telegramBodies) != 3 {
		t.Fatalf("expected test notification on both channels, got webhook=%+v tg=%d", webhookEvents, len(telegramBodies))
	}
}

func TestKomariReadOnlySummary(t *testing.T) {
	st, kr, _ := openMonitorTestDeps(t)
	ctx := context.Background()

	var authHeader string
	komariSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/api/nodes":
			authHeader = r.Header.Get("Authorization")
			_ = json.NewEncoder(w).Encode(map[string]any{
				"status": "success",
				"data": []map[string]any{
					{
						"uuid":            "km-1",
						"name":            "tokyo-1",
						"region":          "JP",
						"os":              "linux",
						"online":          true,
						"cpu_usage":       23.5,
						"mem_used_bytes":  1024,
						"mem_total_bytes": 4096,
					},
					{
						"uuid":   "km-2",
						"name":   "frankfurt-1",
						"region": "DE",
						"status": "offline",
					},
				},
			})
		default:
			w.WriteHeader(http.StatusNotFound)
		}
	}))
	defer komariSrv.Close()

	if err := SaveKomariConfig(ctx, st, kr, KomariConfig{
		Enabled:  true,
		BaseURL:  komariSrv.URL,
		APIToken: "komari-readonly-tok",
	}); err != nil {
		t.Fatalf("SaveKomariConfig: %v", err)
	}

	mgr := NewManager(ManagerConfig{
		Store:        st,
		KeyRing:      kr,
		AllowPrivate: true,
	})

	summary, err := mgr.FetchKomariSummary(ctx)
	if err != nil {
		t.Fatalf("FetchKomariSummary: %v", err)
	}
	if authHeader != "Bearer komari-readonly-tok" {
		t.Fatalf("expected Bearer auth header, got %q", authHeader)
	}
	if !summary.Enabled || summary.TotalNodes != 2 || summary.OnlineNodes != 1 || len(summary.Nodes) != 2 {
		t.Fatalf("unexpected KomariSummary: %+v", summary)
	}
	if summary.Nodes[0].Name != "tokyo-1" || !summary.Nodes[0].Online || summary.Nodes[1].Online {
		t.Fatalf("unexpected Komari nodes: %+v", summary.Nodes)
	}
}

func TestV64ApprovalWorkflowNotificationsAndRedaction(t *testing.T) {
	st, kr, _ := openMonitorTestDeps(t)
	ctx := context.Background()

	var (
		webhookEvents  []AlertEvent
		telegramBodies []map[string]string
	)
	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var ev AlertEvent
		if err := json.NewDecoder(r.Body).Decode(&ev); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		webhookEvents = append(webhookEvents, ev)
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	telegramSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var body map[string]string
		if err := json.NewDecoder(r.Body).Decode(&body); err != nil {
			w.WriteHeader(http.StatusBadRequest)
			return
		}
		telegramBodies = append(telegramBodies, body)
		w.WriteHeader(http.StatusOK)
	}))
	defer telegramSrv.Close()

	notifier := NewNotifier(NotifierConfig{
		Store:           st,
		KeyRing:         kr,
		TelegramBaseURL: telegramSrv.URL,
		AllowPrivate:    true,
	})

	// Initially disabled -> should NOT deliver approval or workflow events.
	if err := SaveNotificationSettings(ctx, st, kr, NotificationSettings{
		TelegramBotToken: "tg-token-v64",
		TelegramChatID:   "777",
		WebhookURL:       webhookSrv.URL,
		NotifyOnApproval: false,
		NotifyOnWorkflow: false,
	}); err != nil {
		t.Fatalf("SaveNotificationSettings (disabled): %v", err)
	}

	if err := notifier.Notify(ctx, AlertEvent{Kind: "approval.requested", Title: "Need approval"}); err != nil {
		t.Fatalf("Notify approval disabled: %v", err)
	}
	if err := notifier.Notify(ctx, AlertEvent{Kind: "workflow.failed", Title: "Workflow failed"}); err != nil {
		t.Fatalf("Notify workflow disabled: %v", err)
	}
	if len(webhookEvents) != 0 || len(telegramBodies) != 0 {
		t.Fatalf("expected 0 notifications when toggles disabled, got webhook=%d tg=%d", len(webhookEvents), len(telegramBodies))
	}

	// Enable NotifyOnApproval and NotifyOnWorkflow.
	if err := SaveNotificationSettings(ctx, st, kr, NotificationSettings{
		TelegramBotToken: "tg-token-v64",
		TelegramChatID:   "777",
		WebhookURL:       webhookSrv.URL,
		NotifyOnApproval: true,
		NotifyOnWorkflow: true,
	}); err != nil {
		t.Fatalf("SaveNotificationSettings (enabled): %v", err)
	}

	if err := notifier.Notify(ctx, AlertEvent{
		Kind:      "approval.requested",
		Severity:  "warning",
		Title:     "Approval needed with Bearer super_secret_bearer_token",
		Summary:   "Command uses OPENAI_API_KEY=sk-proj-1234567890abcdef123456",
		NodeID:    "node-1",
		SessionID: "sess-123",
		LinkURL:   "https://fleet.example.com/sessions/sess-123",
	}); err != nil {
		t.Fatalf("Notify approval enabled: %v", err)
	}

	for _, kind := range []string{"workflow.succeeded", "workflow.failed", "workflow.cancelled", "workflow.terminal"} {
		if err := notifier.Notify(ctx, AlertEvent{
			Kind:    kind,
			Title:   "Workflow " + kind,
			JobID:   "job-999",
			LinkURL: "https://fleet.example.com/workflows/job-999",
		}); err != nil {
			t.Fatalf("Notify %s: %v", kind, err)
		}
	}

	if len(webhookEvents) != 5 || len(telegramBodies) != 5 {
		t.Fatalf("expected 5 notifications delivered, got webhook=%d tg=%d", len(webhookEvents), len(telegramBodies))
	}

	approvalText := telegramBodies[0]["text"]
	if strings.Contains(approvalText, "super_secret_bearer_token") || strings.Contains(approvalText, "sk-proj-1234567890abcdef123456") {
		t.Fatalf("secret leaked in formatted alert text: %s", approvalText)
	}
	if !strings.Contains(approvalText, "Session: sess-123") || !strings.Contains(approvalText, "Link: https://fleet.example.com/sessions/sess-123") {
		t.Fatalf("expected Session and Link in approval text: %s", approvalText)
	}

	wfText := telegramBodies[2]["text"]
	if !strings.Contains(wfText, "Job: job-999") || !strings.Contains(wfText, "Link: https://fleet.example.com/workflows/job-999") {
		t.Fatalf("expected Job and Link in workflow text: %s", wfText)
	}
}

func TestQuestionRequestedRoutesToNotifyOnApproval(t *testing.T) {
	if shouldDeliverEvent(NotificationSettings{NotifyOnApproval: false}, "question.requested") {
		t.Fatal("expected question.requested suppressed when NotifyOnApproval=false")
	}
	if !shouldDeliverEvent(NotificationSettings{NotifyOnApproval: true}, "question.requested") {
		t.Fatal("expected question.requested delivered when NotifyOnApproval=true")
	}
}
