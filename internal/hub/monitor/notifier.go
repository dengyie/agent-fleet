package monitor

import (
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	// SettingsKeyNotifications is the store settings key for encrypted alert notification settings.
	SettingsKeyNotifications = "monitor.notifications"

	defaultTelegramBaseURL = "https://api.telegram.org"
)

// NotificationSettings configures outbound incident, node-offline, approval, and workflow alert channels.
type NotificationSettings struct {
	TelegramBotToken    string `json:"telegram_bot_token"`
	TelegramChatID      string `json:"telegram_chat_id"`
	WebhookURL          string `json:"webhook_url"`
	NotifyOnIncident    bool   `json:"notify_on_incident"`
	NotifyOnResolve     bool   `json:"notify_on_resolve"`
	NotifyOnNodeOffline bool   `json:"notify_on_node_offline"`
	NotifyOnApproval    bool   `json:"notify_on_approval"`
	NotifyOnWorkflow    bool   `json:"notify_on_workflow"`
}

// AlertEvent describes a monitoring or lifecycle event dispatched by Notifier.
type AlertEvent struct {
	Kind       string    `json:"kind"` // "incident.opened", "incident.resolved", "node.offline", "approval.requested", "workflow.*", "test"
	Severity   string    `json:"severity,omitempty"`
	Title      string    `json:"title"`
	Summary    string    `json:"summary,omitempty"`
	ServiceID  string    `json:"service_id,omitempty"`
	NodeID     string    `json:"node_id,omitempty"`
	IncidentID string    `json:"incident_id,omitempty"`
	SessionID  string    `json:"session_id,omitempty"`
	JobID      string    `json:"job_id,omitempty"`
	LinkURL    string    `json:"link_url,omitempty"`
	Status     string    `json:"status,omitempty"`
	OccurredAt time.Time `json:"occurred_at"`
}

// NotifierConfig configures a Notifier instance.
type NotifierConfig struct {
	Store           *store.Store
	KeyRing         *hubcrypto.KeyRing
	HTTPClient      *http.Client
	TelegramBaseURL string
	AllowPrivate    bool
}

// Notifier sends encrypted-config-backed Telegram and Webhook alerts.
type Notifier struct {
	mu              sync.RWMutex
	store           *store.Store
	keyRing         *hubcrypto.KeyRing
	httpClient      *http.Client
	telegramBaseURL string
	allowPrivate    bool
}

// AllowPrivate reports whether this Notifier permits private/loopback webhook destinations.
func (n *Notifier) AllowPrivate() bool {
	if n == nil {
		return false
	}
	n.mu.RLock()
	defer n.mu.RUnlock()
	return n.allowPrivate
}

// SetAllowPrivateForTest toggles private/loopback delivery in tests in a race-safe way.
func (n *Notifier) SetAllowPrivateForTest(allow bool) {
	if n == nil {
		return
	}
	n.mu.Lock()
	n.allowPrivate = allow
	n.httpClient = SafeHTTPClient(defaultProbeTimeout, allow)
	n.mu.Unlock()
}

func (n *Notifier) httpClientSnapshot() *http.Client {
	n.mu.RLock()
	defer n.mu.RUnlock()
	return n.httpClient
}

// NewNotifier constructs a Notifier with SSRF-hardened HTTP delivery by default.
func NewNotifier(cfg NotifierConfig) *Notifier {
	baseURL := strings.TrimRight(strings.TrimSpace(cfg.TelegramBaseURL), "/")
	if baseURL == "" {
		baseURL = defaultTelegramBaseURL
	}
	client := cfg.HTTPClient
	if client == nil {
		client = SafeHTTPClient(defaultProbeTimeout, cfg.AllowPrivate)
	}
	return &Notifier{
		store:           cfg.Store,
		keyRing:         cfg.KeyRing,
		httpClient:      client,
		telegramBaseURL: baseURL,
		allowPrivate:    cfg.AllowPrivate,
	}
}

type encryptedSettingEnvelope struct {
	Version    int    `json:"v"`
	Ciphertext string `json:"ciphertext"`
}

// SaveNotificationSettings encrypts and persists NotificationSettings under "monitor.notifications".
func SaveNotificationSettings(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing, cfg NotificationSettings) error {
	cfg.TelegramBotToken = strings.TrimSpace(cfg.TelegramBotToken)
	cfg.TelegramChatID = strings.TrimSpace(cfg.TelegramChatID)
	cfg.WebhookURL = strings.TrimSpace(cfg.WebhookURL)
	return saveEncryptedSetting(ctx, st, keyRing, SettingsKeyNotifications, cfg)
}

// LoadNotificationSettings loads and decrypts NotificationSettings from the settings store.
func LoadNotificationSettings(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing) (NotificationSettings, error) {
	var cfg NotificationSettings
	_, err := loadEncryptedSetting(ctx, st, keyRing, SettingsKeyNotifications, &cfg)
	if err != nil {
		return NotificationSettings{}, err
	}
	return cfg, nil
}

// MaskedNotificationSettings returns a copy of cfg with sensitive credentials masked.
func MaskedNotificationSettings(cfg NotificationSettings) NotificationSettings {
	cfg.TelegramBotToken = maskSecret(cfg.TelegramBotToken)
	cfg.WebhookURL = maskSecret(cfg.WebhookURL)
	return cfg
}

// Notify dispatches event to enabled notification channels when matching event toggles are active.
func (n *Notifier) Notify(ctx context.Context, event AlertEvent) error {
	if n == nil || n.store == nil {
		return nil
	}
	cfg, err := LoadNotificationSettings(ctx, n.store, n.keyRing)
	if err != nil {
		return fmt.Errorf("load notification settings: %w", err)
	}
	if !shouldDeliverEvent(cfg, event.Kind) {
		return nil
	}
	return n.sendAlert(ctx, cfg, event)
}

// TestNotification verifies configured notification channels by delivering a test event.
func (n *Notifier) TestNotification(ctx context.Context) error {
	if n == nil || n.store == nil {
		return errors.New("notifier store must not be nil")
	}
	cfg, err := LoadNotificationSettings(ctx, n.store, n.keyRing)
	if err != nil {
		return fmt.Errorf("load notification settings: %w", err)
	}
	hasTelegram := cfg.TelegramBotToken != "" && cfg.TelegramChatID != ""
	hasWebhook := cfg.WebhookURL != ""
	if !hasTelegram && !hasWebhook {
		return errors.New("no notification channels configured")
	}

	ev := AlertEvent{
		Kind:       "test",
		Severity:   "info",
		Title:      "AgentFleet test notification",
		Summary:    "Verification alert from AgentFleet monitoring.",
		Status:     "ok",
		OccurredAt: time.Now().UTC(),
	}
	return n.sendAlert(ctx, cfg, ev)
}

func (n *Notifier) sendAlert(ctx context.Context, cfg NotificationSettings, event AlertEvent) error {
	if event.OccurredAt.IsZero() {
		event.OccurredAt = time.Now().UTC()
	}

	var errs []error
	if cfg.TelegramBotToken != "" && cfg.TelegramChatID != "" {
		if err := n.sendTelegram(ctx, cfg.TelegramBotToken, cfg.TelegramChatID, event); err != nil {
			errs = append(errs, fmt.Errorf("telegram: %w", err))
		}
	}
	if cfg.WebhookURL != "" {
		if err := n.sendWebhook(ctx, cfg.WebhookURL, event); err != nil {
			errs = append(errs, fmt.Errorf("webhook: %w", err))
		}
	}
	return errors.Join(errs...)
}

func (n *Notifier) sendTelegram(ctx context.Context, token, chatID string, event AlertEvent) error {
	endpoint := fmt.Sprintf("%s/bot%s/sendMessage", n.telegramBaseURL, url.PathEscape(token))
	if _, err := ValidateProbeURL(endpoint, n.AllowPrivate()); err != nil {
		return err
	}

	payload := struct {
		ChatID string `json:"chat_id"`
		Text   string `json:"text"`
	}{
		ChatID: chatID,
		Text:   formatAlertText(event),
	}
	return n.postJSON(ctx, endpoint, payload)
}

func (n *Notifier) sendWebhook(ctx context.Context, webhookURL string, event AlertEvent) error {
	if _, err := ValidateProbeURL(webhookURL, n.AllowPrivate()); err != nil {
		return err
	}
	return n.postJSON(ctx, webhookURL, event)
}

func (n *Notifier) postJSON(ctx context.Context, targetURL string, payload any) error {
	body, err := json.Marshal(payload)
	if err != nil {
		return fmt.Errorf("marshal payload: %w", err)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodPost, targetURL, bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("build request: %w", err)
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("User-Agent", "AgentFleet-Monitor/1.0")

	resp, err := n.httpClientSnapshot().Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, io.LimitReader(resp.Body, 4096))

	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("unexpected status code %d", resp.StatusCode)
	}
	return nil
}

func shouldDeliverEvent(cfg NotificationSettings, kind string) bool {
	switch kind {
	case "incident.opened", "incident":
		return cfg.NotifyOnIncident
	case "incident.resolved", "resolve", "resolved":
		return cfg.NotifyOnResolve
	case "node.offline":
		return cfg.NotifyOnNodeOffline
	case "approval.requested", "question.requested":
		return cfg.NotifyOnApproval
	case "workflow.succeeded", "workflow.failed", "workflow.cancelled", "workflow.terminal":
		return cfg.NotifyOnWorkflow
	case "test":
		return true
	default:
		return cfg.NotifyOnIncident
	}
}

func formatAlertText(ev AlertEvent) string {
	var b strings.Builder
	if ev.Severity != "" {
		b.WriteString("[")
		b.WriteString(strings.ToUpper(protocol.RedactText(ev.Severity)))
		b.WriteString("] ")
	}
	b.WriteString(protocol.RedactText(ev.Title))
	if ev.Summary != "" {
		b.WriteString("\n")
		b.WriteString(protocol.RedactText(ev.Summary))
	}
	if ev.NodeID != "" {
		b.WriteString("\nNode: ")
		b.WriteString(protocol.RedactText(ev.NodeID))
	}
	if ev.ServiceID != "" {
		b.WriteString("\nService: ")
		b.WriteString(protocol.RedactText(ev.ServiceID))
	}
	if ev.SessionID != "" {
		b.WriteString("\nSession: ")
		b.WriteString(protocol.RedactText(ev.SessionID))
	}
	if ev.JobID != "" {
		b.WriteString("\nJob: ")
		b.WriteString(protocol.RedactText(ev.JobID))
	}
	if ev.LinkURL != "" {
		b.WriteString("\nLink: ")
		b.WriteString(protocol.RedactText(ev.LinkURL))
	}
	return b.String()
}

func saveEncryptedSetting(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing, key string, val any) error {
	if st == nil {
		return errors.New("store must not be nil")
	}
	if keyRing == nil {
		return errors.New("keyRing must not be nil")
	}
	plaintext, err := json.Marshal(val)
	if err != nil {
		return fmt.Errorf("marshal %s: %w", key, err)
	}
	ciphertext, err := keyRing.Encrypt(plaintext, key)
	if err != nil {
		return fmt.Errorf("encrypt %s: %w", key, err)
	}
	envBytes, err := json.Marshal(encryptedSettingEnvelope{
		Version:    1,
		Ciphertext: base64.StdEncoding.EncodeToString(ciphertext),
	})
	if err != nil {
		return fmt.Errorf("marshal encrypted %s envelope: %w", key, err)
	}
	return st.SetSetting(ctx, key, envBytes, true)
}

func loadEncryptedSetting(ctx context.Context, st *store.Store, keyRing *hubcrypto.KeyRing, key string, out any) (bool, error) {
	if st == nil {
		return false, errors.New("store must not be nil")
	}
	rec, err := st.GetSetting(ctx, key)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return false, nil
		}
		return false, err
	}

	var rawJSON []byte
	if rec.Encrypted {
		if keyRing == nil {
			return false, fmt.Errorf("keyRing must not be nil to decrypt %s", key)
		}
		var env encryptedSettingEnvelope
		if err := json.Unmarshal(rec.ValueJSON, &env); err != nil {
			return false, fmt.Errorf("unmarshal encrypted %s envelope: %w", key, err)
		}
		ciphertext, err := base64.StdEncoding.DecodeString(env.Ciphertext)
		if err != nil {
			return false, fmt.Errorf("decode encrypted %s base64: %w", key, err)
		}
		rawJSON, err = keyRing.Decrypt(ciphertext, key)
		if err != nil {
			return false, fmt.Errorf("decrypt %s: %w", key, err)
		}
	} else {
		rawJSON = rec.ValueJSON
	}

	if len(bytes.TrimSpace(rawJSON)) == 0 || string(bytes.TrimSpace(rawJSON)) == "{}" {
		return true, nil
	}
	if err := json.Unmarshal(rawJSON, out); err != nil {
		return false, fmt.Errorf("unmarshal %s: %w", key, err)
	}
	return true, nil
}

func maskSecret(secret string) string {
	if secret == "" {
		return ""
	}
	if len(secret) <= 4 {
		return "***"
	}
	return "***" + secret[len(secret)-4:]
}
