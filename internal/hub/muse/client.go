package muse

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/coder/websocket"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	// DefaultBaseURL is the fixed Muse web origin used for session and hatch token authentication.
	DefaultBaseURL = "https://muse.ai"
	// DefaultGatewayURL is the fixed Muse Noise XX WebSocket gateway endpoint.
	DefaultGatewayURL = "wss://hatch.metaaivm.com/v1/noise"

	credentialsAAD       = "muse_account_credentials_v1"
	defaultHTTPTimeout   = 20 * time.Second
	credentialTTL        = 240 * time.Second
	maxAuthResponseBytes = 1 << 20 // 1 MiB
	maxMessageTextLen    = 30000
	maxIdempotencyCache  = 4096
)

var (
	// ErrAccountDisabled indicates the Muse account is disabled or paused for operations.
	ErrAccountDisabled = errors.New("muse account is disabled")
	// ErrInvalidConfig indicates invalid account configuration or base URL.
	ErrInvalidConfig = errors.New("invalid muse account config")
	// ErrInvalidCookie indicates malformed, expired, or header-unsafe cookie material.
	ErrInvalidCookie = errors.New("invalid muse cookie")
	// ErrInvalidInput indicates invalid session, approval, or message arguments.
	ErrInvalidInput = errors.New("invalid muse input")
	// ErrResponseTooLarge indicates an upstream response or screenshot exceeded the 8 MiB bound.
	ErrResponseTooLarge = errors.New("muse response exceeds 8 MiB limit")
	// ErrIdempotencyConflict indicates a clientToken was reused with different parameters.
	ErrIdempotencyConflict = errors.New("idempotency token reused with different parameters")

	identifierRe = regexp.MustCompile(`^[A-Za-z0-9_.:-]{1,180}$`)
	vmIDRe       = regexp.MustCompile(`^[A-Za-z0-9._-]{1,255}$`)
	cookieNameRe = regexp.MustCompile(`^[A-Za-z0-9_!#$%&*+.^` + "`" + `|~-]{1,128}$`)
)

// MuseError represents a bounded domain/upstream error returned by Muse operations.
type MuseError struct {
	Code   string
	Detail string
	Status int
}

func (e *MuseError) Error() string {
	if e == nil {
		return ""
	}
	if e.Detail != "" {
		return fmt.Sprintf("%s: %s", e.Code, e.Detail)
	}
	return e.Code
}

// AccountConfig defines per-account behavioral and endpoint configuration stored in muse_accounts.config_json.
type AccountConfig struct {
	AutoApprove bool   `json:"auto_approve"`
	BaseURL     string `json:"base_url,omitempty"`
}

// AccountDTO is the public account representation returned to callers; it never contains decrypted cookies.
type AccountDTO struct {
	ID          string    `json:"id"`
	Name        string    `json:"name"`
	Provider    string    `json:"provider"`
	Status      string    `json:"status"`
	AutoApprove bool      `json:"auto_approve"`
	BaseURL     string    `json:"base_url"`
	UpdatedAt   time.Time `json:"updated_at"`
}

// MuseSideChat represents a peer sidechat attached to a Muse session.
type MuseSideChat struct {
	SessionID     string `json:"session_id"`
	Title         string `json:"title,omitempty"`
	ActivityState string `json:"activity_state,omitempty"`
	ActivityAt    string `json:"activity_at,omitempty"`
	PeerID        string `json:"peer_id,omitempty"`
}

// MuseBrowserInfo describes cloud browser activity reported on a Muse session.
type MuseBrowserInfo struct {
	Active        bool   `json:"active"`
	Status        string `json:"status,omitempty"`
	DisplayStatus string `json:"display_status,omitempty"`
	URL           string `json:"url,omitempty"`
	Title         string `json:"title,omitempty"`
	ScreenshotURL string `json:"screenshot_url,omitempty"`
}

// MuseSession is a normalized Muse conversation/workspace session.
type MuseSession struct {
	SessionID     string           `json:"session_id"`
	Title         string           `json:"title"`
	ActivityState string           `json:"activity_state"`
	ActivityAt    string           `json:"activity_at,omitempty"`
	UpdatedAt     string           `json:"updated_at,omitempty"`
	SideChats     []MuseSideChat   `json:"side_chats,omitempty"`
	Browser       *MuseBrowserInfo `json:"browser,omitempty"`
}

// MuseApproval represents a pending or resolved tool/permission approval request in Muse.
type MuseApproval struct {
	ApprovalID      string `json:"approval_id"`
	SessionID       string `json:"session_id,omitempty"`
	MessageRevision int64  `json:"message_revision"`
	Status          string `json:"status"`
	ToolName        string `json:"tool_name,omitempty"`
	Title           string `json:"title,omitempty"`
	Description     string `json:"description,omitempty"`
}

// MuseHistoryMessage represents a normalized message entry from a Muse session transcript.
type MuseHistoryMessage struct {
	Seq       int64            `json:"seq"`
	Role      string           `json:"role"`
	Text      string           `json:"text"`
	Status    string           `json:"status,omitempty"`
	Timestamp string           `json:"timestamp,omitempty"`
	Cards     []map[string]any `json:"cards,omitempty"`
}

// MuseHistoryPage holds a paginated slice of Muse session history messages.
type MuseHistoryPage struct {
	Messages  []MuseHistoryMessage `json:"messages"`
	HasMore   bool                 `json:"has_more"`
	BeforeSeq int64                `json:"before_seq,omitempty"`
}

// Cookie represents a normalized HTTP cookie entry for Muse authentication.
type Cookie struct {
	Name    string  `json:"name"`
	Value   string  `json:"value"`
	Domain  string  `json:"domain"`
	Expires float64 `json:"expires"`
}

type storedCredentials struct {
	Cookie string `json:"cookie"`
}

type cachedCredentials struct {
	vmID        string
	token       string
	notaryToken string
	expiresAt   time.Time
}

type idempotencyEntry struct {
	sessionID string
	textHash  string
	result    map[string]any
}

// RequestOptions controls low-level Muse gateway / HTTP transport dispatch.
type RequestOptions struct {
	Service          uint64
	Subscription     bool
	MaxResponseBytes int
}

// Client executes authenticated Muse operations for a single account.
type Client struct {
	baseURL      string
	isCustomBase bool
	cookieHeader string
	httpClient   *http.Client

	mu         sync.Mutex
	creds      *cachedCredentials
	directHTTP bool
}

// Service manages Muse accounts, encrypted credentials, native Noise/REST operations, and auto-approval.
type Service struct {
	store        *store.Store
	kr           *hubcrypto.KeyRing
	broker       *realtime.Broker
	allowPrivate bool

	clientsMu sync.Mutex
	clients   map[string]*cachedAccountClient

	revMu             sync.Mutex
	approvalRevisions map[string]int64
	approvalRevOrder  []string

	msgMu     sync.Mutex
	msgTokens map[string]idempotencyEntry
	msgInFly  map[string]*inFlightEntry
}

type inFlightEntry struct {
	mu   sync.Mutex
	refs int
}

type cachedAccountClient struct {
	updatedAt time.Time
	configRaw string
	client    *Client
}

// NewService constructs a Muse Service backed by SQLite store, AEAD keyring, and SSE broker.
func NewService(st *store.Store, kr *hubcrypto.KeyRing, broker *realtime.Broker) *Service {
	return &Service{
		store:             st,
		kr:                kr,
		broker:            broker,
		clients:           make(map[string]*cachedAccountClient),
		approvalRevisions: make(map[string]int64),
		msgTokens:         make(map[string]idempotencyEntry),
		msgInFly:          make(map[string]*inFlightEntry),
	}
}

// SetAllowPrivateForTest toggles private/loopback BaseURL validation for unit tests using httptest servers.
func (s *Service) SetAllowPrivateForTest(allow bool) {
	if s == nil {
		return
	}
	s.clientsMu.Lock()
	s.allowPrivate = allow
	clear(s.clients)
	s.clientsMu.Unlock()
}

func validateBaseURL(raw string, allowPrivate bool) (string, bool, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return DefaultBaseURL, false, nil
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return "", false, fmt.Errorf("%w: %v", ErrInvalidConfig, err)
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "https" && scheme != "http" {
		return "", false, fmt.Errorf("%w: unsupported scheme %q", ErrInvalidConfig, u.Scheme)
	}
	if u.Host == "" || u.Hostname() == "" || u.User != nil {
		return "", false, fmt.Errorf("%w: invalid host or embedded credentials", ErrInvalidConfig)
	}
	host := strings.ToLower(u.Hostname())
	if host == "muse.ai" {
		if scheme != "https" {
			return "", false, fmt.Errorf("%w: muse.ai requires https", ErrInvalidConfig)
		}
		return DefaultBaseURL, false, nil
	}
	if isBlockedMetadataHost(host) {
		return "", false, fmt.Errorf("%w: %w: blocked metadata host %q", ErrInvalidConfig, monitor.ErrSSRFBlocked, host)
	}
	if _, err := monitor.ValidateProbeURL(trimmed, allowPrivate); err != nil {
		return "", false, fmt.Errorf("%w: %w", ErrInvalidConfig, err)
	}
	u.Scheme = scheme
	u.Path = strings.TrimRight(u.Path, "/")
	u.RawQuery = ""
	u.Fragment = ""
	return strings.TrimRight(u.String(), "/"), true, nil
}

func isBlockedMetadataHost(host string) bool {
	if host == "metadata.google.internal" || host == "metadata" {
		return true
	}
	ip := net.ParseIP(host)
	if ip == nil {
		return false
	}
	return ip.IsLinkLocalUnicast() || ip.IsLinkLocalMulticast() || ip.IsUnspecified()
}

func validateEndpointURL(raw string, baseURL string, isCustomBase bool) (*url.URL, error) {
	if len(raw) > 2048 {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid endpoint length", Status: 502}
	}
	u, err := url.Parse(raw)
	if err != nil || u.Hostname() == "" || u.User != nil {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid endpoint URL", Status: 502}
	}
	scheme := strings.ToLower(u.Scheme)
	host := strings.ToLower(u.Hostname())
	if isBlockedMetadataHost(host) {
		return nil, &MuseError{Code: "muse_protocol", Detail: "blocked endpoint host", Status: 502}
	}
	if !isCustomBase {
		if scheme != "wss" || !strings.HasSuffix(host, ".metaaivm.com") {
			return nil, &MuseError{Code: "muse_protocol", Detail: "untrusted muse vm endpoint", Status: 502}
		}
		return u, nil
	}
	baseParsed, _ := url.Parse(baseURL)
	baseHost := ""
	if baseParsed != nil {
		baseHost = strings.ToLower(baseParsed.Hostname())
	}
	if (scheme != "wss" && scheme != "ws") || (host != baseHost && !strings.HasSuffix(host, ".metaaivm.com")) {
		return nil, &MuseError{Code: "muse_protocol", Detail: "endpoint host mismatch", Status: 502}
	}
	return u, nil
}

// NormalizeLogin validates and normalizes Muse login material (JSON cookie array, {"cookies":...},
// or Cookie header string) matching client.py's header-safety and domain-scoping rules.
func NormalizeLogin(raw string) ([]Cookie, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" || containsControlChars(trimmed) {
		return nil, fmt.Errorf("%w: empty or unsafe cookie material", ErrInvalidCookie)
	}

	type rawCookieItem struct {
		Name           any `json:"name"`
		Value          any `json:"value"`
		Domain         any `json:"domain"`
		Expires        any `json:"expires"`
		ExpirationDate any `json:"expirationDate"`
	}

	var items []rawCookieItem
	if strings.HasPrefix(trimmed, "[") || strings.HasPrefix(trimmed, "{") {
		if strings.HasPrefix(trimmed, "{") {
			var wrapper struct {
				Cookies json.RawMessage `json:"cookies"`
			}
			if err := json.Unmarshal([]byte(trimmed), &wrapper); err != nil || len(wrapper.Cookies) == 0 {
				return nil, fmt.Errorf("%w: expected cookies array", ErrInvalidCookie)
			}
			if err := json.Unmarshal(wrapper.Cookies, &items); err != nil {
				return nil, fmt.Errorf("%w: invalid cookies array", ErrInvalidCookie)
			}
		} else {
			if err := json.Unmarshal([]byte(trimmed), &items); err != nil {
				return nil, fmt.Errorf("%w: invalid cookie json", ErrInvalidCookie)
			}
		}
	} else {
		for _, part := range strings.Split(trimmed, ";") {
			part = strings.TrimSpace(part)
			if !strings.Contains(part, "=") {
				continue
			}
			kv := strings.SplitN(part, "=", 2)
			items = append(items, rawCookieItem{
				Name:   strings.TrimSpace(kv[0]),
				Value:  strings.TrimSpace(kv[1]),
				Domain: "muse.ai",
			})
		}
	}

	if len(items) == 0 || len(items) > 200 {
		return nil, fmt.Errorf("%w: invalid cookie count", ErrInvalidCookie)
	}

	nowSec := float64(time.Now().Unix())
	dedup := make(map[string]Cookie)
	order := make([]string, 0, len(items))
	for _, item := range items {
		domain, _ := item.Domain.(string)
		if strings.TrimPrefix(strings.ToLower(domain), ".") != "muse.ai" {
			continue
		}
		name, okName := item.Name.(string)
		secret, okSecret := item.Value.(string)
		if !okName || !cookieNameRe.MatchString(name) {
			return nil, fmt.Errorf("%w: invalid cookie name", ErrInvalidCookie)
		}
		if !okSecret || !isValidCookieValue(secret) {
			return nil, fmt.Errorf("%w: invalid cookie value", ErrInvalidCookie)
		}
		expires := -1.0
		expVal := item.Expires
		if expVal == nil {
			expVal = item.ExpirationDate
		}
		if expVal != nil {
			num, ok := expVal.(float64)
			if !ok {
				return nil, fmt.Errorf("%w: invalid cookie expiration", ErrInvalidCookie)
			}
			expires = num
		}
		if expires > 0 && expires <= nowSec {
			continue
		}
		if _, exists := dedup[name]; !exists {
			order = append(order, name)
		}
		dedup[name] = Cookie{
			Name:    name,
			Value:   secret,
			Domain:  "muse.ai",
			Expires: expires,
		}
	}

	if sess, ok := dedup["hatch_sess"]; !ok || sess.Value == "" {
		return nil, fmt.Errorf("%w: missing hatch_sess cookie", ErrInvalidCookie)
	}
	out := make([]Cookie, 0, len(order))
	for _, name := range order {
		out = append(out, dedup[name])
	}
	return out, nil
}

func normalizeAccountCookie(raw string) (string, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" || containsControlChars(trimmed) {
		return "", fmt.Errorf("%w: cookie must not be empty or contain control characters", ErrInvalidCookie)
	}
	if strings.HasPrefix(trimmed, "[") || strings.HasPrefix(trimmed, "{") {
		cookies, err := NormalizeLogin(trimmed)
		if err != nil {
			return "", err
		}
		return formatCookieHeader(cookies), nil
	}
	if strings.Contains(trimmed, "=") {
		parts := strings.Split(trimmed, ";")
		if len(parts) > 200 {
			return "", fmt.Errorf("%w: too many cookie pairs", ErrInvalidCookie)
		}
		cookies := make([]Cookie, 0, len(parts))
		for _, part := range parts {
			part = strings.TrimSpace(part)
			if part == "" {
				continue
			}
			kv := strings.SplitN(part, "=", 2)
			if len(kv) != 2 {
				return "", fmt.Errorf("%w: malformed cookie pair", ErrInvalidCookie)
			}
			name := strings.TrimSpace(kv[0])
			val := strings.TrimSpace(kv[1])
			if !cookieNameRe.MatchString(name) || !isValidCookieValue(val) || val == "" {
				return "", fmt.Errorf("%w: invalid cookie name or value", ErrInvalidCookie)
			}
			cookies = append(cookies, Cookie{Name: name, Value: val, Domain: "muse.ai", Expires: -1})
		}
		if len(cookies) == 0 {
			return "", fmt.Errorf("%w: no valid cookies found", ErrInvalidCookie)
		}
		return formatCookieHeader(cookies), nil
	}
	if !isValidCookieValue(trimmed) {
		return "", fmt.Errorf("%w: invalid cookie characters", ErrInvalidCookie)
	}
	return "hatch_sess=" + trimmed, nil
}

func formatCookieHeader(cookies []Cookie) string {
	parts := make([]string, 0, len(cookies))
	for _, c := range cookies {
		parts = append(parts, c.Name+"="+c.Value)
	}
	return strings.Join(parts, "; ")
}

func containsControlChars(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] == '\r' || s[i] == '\n' || s[i] == 0 {
			return true
		}
	}
	return false
}

func isValidCookieValue(s string) bool {
	if len(s) > 16384 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if c < 33 || c > 126 || c == ';' {
			return false
		}
	}
	return true
}

// NewClient constructs a per-account Muse Client using the supplied cookie header and AccountConfig.
func NewClient(rawCookie string, cfg AccountConfig) (*Client, error) {
	return newClient(rawCookie, cfg, false)
}

func newClient(rawCookie string, cfg AccountConfig, allowPrivate bool) (*Client, error) {
	cookieHeader, err := normalizeAccountCookie(rawCookie)
	if err != nil {
		return nil, err
	}
	baseURL, isCustom, err := validateBaseURL(cfg.BaseURL, allowPrivate)
	if err != nil {
		return nil, err
	}
	httpClient := monitor.SafeHTTPClient(defaultHTTPTimeout, allowPrivate)
	httpClient.CheckRedirect = func(_ *http.Request, _ []*http.Request) error {
		return http.ErrUseLastResponse
	}
	return &Client{
		baseURL:      baseURL,
		isCustomBase: isCustom,
		cookieHeader: cookieHeader,
		httpClient:   httpClient,
	}, nil
}

// AddOrUpdateAccount validates and encrypts the account cookie and persists the account in store.
func (s *Service) AddOrUpdateAccount(ctx context.Context, name, provider, rawCookie string, cfg AccountConfig) (AccountDTO, error) {
	if s == nil || s.store == nil || s.kr == nil {
		return AccountDTO{}, errors.New("muse service is not initialized")
	}
	name = strings.TrimSpace(name)
	if name == "" {
		return AccountDTO{}, fmt.Errorf("%w: account name is required", ErrInvalidInput)
	}
	provider = strings.TrimSpace(provider)
	if provider == "" {
		provider = "muse"
	}
	cookieHeader, err := normalizeAccountCookie(rawCookie)
	if err != nil {
		return AccountDTO{}, err
	}
	baseURL, _, err := validateBaseURL(cfg.BaseURL, s.allowPrivate)
	if err != nil {
		return AccountDTO{}, err
	}
	cfg.BaseURL = baseURL

	credPlain, err := json.Marshal(storedCredentials{Cookie: cookieHeader})
	if err != nil {
		return AccountDTO{}, fmt.Errorf("marshal credentials: %w", err)
	}
	credEnc, err := s.kr.Encrypt(credPlain, credentialsAAD)
	if err != nil {
		return AccountDTO{}, fmt.Errorf("encrypt credentials: %w", err)
	}
	cfgRaw, err := json.Marshal(cfg)
	if err != nil {
		return AccountDTO{}, fmt.Errorf("marshal account config: %w", err)
	}

	rec, err := s.store.UpsertMuseAccount(ctx, store.MuseAccountRecord{
		Name:           name,
		Provider:       provider,
		CredentialsEnc: credEnc,
		ConfigJSON:     cfgRaw,
		Status:         "active",
	})
	if err != nil {
		return AccountDTO{}, err
	}
	s.invalidateClient(rec.ID)

	dto := recordToDTO(rec)
	s.publishUpdated(dto.ID, "upsert", dto)
	return dto, nil
}

// ListAccounts returns all stored Muse accounts as sanitized AccountDTO values.
func (s *Service) ListAccounts(ctx context.Context) ([]AccountDTO, error) {
	if s == nil || s.store == nil {
		return nil, errors.New("muse service is not initialized")
	}
	recs, err := s.store.ListMuseAccounts(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]AccountDTO, 0, len(recs))
	for _, rec := range recs {
		out = append(out, recordToDTO(rec))
	}
	return out, nil
}

// UpdateAccountConfig updates an account's config_json and/or status while preserving existing BaseURL when empty.
func (s *Service) UpdateAccountConfig(ctx context.Context, id string, cfg AccountConfig, status string) error {
	if s == nil || s.store == nil {
		return errors.New("muse service is not initialized")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	existing, err := s.store.GetMuseAccount(ctx, id)
	if err != nil {
		return err
	}

	existingCfg := parseAccountConfig(existing.ConfigJSON)
	if strings.TrimSpace(cfg.BaseURL) == "" {
		cfg.BaseURL = existingCfg.BaseURL
	} else {
		validated, _, err := validateBaseURL(cfg.BaseURL, s.allowPrivate)
		if err != nil {
			return err
		}
		cfg.BaseURL = validated
	}

	cfgRaw, err := json.Marshal(cfg)
	if err != nil {
		return fmt.Errorf("marshal account config: %w", err)
	}
	if err := s.store.UpdateMuseAccountConfig(ctx, id, cfgRaw, strings.TrimSpace(status)); err != nil {
		return err
	}
	s.invalidateClient(id)
	s.publishUpdated(id, "config_updated", map[string]any{"id": id})
	return nil
}

// DeleteAccount removes a Muse account by ID and evicts its cached client.
func (s *Service) DeleteAccount(ctx context.Context, id string) error {
	if s == nil || s.store == nil {
		return errors.New("muse service is not initialized")
	}
	id = strings.TrimSpace(id)
	if id == "" {
		return fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	if err := s.store.DeleteMuseAccount(ctx, id); err != nil {
		return err
	}
	s.invalidateClient(id)
	s.publishUpdated(id, "deleted", map[string]any{"id": id})
	return nil
}

// ListSessions fetches and normalizes the active Muse sessions and peer sidechats for accountID.
func (s *Service) ListSessions(ctx context.Context, accountID string) ([]MuseSession, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}
	res, err := client.RequestJSON(ctx, http.MethodGet, "/api/session/list", map[string]any{
		"include_peer_sidechats": true,
	}, RequestOptions{MaxResponseBytes: 2 * 1024 * 1024})
	if err != nil {
		return nil, err
	}
	rawSessions, _ := res["sessions"].([]any)
	sessions := make([]MuseSession, 0, len(rawSessions))
	for _, item := range rawSessions {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		sessions = append(sessions, normalizeSession(m))
	}
	return sessions, nil
}

// GetSessionHistory fetches and normalizes paginated conversation history for sessionID.
func (s *Service) GetSessionHistory(ctx context.Context, accountID, sessionID string, beforeSeq int64, limit int) (MuseHistoryPage, error) {
	if !identifierRe.MatchString(sessionID) {
		return MuseHistoryPage{}, fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	if limit <= 0 {
		limit = 60
	} else if limit > 100 {
		limit = 100
	}

	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return MuseHistoryPage{}, err
	}

	params := map[string]any{
		"session_id":      sessionID,
		"limit":           limit,
		"transcript_mode": "messages",
	}
	if beforeSeq > 0 {
		params["before_seq"] = beforeSeq
	}

	res, err := client.RequestJSON(ctx, http.MethodGet, "/chat/history", params, RequestOptions{
		MaxResponseBytes: 512 * 1024,
	})
	if err != nil {
		return MuseHistoryPage{}, err
	}

	rawList, _ := res["chat_events"].([]any)
	if len(rawList) == 0 {
		if msgs, ok := res["messages"].([]any); ok {
			rawList = msgs
		} else if evs, ok := res["events"].([]any); ok {
			rawList = evs
		}
	}

	messages := make([]MuseHistoryMessage, 0, len(rawList))
	var minSeq int64
	for _, item := range rawList {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		msg := normalizeHistoryMessage(m)
		if msg.Seq > 0 && (minSeq == 0 || msg.Seq < minSeq) {
			minSeq = msg.Seq
		}
		messages = append(messages, msg)
	}

	hasMore := extractBool(res, "has_more", "has_more_before")
	nextBefore := extractInt64(res, "next_before_seq", "before_seq")
	if nextBefore <= 0 {
		nextBefore = minSeq
	}

	return MuseHistoryPage{
		Messages:  messages,
		HasMore:   hasMore,
		BeforeSeq: nextBefore,
	}, nil
}

// SendMessage dispatches a chat message to sessionID, deduplicating retries with the same clientToken.
func (s *Service) SendMessage(ctx context.Context, accountID, sessionID, text, clientToken string) (map[string]any, error) {
	if !identifierRe.MatchString(sessionID) {
		return nil, fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	if strings.TrimSpace(text) == "" || len(text) > maxMessageTextLen {
		return nil, fmt.Errorf("%w: message text must be between 1 and %d bytes", ErrInvalidInput, maxMessageTextLen)
	}

	tokenKey := ""
	textHash := hashString(text)
	if strings.TrimSpace(clientToken) != "" {
		clientToken = strings.TrimSpace(clientToken)
		tokenKey = accountID + "\x00" + clientToken
		if cached, hit, err := s.checkIdempotency(tokenKey, sessionID, textHash); err != nil {
			return nil, err
		} else if hit {
			return cached, nil
		}
		release := s.acquireInFlightLock(tokenKey)
		defer release()
		if cached, hit, err := s.checkIdempotency(tokenKey, sessionID, textHash); err != nil {
			return nil, err
		} else if hit {
			return cached, nil
		}
	}

	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}

	nodeID := uuid.NewSHA1(uuid.NameSpaceURL, []byte("agent-fleet:muse:"+accountID)).String()
	params := map[string]any{
		"message":      text,
		"session_id":   sessionID,
		"capabilities": []string{"chat_cancel", "delta_stream"},
		"node_id":      nodeID,
	}
	res, err := client.RequestJSON(ctx, http.MethodPost, "/chat/stream", params, RequestOptions{
		Subscription: true,
	})
	if err != nil {
		return nil, err
	}
	if res == nil {
		res = map[string]any{}
	}
	if tokenKey != "" {
		s.storeIdempotency(tokenKey, sessionID, textHash, res)
	}
	return cloneMap(res), nil
}

// StopSession cancels an active Muse generation turn for sessionID.
func (s *Service) StopSession(ctx context.Context, accountID, sessionID string) error {
	if !identifierRe.MatchString(sessionID) {
		return fmt.Errorf("%w: invalid session id", ErrInvalidInput)
	}
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return err
	}
	_, err = client.RequestJSON(ctx, http.MethodPost, "/chat/cancel", map[string]any{
		"session_id": sessionID,
	}, RequestOptions{})
	return err
}

// ListApprovals fetches pending permission approvals for accountID (service=1).
func (s *Service) ListApprovals(ctx context.Context, accountID string) ([]MuseApproval, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, err
	}
	res, err := client.RequestJSON(ctx, http.MethodGet, "/approvals", nil, RequestOptions{
		Service:          1,
		MaxResponseBytes: 512 * 1024,
	})
	if err != nil {
		return nil, err
	}
	rawList, ok := res["pending_approvals"].([]any)
	if !ok {
		rawList, _ = res["pending"].([]any)
	}
	approvals := make([]MuseApproval, 0, len(rawList))
	for _, item := range rawList {
		m, ok := item.(map[string]any)
		if !ok {
			continue
		}
		ap := normalizeApproval(m)
		if ap.ApprovalID == "" {
			continue
		}
		s.rememberApprovalRevision(accountID, ap.ApprovalID, ap.MessageRevision)
		approvals = append(approvals, ap)
	}
	return approvals, nil
}

// DecideApproval approves or denies a pending Muse permission request.
func (s *Service) DecideApproval(ctx context.Context, accountID, approvalID string, approved bool) error {
	if !identifierRe.MatchString(approvalID) {
		return fmt.Errorf("%w: invalid approval id", ErrInvalidInput)
	}
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return err
	}
	decision := "deny"
	reason := "Agent Fleet denied"
	if approved {
		decision = "allow_once"
		reason = "Agent Fleet approved"
	}
	rev := s.getApprovalRevision(accountID, approvalID)
	_, err = client.RequestJSON(ctx, http.MethodPost, "/approvals/"+approvalID+"/decide", map[string]any{
		"decision":                  decision,
		"expected_message_revision": rev,
		"notification_channel":      "ui",
		"reason":                    reason,
	}, RequestOptions{Service: 1})
	return err
}

// FetchScreenshot retrieves the cloud browser screenshot for accountID, strictly bounded to 8 MiB.
func (s *Service) FetchScreenshot(ctx context.Context, accountID string) ([]byte, string, error) {
	client, err := s.getClient(ctx, accountID)
	if err != nil {
		return nil, "", err
	}
	return client.FetchScreenshot(ctx)
}

func (s *Service) getClient(ctx context.Context, accountID string) (*Client, error) {
	if s == nil || s.store == nil || s.kr == nil {
		return nil, errors.New("muse service is not initialized")
	}
	accountID = strings.TrimSpace(accountID)
	if accountID == "" {
		return nil, fmt.Errorf("%w: account id is required", ErrInvalidInput)
	}
	rec, err := s.store.GetMuseAccount(ctx, accountID)
	if err != nil {
		return nil, err
	}
	if rec.Status == "disabled" {
		return nil, ErrAccountDisabled
	}

	cfgRaw := string(rec.ConfigJSON)
	s.clientsMu.Lock()
	if cached, ok := s.clients[accountID]; ok && cached.updatedAt.Equal(rec.UpdatedAt) && cached.configRaw == cfgRaw {
		s.clientsMu.Unlock()
		return cached.client, nil
	}
	s.clientsMu.Unlock()

	plain, err := s.kr.Decrypt(rec.CredentialsEnc, credentialsAAD)
	if err != nil {
		return nil, fmt.Errorf("decrypt muse credentials: %w", err)
	}
	var creds storedCredentials
	if err := json.Unmarshal(plain, &creds); err != nil {
		return nil, fmt.Errorf("decode muse credentials: %w", err)
	}
	cfg := parseAccountConfig(rec.ConfigJSON)
	client, err := newClient(creds.Cookie, cfg, s.allowPrivate)
	if err != nil {
		return nil, err
	}

	s.clientsMu.Lock()
	s.clients[accountID] = &cachedAccountClient{
		updatedAt: rec.UpdatedAt,
		configRaw: cfgRaw,
		client:    client,
	}
	s.clientsMu.Unlock()
	return client, nil
}

func (s *Service) invalidateClient(accountID string) {
	s.clientsMu.Lock()
	delete(s.clients, accountID)
	s.clientsMu.Unlock()
}

func (s *Service) publishUpdated(accountID, action string, extra any) {
	if s == nil || s.broker == nil {
		return
	}
	s.broker.Publish("muse.updated", map[string]any{
		"account_id": accountID,
		"action":     action,
		"account":    extra,
	})
}

func (s *Service) checkIdempotency(key, sessionID, textHash string) (map[string]any, bool, error) {
	s.msgMu.Lock()
	defer s.msgMu.Unlock()
	entry, ok := s.msgTokens[key]
	if !ok {
		return nil, false, nil
	}
	if entry.sessionID != sessionID || entry.textHash != textHash {
		return nil, false, ErrIdempotencyConflict
	}
	return cloneMap(entry.result), true, nil
}

func (s *Service) storeIdempotency(key, sessionID, textHash string, result map[string]any) {
	s.msgMu.Lock()
	defer s.msgMu.Unlock()
	if len(s.msgTokens) >= maxIdempotencyCache {
		clear(s.msgTokens)
	}
	s.msgTokens[key] = idempotencyEntry{
		sessionID: sessionID,
		textHash:  textHash,
		result:    cloneMap(result),
	}
}

func (s *Service) acquireInFlightLock(key string) func() {
	s.msgMu.Lock()
	if s.msgInFly == nil {
		s.msgInFly = make(map[string]*inFlightEntry)
	}
	entry, ok := s.msgInFly[key]
	if !ok {
		entry = &inFlightEntry{}
		s.msgInFly[key] = entry
	}
	entry.refs++
	s.msgMu.Unlock()

	entry.mu.Lock()
	return func() {
		entry.mu.Unlock()
		s.msgMu.Lock()
		entry.refs--
		if entry.refs <= 0 {
			delete(s.msgInFly, key)
		}
		s.msgMu.Unlock()
	}
}

func (s *Service) rememberApprovalRevision(accountID, approvalID string, rev int64) {
	key := accountID + "\x00" + approvalID
	s.revMu.Lock()
	defer s.revMu.Unlock()
	if _, exists := s.approvalRevisions[key]; !exists {
		if len(s.approvalRevisions) >= maxIdempotencyCache && len(s.approvalRevOrder) > 0 {
			dropCount := maxIdempotencyCache / 4
			if dropCount < 1 {
				dropCount = 1
			}
			if dropCount > len(s.approvalRevOrder) {
				dropCount = len(s.approvalRevOrder)
			}
			for _, oldKey := range s.approvalRevOrder[:dropCount] {
				delete(s.approvalRevisions, oldKey)
			}
			s.approvalRevOrder = append([]string(nil), s.approvalRevOrder[dropCount:]...)
		}
		s.approvalRevOrder = append(s.approvalRevOrder, key)
	}
	s.approvalRevisions[key] = rev
}

func (s *Service) getApprovalRevision(accountID, approvalID string) int64 {
	s.revMu.Lock()
	defer s.revMu.Unlock()
	return s.approvalRevisions[accountID+"\x00"+approvalID]
}

// RequestJSON performs a single bounded Muse RPC over Noise/WebSocket (or direct HTTP on custom mock bases).
func (c *Client) RequestJSON(ctx context.Context, method, path string, params map[string]any, opts RequestOptions) (map[string]any, error) {
	if method != http.MethodGet && method != http.MethodPost && method != http.MethodPatch {
		return nil, fmt.Errorf("%w: unsupported method %q", ErrInvalidInput, method)
	}
	if !strings.HasPrefix(path, "/") || strings.Contains(path, "://") {
		return nil, fmt.Errorf("%w: invalid path %q", ErrInvalidInput, path)
	}
	maxBytes := opts.MaxResponseBytes
	if maxBytes <= 0 {
		maxBytes = MaxBodyBytes
	}
	if maxBytes > MaxBodyBytes {
		return nil, fmt.Errorf("%w: invalid response budget", ErrInvalidInput)
	}

	var body []byte
	reqPath := path
	if method == http.MethodGet && len(params) > 0 {
		q := url.Values{}
		for k, v := range params {
			if v == nil {
				continue
			}
			q.Set(k, fmt.Sprintf("%v", v))
		}
		if enc := q.Encode(); enc != "" {
			if strings.Contains(reqPath, "?") {
				reqPath += "&" + enc
			} else {
				reqPath += "?" + enc
			}
		}
	} else if method != http.MethodGet {
		if params == nil {
			params = map[string]any{}
		}
		encoded, err := json.Marshal(params)
		if err != nil {
			return nil, fmt.Errorf("marshal request params: %w", err)
		}
		body = encoded
	}

	if c.isCustomBase && c.isDirectHTTP() {
		return c.directHTTPJSON(ctx, method, reqPath, body, maxBytes)
	}

	vmID, authToken, notaryToken, wsURL, err := c.ensureCredentials(ctx)
	if err != nil {
		var directErr *directHTTPFallbackError
		if errors.As(err, &directErr) && c.isCustomBase {
			c.markDirectHTTP()
			return c.directHTTPJSON(ctx, method, reqPath, body, maxBytes)
		}
		return nil, err
	}
	return c.requestOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, method, reqPath, body, opts.Service, opts.Subscription, maxBytes)
}

// FetchScreenshot retrieves a browser screenshot via the Muse gateway or custom REST endpoint,
// rejecting payloads larger than MaxBodyBytes (8 MiB).
func (c *Client) FetchScreenshot(ctx context.Context) ([]byte, string, error) {
	if c.isCustomBase && c.isDirectHTTP() {
		return c.fetchScreenshotHTTP(ctx)
	}

	vmID, authToken, notaryToken, wsURL, err := c.ensureCredentials(ctx)
	if err != nil {
		var directErr *directHTTPFallbackError
		if errors.As(err, &directErr) && c.isCustomBase {
			c.markDirectHTTP()
			return c.fetchScreenshotHTTP(ctx)
		}
		return nil, "", err
	}

	statusCode, headers, rawBody, err := c.rawOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, http.MethodGet, "/api/browser/screenshot", nil, 0, false, MaxBodyBytes)
	if err != nil {
		return nil, "", err
	}
	if statusCode == http.StatusNotFound {
		statusCode, headers, rawBody, err = c.rawOverNoiseWS(ctx, wsURL, vmID, authToken, notaryToken, http.MethodGet, "/screenshot", nil, 0, false, MaxBodyBytes)
		if err != nil {
			return nil, "", err
		}
	}
	return decodeScreenshotPayload(statusCode, headers, rawBody)
}

func (c *Client) fetchScreenshotHTTP(ctx context.Context) ([]byte, string, error) {
	statusCode, headers, rawBody, err := c.directHTTPRaw(ctx, http.MethodGet, "/api/browser/screenshot", nil, MaxBodyBytes)
	if err != nil {
		return nil, "", err
	}
	if statusCode == http.StatusNotFound {
		statusCode, headers, rawBody, err = c.directHTTPRaw(ctx, http.MethodGet, "/screenshot", nil, MaxBodyBytes)
		if err != nil {
			return nil, "", err
		}
	}
	return decodeScreenshotPayload(statusCode, headers, rawBody)
}

func decodeScreenshotPayload(statusCode int, contentType string, rawBody []byte) ([]byte, string, error) {
	if len(rawBody) > MaxBodyBytes {
		return nil, "", ErrResponseTooLarge
	}
	if statusCode < 200 || statusCode >= 300 {
		return nil, "", &MuseError{Code: "muse_rejected", Detail: fmt.Sprintf("screenshot HTTP %d", statusCode), Status: 409}
	}
	trimmed := bytes.TrimSpace(rawBody)
	if strings.Contains(strings.ToLower(contentType), "application/json") || bytes.HasPrefix(trimmed, []byte("{")) {
		var obj map[string]any
		if err := json.Unmarshal(trimmed, &obj); err != nil {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "invalid screenshot JSON", Status: 502}
		}
		unwrapped, err := unwrapMuseEnvelope(obj, statusCode)
		if err != nil {
			return nil, "", err
		}
		b64 := stringVal(unwrapped, "data_base64")
		if b64 == "" {
			b64 = stringVal(unwrapped, "screenshot")
		}
		if b64 == "" {
			b64 = stringVal(unwrapped, "data")
		}
		if b64 == "" {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "missing screenshot payload", Status: 502}
		}
		decoded, err := base64.StdEncoding.DecodeString(b64)
		if err != nil {
			return nil, "", &MuseError{Code: "muse_protocol", Detail: "invalid screenshot base64", Status: 502}
		}
		if len(decoded) > MaxBodyBytes {
			return nil, "", ErrResponseTooLarge
		}
		mimeType := stringVal(unwrapped, "mime")
		if mimeType == "" {
			mimeType = stringVal(unwrapped, "mime_type")
		}
		if mimeType == "" {
			mimeType = detectImageMIME(decoded)
		}
		return decoded, mimeType, nil
	}
	mimeType := strings.TrimSpace(strings.Split(contentType, ";")[0])
	if !strings.HasPrefix(strings.ToLower(mimeType), "image/") {
		mimeType = detectImageMIME(rawBody)
	}
	return rawBody, mimeType, nil
}

func detectImageMIME(data []byte) string {
	switch {
	case bytes.HasPrefix(data, []byte{0x89, 'P', 'N', 'G', '\r', '\n', 0x1a, '\n'}):
		return "image/png"
	case bytes.HasPrefix(data, []byte{0xff, 0xd8, 0xff}):
		return "image/jpeg"
	case len(data) >= 6 && (string(data[:6]) == "GIF87a" || string(data[:6]) == "GIF89a"):
		return "image/gif"
	case len(data) >= 12 && string(data[:4]) == "RIFF" && string(data[8:12]) == "WEBP":
		return "image/webp"
	default:
		if len(data) == 0 {
			return "application/octet-stream"
		}
		return http.DetectContentType(data)
	}
}

type directHTTPFallbackError struct{}

func (e *directHTTPFallbackError) Error() string { return "fallback to direct http" }

func (c *Client) isDirectHTTP() bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	return c.directHTTP
}

func (c *Client) markDirectHTTP() {
	c.mu.Lock()
	c.directHTTP = true
	c.mu.Unlock()
}

func (c *Client) clearCredentials() {
	c.mu.Lock()
	c.creds = nil
	c.mu.Unlock()
}

func (c *Client) ensureCredentials(ctx context.Context) (vmID, authToken, notaryToken, gatewayWS string, err error) {
	c.mu.Lock()
	defer c.mu.Unlock()

	wsGateway := DefaultGatewayURL
	if c.isCustomBase {
		u, _ := url.Parse(c.baseURL)
		scheme := "ws"
		if u.Scheme == "https" {
			scheme = "wss"
		}
		wsGateway = scheme + "://" + u.Host + "/v1/noise"
	}

	if c.creds != nil && time.Now().Before(c.creds.expiresAt) {
		return c.creds.vmID, c.creds.token, c.creds.notaryToken, wsGateway, nil
	}

	sessMap, status, err := c.authHTTP(ctx, "/api/session?vm_state=live", nil)
	if err != nil {
		if c.isCustomBase && (status == http.StatusNotFound || status == http.StatusMethodNotAllowed || status == http.StatusNotImplemented) {
			return "", "", "", "", &directHTTPFallbackError{}
		}
		return "", "", "", "", err
	}
	if stringVal(sessMap, "status") != "assigned" {
		return "", "", "", "", &MuseError{Code: "muse_not_ready", Detail: "Muse VM is not assigned yet", Status: 409}
	}
	endpoint := stringVal(sessMap, "endpoint_url")
	vmID = stringVal(sessMap, "vm_id")
	vmName := stringVal(sessMap, "vm_name")
	if endpoint == "" || !vmIDRe.MatchString(vmID) || vmName == "" {
		return "", "", "", "", &MuseError{Code: "muse_protocol", Detail: "unrecognized Muse session environment", Status: 502}
	}
	parsedEndpoint, err := validateEndpointURL(endpoint, c.baseURL, c.isCustomBase)
	if err != nil {
		return "", "", "", "", err
	}
	if c.isCustomBase && parsedEndpoint != nil {
		wsGateway = parsedEndpoint.String()
		if !strings.HasSuffix(parsedEndpoint.Path, "/noise") && (parsedEndpoint.Path == "" || parsedEndpoint.Path == "/") {
			uCopy := *parsedEndpoint
			uCopy.Path = "/v1/noise"
			wsGateway = uCopy.String()
		}
	}

	tokMap, _, err := c.authHTTP(ctx, "/api/hatch/token", map[string]any{
		"vmAddress": endpoint,
		"vmName":    vmName,
	})
	if err != nil {
		return "", "", "", "", err
	}
	authToken = stringVal(tokMap, "token")
	notaryToken = stringVal(tokMap, "notary_token")
	if authToken == "" || len(authToken) > 8192 {
		return "", "", "", "", &MuseError{Code: "muse_protocol", Detail: "missing Muse gateway token", Status: 502}
	}
	if strings.HasPrefix(notaryToken, "delegation.") {
		return "", "", "", "", &MuseError{Code: "muse_confidential_vm", Detail: "confidential VM requires recovery key", Status: 409}
	}

	c.creds = &cachedCredentials{
		vmID:        vmID,
		token:       authToken,
		notaryToken: notaryToken,
		expiresAt:   time.Now().Add(credentialTTL),
	}
	return vmID, authToken, notaryToken, wsGateway, nil
}

func (c *Client) authHTTP(ctx context.Context, path string, body any) (map[string]any, int, error) {
	var bodyReader io.Reader
	method := http.MethodGet
	if body != nil {
		method = http.MethodPost
		raw, err := json.Marshal(body)
		if err != nil {
			return nil, 0, fmt.Errorf("marshal auth body: %w", err)
		}
		bodyReader = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, bodyReader)
	if err != nil {
		return nil, 0, &MuseError{Code: "muse_auth_unavailable", Detail: "failed to construct auth request", Status: 502}
	}
	req.Header.Set("Cookie", c.cookieHeader)
	req.Header.Set("Origin", c.baseURL)
	req.Header.Set("Referer", c.baseURL+"/")
	req.Header.Set("Sec-Fetch-Site", "same-origin")
	req.Header.Set("Sec-Fetch-Mode", "cors")
	req.Header.Set("Sec-Fetch-Dest", "empty")
	req.Header.Set("Content-Type", "application/json")

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return nil, 0, &MuseError{Code: "muse_auth_unavailable", Detail: "unable to contact Muse auth endpoint", Status: 502}
	}
	defer resp.Body.Close()

	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden {
		return nil, resp.StatusCode, &MuseError{Code: "muse_login_expired", Detail: "Muse session expired", Status: 409}
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, resp.StatusCode, &MuseError{Code: "muse_auth_unavailable", Detail: fmt.Sprintf("Muse auth HTTP %d", resp.StatusCode), Status: 502}
	}

	raw, err := io.ReadAll(io.LimitReader(resp.Body, maxAuthResponseBytes+1))
	if err != nil {
		return nil, resp.StatusCode, &MuseError{Code: "muse_auth_unavailable", Detail: "failed to read auth response", Status: 502}
	}
	if len(raw) > maxAuthResponseBytes {
		return nil, resp.StatusCode, &MuseError{Code: "muse_protocol", Detail: "Muse auth response too large", Status: 502}
	}
	var obj map[string]any
	if err := json.Unmarshal(raw, &obj); err != nil || obj == nil {
		return nil, resp.StatusCode, &MuseError{Code: "muse_protocol", Detail: "invalid Muse auth JSON", Status: 502}
	}
	return obj, resp.StatusCode, nil
}

func (c *Client) directHTTPJSON(ctx context.Context, method, path string, body []byte, maxBytes int) (map[string]any, error) {
	statusCode, _, raw, err := c.directHTTPRaw(ctx, method, path, body, maxBytes)
	if err != nil {
		return nil, err
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 {
		trimmed = []byte("{}")
	}
	if statusCode == http.StatusUnauthorized || statusCode == http.StatusForbidden {
		return nil, &MuseError{Code: "muse_login_expired", Detail: "Muse session expired", Status: 409}
	}
	// Handle NDJSON subscription acks by parsing the first line.
	if idx := bytes.IndexByte(trimmed, '\n'); idx > 0 {
		trimmed = bytes.TrimSpace(trimmed[:idx])
	}
	var obj map[string]any
	if err := json.Unmarshal(trimmed, &obj); err != nil || obj == nil {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid Muse JSON response", Status: 502}
	}
	return unwrapMuseEnvelope(obj, statusCode)
}

func (c *Client) directHTTPRaw(ctx context.Context, method, path string, body []byte, maxBytes int) (int, string, []byte, error) {
	var bodyReader io.Reader
	if body != nil {
		bodyReader = bytes.NewReader(body)
	}
	req, err := http.NewRequestWithContext(ctx, method, c.baseURL+path, bodyReader)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "failed to build request", Status: 502}
	}
	req.Header.Set("Cookie", c.cookieHeader)
	req.Header.Set("Origin", c.baseURL)
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("Accept-Encoding", "identity")

	resp, err := c.httpClient.Do(req)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse HTTP request failed", Status: 502}
	}
	defer resp.Body.Close()

	if resp.ContentLength > int64(maxBytes) {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, ErrResponseTooLarge
	}
	raw, err := io.ReadAll(io.LimitReader(resp.Body, int64(maxBytes)+1))
	if err != nil {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, &MuseError{Code: "muse_transport", Detail: "failed to read response body", Status: 502}
	}
	if len(raw) > maxBytes {
		return resp.StatusCode, resp.Header.Get("Content-Type"), nil, ErrResponseTooLarge
	}
	return resp.StatusCode, resp.Header.Get("Content-Type"), raw, nil
}

func (c *Client) requestOverNoiseWS(
	ctx context.Context,
	wsBaseURL, vmID, authToken, notaryToken, method, path string,
	body []byte,
	service uint64,
	subscription bool,
	maxBytes int,
) (map[string]any, error) {
	statusCode, _, content, err := c.rawOverNoiseWS(ctx, wsBaseURL, vmID, authToken, notaryToken, method, path, body, service, subscription, maxBytes)
	if err != nil {
		return nil, err
	}
	trimmed := bytes.TrimSpace(content)
	if len(trimmed) == 0 {
		trimmed = []byte("{}")
	}
	if subscription && statusCode >= 200 && statusCode < 300 {
		if idx := bytes.IndexByte(trimmed, '\n'); idx > 0 {
			trimmed = bytes.TrimSpace(trimmed[:idx])
		}
	}
	var obj map[string]any
	if err := json.Unmarshal(trimmed, &obj); err != nil || obj == nil {
		return nil, &MuseError{Code: "muse_protocol", Detail: "invalid Muse JSON response", Status: 502}
	}
	return unwrapMuseEnvelope(obj, statusCode)
}

func (c *Client) rawOverNoiseWS(
	ctx context.Context,
	wsBaseURL, vmID, authToken, notaryToken, method, path string,
	body []byte,
	service uint64,
	subscription bool,
	maxBytes int,
) (int, string, []byte, error) {
	q := url.Values{}
	q.Set("vm_id", vmID)
	q.Set("auth_token", authToken)
	q.Set("app_id", "hatch-web")
	q.Set("request_id", uuid.NewString())
	if notaryToken != "" {
		q.Set("notary_token", notaryToken)
	}
	wsURL := wsBaseURL + "?" + q.Encode()

	dialCtx, cancel := context.WithTimeout(ctx, defaultHTTPTimeout)
	defer cancel()

	hdr := http.Header{}
	hdr.Set("Origin", c.baseURL)
	conn, _, err := websocket.Dial(dialCtx, wsURL, &websocket.DialOptions{
		HTTPClient: c.httpClient,
		HTTPHeader: hdr,
	})
	if err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse gateway connection failed", Status: 502}
	}
	defer func() {
		_ = conn.Close(websocket.StatusNormalClosure, "")
	}()
	conn.SetReadLimit(MaxWSFrameBytes)

	hs, err := NewMuseHandshake()
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to init Noise handshake", Status: 502}
	}
	msg1, err := hs.MuseFirstMessage()
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to create Noise msg1", Status: 502}
	}
	if err := conn.Write(dialCtx, websocket.MessageBinary, msg1); err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake write failed", Status: 502}
	}

	msgType, msg2, err := conn.Read(dialCtx)
	if err != nil || msgType != websocket.MessageBinary {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake read failed", Status: 502}
	}
	msg3, sendCipher, recvCipher, err := hs.MuseFinishHandshake(msg2)
	if err != nil {
		if errors.Is(err, ErrConfidentialVM) {
			return 0, "", nil, &MuseError{Code: "muse_confidential_vm", Detail: "confidential VM requires recovery key", Status: 409}
		}
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "Muse Noise handshake rejected", Status: 502}
	}
	if err := conn.Write(dialCtx, websocket.MessageBinary, msg3); err != nil {
		c.clearCredentials()
		return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse handshake msg3 write failed", Status: 502}
	}

	reqFrames, err := EncodeRequestFrames(method, path, body, service, sendCipher)
	if err != nil {
		return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "failed to encode request frames", Status: 502}
	}
	for _, frame := range reqFrames {
		if err := conn.Write(dialCtx, websocket.MessageBinary, frame); err != nil {
			c.clearCredentials()
			return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse request write failed", Status: 502}
		}
	}

	return readNoiseResponse(dialCtx, conn, recvCipher, subscription, maxBytes)
}

func readNoiseResponse(
	ctx context.Context,
	conn *websocket.Conn,
	recvCipher *CipherState,
	subscription bool,
	maxBytes int,
) (int, string, []byte, error) {
	decoder := NewFrameDecoder()
	var (
		content     bytes.Buffer
		status      = -1
		contentType string
	)
	for {
		msgType, encrypted, err := conn.Read(ctx)
		if err != nil {
			if errors.Is(ctx.Err(), context.DeadlineExceeded) {
				return 0, "", nil, &MuseError{Code: "muse_timeout", Detail: "Muse response timed out", Status: 504}
			}
			return 0, "", nil, &MuseError{Code: "muse_transport", Detail: "Muse response read failed", Status: 502}
		}
		if msgType != websocket.MessageBinary || len(encrypted) > MaxWSFrameBytes {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "invalid websocket frame", Status: 502}
		}
		plaintext, err := recvCipher.DecryptWithAD(nil, encrypted)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "Muse decryption failed", Status: 502}
		}
		assembled, err := decoder.Feed(plaintext)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		if assembled == nil {
			continue
		}

		outer, err := ParseWireFields(assembled)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		frameBytes, err := outer.OneBytes(1, nil)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		frame, err := ParseWireFields(frameBytes)
		if err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		}
		streamID, err := frame.OneVarint(1, 0)
		if err != nil || streamID != 1 {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected stream id", Status: 502}
		}
		if _, hasReset := frame[5]; hasReset {
			return 0, "", nil, &MuseError{Code: "muse_stream_reset", Detail: "Muse reset stream", Status: 502}
		}

		var incoming []byte
		var ended uint64

		if respBytes, hasResp, err := frame.One(3); err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		} else if hasResp {
			respFields, err := ParseWireFields(respBytes.Bytes)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			st, err := respFields.OneVarint(1, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			status = int(st)
			for _, rawHdr := range respFields[2] {
				hdrFields, err := ParseWireFields(rawHdr.Bytes)
				if err != nil {
					return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
				}
				hk, _ := hdrFields.OneBytes(1, nil)
				hv, _ := hdrFields.OneBytes(2, nil)
				lowerKey := strings.ToLower(string(hk))
				if lowerKey == "content-encoding" && len(hv) > 0 && string(hv) != "identity" {
					return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected content-encoding", Status: 502}
				}
				if lowerKey == "content-type" {
					contentType = string(hv)
				}
			}
			incoming, err = respFields.OneBytes(3, nil)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			ended, err = respFields.OneVarint(4, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
		} else if chunkVal, hasChunk, err := frame.One(4); err != nil {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
		} else if hasChunk && status >= 0 {
			chunkFields, err := ParseWireFields(chunkVal.Bytes)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			incoming, err = chunkFields.OneBytes(1, nil)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
			ended, err = chunkFields.OneVarint(2, 0)
			if err != nil {
				return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: err.Error(), Status: 502}
			}
		} else {
			return 0, "", nil, &MuseError{Code: "muse_protocol", Detail: "unexpected response frame", Status: 502}
		}

		if content.Len()+len(incoming) > maxBytes {
			return 0, "", nil, ErrResponseTooLarge
		}
		content.Write(incoming)

		if subscription && status >= 200 && status < 300 && len(bytes.TrimSpace(content.Bytes())) > 0 {
			scanner := bufio.NewScanner(bytes.NewReader(content.Bytes()))
			if scanner.Scan() {
				var probe map[string]any
				if json.Unmarshal(scanner.Bytes(), &probe) == nil && probe != nil {
					return status, contentType, scanner.Bytes(), nil
				}
			}
		}

		if ended != 0 {
			return status, contentType, content.Bytes(), nil
		}
	}
}

func unwrapMuseEnvelope(value map[string]any, status int) (map[string]any, error) {
	if status < 200 || status >= 300 {
		return nil, &MuseError{Code: "muse_rejected", Detail: fmt.Sprintf("Muse rejected request (status %d)", status), Status: 409}
	}
	if okVal, hasOK := value["ok"].(bool); hasOK && !okVal {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse rejected operation", Status: 409}
	}
	if st, _ := value["status"].(string); st == "err" {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse rejected operation", Status: 409}
	}
	if _, hasErr := value["error"]; hasErr {
		return nil, &MuseError{Code: "muse_rejected", Detail: "Muse returned error", Status: 409}
	}
	if okVal, hasOK := value["ok"].(bool); hasOK && okVal {
		if res, ok := value["result"].(map[string]any); ok {
			return res, nil
		}
		return value, nil
	}
	if typ, _ := value["type"].(string); typ == "res" {
		if st, _ := value["status"].(string); st == "ok" {
			if payload, ok := value["payload"].(map[string]any); ok {
				return payload, nil
			}
			return map[string]any{}, nil
		}
	}
	return value, nil
}

func recordToDTO(rec store.MuseAccountRecord) AccountDTO {
	cfg := parseAccountConfig(rec.ConfigJSON)
	return AccountDTO{
		ID:          rec.ID,
		Name:        rec.Name,
		Provider:    rec.Provider,
		Status:      rec.Status,
		AutoApprove: cfg.AutoApprove,
		BaseURL:     cfg.BaseURL,
		UpdatedAt:   rec.UpdatedAt,
	}
}

func parseAccountConfig(raw json.RawMessage) AccountConfig {
	cfg := AccountConfig{BaseURL: DefaultBaseURL}
	if len(raw) == 0 {
		return cfg
	}
	_ = json.Unmarshal(raw, &cfg)
	if strings.TrimSpace(cfg.BaseURL) == "" {
		cfg.BaseURL = DefaultBaseURL
	}
	return cfg
}

func normalizeSession(m map[string]any) MuseSession {
	sid := stringVal(m, "session_id")
	if sid == "" {
		sid = stringVal(m, "id")
	}
	actState := stringVal(m, "activity_state")
	if actState == "" {
		actState = stringVal(m, "status")
	}
	if actState == "" {
		actState = "unknown"
	}
	actAt := stringVal(m, "activity_at")
	updAt := stringVal(m, "updated_at")
	if actAt == "" {
		actAt = updAt
	}

	sess := MuseSession{
		SessionID:     sid,
		Title:         stringVal(m, "title"),
		ActivityState: actState,
		ActivityAt:    actAt,
		UpdatedAt:     updAt,
	}

	rawSide, ok := m["side_chats"].([]any)
	if !ok {
		rawSide, _ = m["peer_sidechats"].([]any)
	}
	if len(rawSide) > 0 {
		sess.SideChats = make([]MuseSideChat, 0, len(rawSide))
		for _, item := range rawSide {
			sm, ok := item.(map[string]any)
			if !ok {
				continue
			}
			sc := MuseSideChat{
				SessionID:     firstNonEmpty(stringVal(sm, "session_id"), stringVal(sm, "id")),
				Title:         stringVal(sm, "title"),
				ActivityState: firstNonEmpty(stringVal(sm, "activity_state"), stringVal(sm, "status")),
				ActivityAt:    firstNonEmpty(stringVal(sm, "activity_at"), stringVal(sm, "updated_at")),
				PeerID:        stringVal(sm, "peer_id"),
			}
			sess.SideChats = append(sess.SideChats, sc)
		}
	}

	bm, ok := m["browser"].(map[string]any)
	if !ok {
		bm, ok = m["browser_info"].(map[string]any)
	}
	if ok && bm != nil {
		active, _ := bm["active"].(bool)
		st := stringVal(bm, "status")
		dst := stringVal(bm, "display_status")
		if !active && st != "" && st != "idle" && st != "stopped" && st != "completed" {
			active = true
		}
		sess.Browser = &MuseBrowserInfo{
			Active:        active,
			Status:        st,
			DisplayStatus: dst,
			URL:           stringVal(bm, "url"),
			Title:         stringVal(bm, "title"),
			ScreenshotURL: stringVal(bm, "screenshot_url"),
		}
	}
	return sess
}

func normalizeApproval(m map[string]any) MuseApproval {
	apID := firstNonEmpty(stringVal(m, "approval_id"), stringVal(m, "id"))
	sessionID := firstNonEmpty(stringVal(m, "session_id"), stringVal(m, "thread_id"))
	if sessionID == "" {
		if scope, ok := m["scope"].(map[string]any); ok {
			sessionID = firstNonEmpty(stringVal(scope, "session_id"), stringVal(scope, "thread_id"))
		}
	}
	var rev int64
	if f, ok := m["message_revision"].(float64); ok {
		rev = int64(f)
	}
	status := stringVal(m, "status")
	if status == "" {
		status = "pending"
	}
	return MuseApproval{
		ApprovalID:      apID,
		SessionID:       sessionID,
		MessageRevision: rev,
		Status:          status,
		ToolName:        firstNonEmpty(stringVal(m, "tool_name"), stringVal(m, "tool")),
		Title:           stringVal(m, "title"),
		Description:     firstNonEmpty(stringVal(m, "description"), stringVal(m, "reason")),
	}
}

func normalizeHistoryMessage(m map[string]any) MuseHistoryMessage {
	msg := MuseHistoryMessage{
		Seq:       extractInt64(m, "seq", "sequence"),
		Role:      extractString(m, "role", "sender"),
		Text:      extractHistoryText(m),
		Status:    extractString(m, "status"),
		Timestamp: extractString(m, "created_at", "timestamp", "emitted_at"),
		Cards:     extractCards(m),
	}
	return msg
}

func extractHistoryText(m map[string]any) string {
	text := extractString(m, "text", "content", "message")
	if text == "" && m != nil {
		if blocks, ok := m["content"].([]any); ok {
			var parts []string
			for _, b := range blocks {
				if bm, ok := b.(map[string]any); ok {
					if t := extractString(bm, "text", "content"); t != "" {
						parts = append(parts, t)
					}
				}
			}
			text = strings.Join(parts, "\n")
		}
	}
	return protocol.RedactText(text)
}

func extractCards(m map[string]any) []map[string]any {
	if m == nil {
		return nil
	}
	rawCards, ok := m["cards"].([]any)
	if !ok || len(rawCards) == 0 {
		return nil
	}
	cards := make([]map[string]any, 0, len(rawCards))
	for _, item := range rawCards {
		cm, ok := item.(map[string]any)
		if !ok {
			continue
		}
		if redacted, ok := redactAnyValue(cm).(map[string]any); ok {
			cards = append(cards, redacted)
		}
	}
	if len(cards) == 0 {
		return nil
	}
	return cards
}

func redactAnyValue(v any) any {
	switch x := v.(type) {
	case string:
		return protocol.RedactText(x)
	case []any:
		out := make([]any, len(x))
		for i, item := range x {
			out[i] = redactAnyValue(item)
		}
		return out
	case map[string]any:
		out := make(map[string]any, len(x))
		for k, val := range x {
			out[k] = redactAnyValue(val)
		}
		return out
	default:
		return v
	}
}

func extractString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v := stringVal(m, k); v != "" {
			return v
		}
	}
	return ""
}

func extractInt64(m map[string]any, keys ...string) int64 {
	if m == nil {
		return 0
	}
	for _, k := range keys {
		v, ok := m[k]
		if !ok || v == nil {
			continue
		}
		switch n := v.(type) {
		case float64:
			return int64(n)
		case int64:
			return n
		case int:
			return int64(n)
		case json.Number:
			if parsed, err := n.Int64(); err == nil {
				return parsed
			}
		case string:
			if parsed, err := strconv.ParseInt(strings.TrimSpace(n), 10, 64); err == nil {
				return parsed
			}
		}
	}
	return 0
}

func extractBool(m map[string]any, keys ...string) bool {
	if m == nil {
		return false
	}
	for _, k := range keys {
		if b, ok := m[k].(bool); ok {
			return b
		}
	}
	return false
}

func stringVal(m map[string]any, key string) string {
	if m == nil {
		return ""
	}
	v, ok := m[key]
	if !ok || v == nil {
		return ""
	}
	s, ok := v.(string)
	if !ok {
		return ""
	}
	return s
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if v != "" {
			return v
		}
	}
	return ""
}

func hashString(s string) string {
	sum := sha256.Sum256([]byte(s))
	return hex.EncodeToString(sum[:])
}

func cloneMap(src map[string]any) map[string]any {
	if src == nil {
		return nil
	}
	raw, err := json.Marshal(src)
	if err != nil {
		out := make(map[string]any, len(src))
		for k, v := range src {
			out[k] = v
		}
		return out
	}
	var dst map[string]any
	if err := json.Unmarshal(raw, &dst); err != nil {
		return src
	}
	return dst
}
