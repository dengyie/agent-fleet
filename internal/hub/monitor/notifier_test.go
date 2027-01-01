package monitor

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
)

func TestNotificationSettingsRoundTripAndMasking(t *testing.T) {
	st, kr, _ := openMonitorTestDeps(t)
	ctx := context.Background()

	botToken := "123456" + ":ABC-DEF" + "ghijkl" + "mnop-9876"
	webhookURL := "https://hooks.example.test/" + "services/" + "T000/" + "B000/" + "secret1234"

	want := NotificationSettings{
		TelegramBotToken:    "  " + botToken + "  ",
		TelegramChatID:      " -10012345 ",
		WebhookURL:          " " + webhookURL + " ",
		NotifyOnIncident:    true,
		NotifyOnResolve:     false,
		NotifyOnNodeOffline: true,
		NotifyOnApproval:    true,
		NotifyOnWorkflow:    false,
	}
	if err := SaveNotificationSettings(ctx, st, kr, want); err != nil {
		t.Fatalf("SaveNotificationSettings: %v", err)
	}

	got, err := LoadNotificationSettings(ctx, st, kr)
	if err != nil {
		t.Fatalf("LoadNotificationSettings: %v", err)
	}
	if got.TelegramBotToken != botToken || got.TelegramChatID != "-10012345" || got.WebhookURL != webhookURL {
		t.Fatalf("unexpected decrypted settings: %+v", got)
	}
	if !got.NotifyOnIncident || got.NotifyOnResolve || !got.NotifyOnNodeOffline || !got.NotifyOnApproval || got.NotifyOnWorkflow {
		t.Fatalf("unexpected notification flags: %+v", got)
	}

	masked := MaskedNotificationSettings(got)
	if strings.Contains(masked.TelegramBotToken, botToken) || masked.TelegramBotToken != "***9876" {
		t.Fatalf("unexpected masked bot token: %q", masked.TelegramBotToken)
	}
	if strings.Contains(masked.WebhookURL, webhookURL) || masked.WebhookURL != "***1234" {
		t.Fatalf("unexpected masked webhook URL: %q", masked.WebhookURL)
	}

	emptyMasked := MaskedNotificationSettings(NotificationSettings{NotifyOnIncident: true})
	if emptyMasked.TelegramBotToken != "" || emptyMasked.WebhookURL != "" || !emptyMasked.NotifyOnIncident {
		t.Fatalf("unexpected empty masked settings: %+v", emptyMasked)
	}
}

func TestNotifierRoutingAndSSRFGuard(t *testing.T) {
	st, kr, _ := openMonitorTestDeps(t)
	ctx := context.Background()

	var mu sync.Mutex
	var webhookKinds []string
	var tgMessages []string

	webhookSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var ev AlertEvent
		if err := json.NewDecoder(r.Body).Decode(&ev); err == nil {
			mu.Lock()
			webhookKinds = append(webhookKinds, ev.Kind)
			mu.Unlock()
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer webhookSrv.Close()

	tgSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		var payload struct {
			ChatID string `json:"chat_id"`
			Text   string `json:"text"`
		}
		if err := json.NewDecoder(r.Body).Decode(&payload); err == nil {
			mu.Lock()
			tgMessages = append(tgMessages, payload.Text)
			mu.Unlock()
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer tgSrv.Close()

	botToken := "999999" + ":SYNTH" + "-BOT-TOKEN"
	if err := SaveNotificationSettings(ctx, st, kr, NotificationSettings{
		TelegramBotToken:    botToken,
		TelegramChatID:      "42",
		WebhookURL:          webhookSrv.URL,
		NotifyOnIncident:    true,
		NotifyOnResolve:     false,
		NotifyOnNodeOffline: true,
		NotifyOnApproval:    true,
		NotifyOnWorkflow:    false,
	}); err != nil {
		t.Fatalf("SaveNotificationSettings: %v", err)
	}

	// Default AllowPrivate=false must block loopback webhook/Telegram SSRF.
	strictNotifier := NewNotifier(NotifierConfig{
		Store:           st,
		KeyRing:         kr,
		TelegramBaseURL: tgSrv.URL,
		AllowPrivate:    false,
	})
	if err := strictNotifier.Notify(ctx, AlertEvent{Kind: "incident.opened", Title: "Should block"}); err == nil {
		t.Fatal("expected SSRF error when AllowPrivate=false hits loopback server")
	}
	mu.Lock()
	if len(webhookKinds) != 0 || len(tgMessages) != 0 {
		t.Fatalf("expected zero deliveries under SSRF guard, got wh=%v tg=%v", webhookKinds, tgMessages)
	}
	mu.Unlock()

	// AllowPrivate=true delivers only events whose toggle is enabled.
	allowNotifier := NewNotifier(NotifierConfig{
		Store:           st,
		KeyRing:         kr,
		TelegramBaseURL: tgSrv.URL,
		AllowPrivate:    true,
	})
	events := []AlertEvent{
		{Kind: "incident.opened", Severity: "high", Title: "API Down"},
		{Kind: "incident.resolved", Severity: "info", Title: "API Recovered"},
		{Kind: "node.offline", Severity: "high", Title: "Node Lost"},
		{Kind: "approval.requested", Severity: "warn", Title: "Approve shell"},
		{Kind: "workflow.failed", Severity: "high", Title: "DAG failed"},
	}
	for _, ev := range events {
		if err := allowNotifier.Notify(ctx, ev); err != nil {
			t.Fatalf("Notify(%s): %v", ev.Kind, err)
		}
	}

	mu.Lock()
	defer mu.Unlock()
	if strings.Join(webhookKinds, ",") != "incident.opened,node.offline,approval.requested" {
		t.Fatalf("unexpected delivered webhook kinds: %v", webhookKinds)
	}
	if len(tgMessages) != 3 {
		t.Fatalf("expected 3 telegram messages, got %d: %v", len(tgMessages), tgMessages)
	}
}
