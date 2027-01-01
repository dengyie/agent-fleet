package muse

import (
	"encoding/json"
	"errors"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"regexp"
	"strings"
	"sync"
	"time"

	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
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
