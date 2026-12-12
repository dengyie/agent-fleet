package agents

import (
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agySlotSettingsFileName            = "slot-settings.json"
	defaultAGYMaxConcurrentActiveSlots = 2
)

// AGYSlotConfig stores per-slot authentication and proxy settings for isolated AGY slots 1..10.
type AGYSlotConfig struct {
	AuthMethod  string    `json:"auth_method,omitempty"`
	APIKey      string    `json:"api_key,omitempty"`
	GCPProject  string    `json:"gcp_project,omitempty"`
	GCPLocation string    `json:"gcp_location,omitempty"`
	ProxyURL    string    `json:"proxy_url,omitempty"`
	UpdatedAt   time.Time `json:"updated_at,omitempty"`
}

var agySlotConfigMu sync.Mutex

func agySlotSettingsPath() string {
	return filepath.Join(AGYSlotsRoot(), agySlotSettingsFileName)
}

func validateAGYAuthMethod(raw string) (string, error) {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return string(AGYAuthOAuthPersonal), nil
	}
	switch AGYAuthMethod(trimmed) {
	case AGYAuthOAuthPersonal, AGYAuthOAuthBusiness, AGYAuthGeminiAPIKey, AGYAuthAgentPlatform:
		return trimmed, nil
	default:
		return "", fmt.Errorf("unsupported agy auth_method %q (expected oauth-personal, oauth-business, gemini-api-key, or agent-platform)", trimmed)
	}
}

func validateAGYProxyURL(raw string) (string, error) {
	if strings.ContainsAny(raw, "\r\n\x00") {
		return "", errors.New("proxy_url must not contain control characters")
	}
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return "", nil
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		return "", fmt.Errorf("invalid proxy_url: %w", err)
	}
	scheme := strings.ToLower(u.Scheme)
	switch scheme {
	case "http", "https", "socks5", "socks5h":
	default:
		return "", fmt.Errorf("unsupported proxy_url scheme %q (expected http, https, socks5, or socks5h)", u.Scheme)
	}
	if strings.TrimSpace(u.Host) == "" || strings.TrimSpace(u.Hostname()) == "" {
		return "", errors.New("proxy_url must include a non-empty host")
	}
	return trimmed, nil
}

func validateAGYControlFreeText(field, raw string) (string, error) {
	if strings.ContainsAny(raw, "\r\n\x00") {
		return "", fmt.Errorf("%s must not contain control characters", field)
	}
	return strings.TrimSpace(raw), nil
}

// LoadAGYSlotConfigs loads persisted per-slot AGY auth and proxy configurations from disk.
func LoadAGYSlotConfigs() map[int]AGYSlotConfig {
	agySlotConfigMu.Lock()
	defer agySlotConfigMu.Unlock()
	return loadAGYSlotConfigsLocked()
}

func loadAGYSlotConfigsLocked() map[int]AGYSlotConfig {
	out := make(map[int]AGYSlotConfig)
	data, err := os.ReadFile(agySlotSettingsPath())
	if err != nil {
		return out
	}
	var raw map[string]AGYSlotConfig
	if err := json.Unmarshal(data, &raw); err != nil {
		return out
	}
	for k, cfg := range raw {
		slot, err := strconv.Atoi(strings.TrimSpace(k))
		if err != nil || slot < agyMinSlot || slot > agyMaxSlot {
			continue
		}
		if method, merr := validateAGYAuthMethod(cfg.AuthMethod); merr == nil {
			cfg.AuthMethod = method
		} else {
			cfg.AuthMethod = string(AGYAuthOAuthPersonal)
		}
		cfg.APIKey = strings.TrimSpace(cfg.APIKey)
		cfg.GCPProject = strings.TrimSpace(cfg.GCPProject)
		cfg.GCPLocation = strings.TrimSpace(cfg.GCPLocation)
		cfg.ProxyURL = strings.TrimSpace(cfg.ProxyURL)
		out[slot] = cfg
	}
	return out
}

func saveAGYSlotConfigsLocked(cfgs map[int]AGYSlotConfig) error {
	serializable := make(map[string]AGYSlotConfig, len(cfgs))
	for slot, cfg := range cfgs {
		if slot < agyMinSlot || slot > agyMaxSlot {
			continue
		}
		if cfg.AuthMethod == "" {
			cfg.AuthMethod = string(AGYAuthOAuthPersonal)
		}
		serializable[strconv.Itoa(slot)] = cfg
	}
	data, err := json.MarshalIndent(serializable, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal agy slot settings: %w", err)
	}
	data = append(data, '\n')
	return writePrivateAtomicFile(agySlotSettingsPath(), data)
}

// GetAGYSlotConfig returns the effective auth and proxy configuration for slot (defaulting AuthMethod to oauth-personal).
func GetAGYSlotConfig(slot int) AGYSlotConfig {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return AGYSlotConfig{AuthMethod: string(AGYAuthOAuthPersonal)}
	}
	cfgs := LoadAGYSlotConfigs()
	cfg, ok := cfgs[slot]
	if !ok {
		return AGYSlotConfig{AuthMethod: string(AGYAuthOAuthPersonal)}
	}
	if cfg.AuthMethod == "" {
		cfg.AuthMethod = string(AGYAuthOAuthPersonal)
	}
	return cfg
}

// ApplyAGYSlotConfig validates and atomically updates per-slot AGY auth and proxy settings.
// Existing APIKey and ProxyURL are preserved when omitted unless ClearAPIKey or ClearProxy is true.
func ApplyAGYSlotConfig(args protocol.AGYSetSlotConfigArgs) error {
	if args.Slot < agyMinSlot || args.Slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [%d, %d]", args.Slot, agyMinSlot, agyMaxSlot)
	}
	method, err := validateAGYAuthMethod(args.AuthMethod)
	if err != nil {
		return err
	}
	proxyURL, err := validateAGYProxyURL(args.ProxyURL)
	if err != nil {
		return err
	}
	apiKey, err := validateAGYControlFreeText("api_key", args.APIKey)
	if err != nil {
		return err
	}
	gcpProject, err := validateAGYControlFreeText("gcp_project", args.GCPProject)
	if err != nil {
		return err
	}
	gcpLocation, err := validateAGYControlFreeText("gcp_location", args.GCPLocation)
	if err != nil {
		return err
	}

	agySlotConfigMu.Lock()
	defer agySlotConfigMu.Unlock()

	cfgs := loadAGYSlotConfigsLocked()
	next := cfgs[args.Slot]

	if strings.TrimSpace(args.AuthMethod) != "" {
		next.AuthMethod = method
	} else if next.AuthMethod == "" {
		next.AuthMethod = string(AGYAuthOAuthPersonal)
	}

	if args.ClearAPIKey {
		next.APIKey = ""
	} else if apiKey != "" {
		next.APIKey = apiKey
	}

	if args.ClearProxy {
		next.ProxyURL = ""
	} else if proxyURL != "" {
		next.ProxyURL = proxyURL
	}

	if gcpProject != "" {
		next.GCPProject = gcpProject
	}
	if gcpLocation != "" {
		next.GCPLocation = gcpLocation
	}

	next.UpdatedAt = time.Now().UTC()
	cfgs[args.Slot] = next
	return saveAGYSlotConfigsLocked(cfgs)
}

// RedactProxyURL redacts any password in a proxy URL (e.g., user:pass@host -> user:***@host).
func RedactProxyURL(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return ""
	}
	u, err := url.Parse(trimmed)
	if err != nil {
		if idx := strings.LastIndex(trimmed, "@"); idx >= 0 {
			if schemeIdx := strings.Index(trimmed, "://"); schemeIdx >= 0 && schemeIdx+3 <= idx {
				return trimmed[:schemeIdx+3] + "***@" + protocol.RedactText(trimmed[idx+1:])
			}
		}
		return "[REDACTED]"
	}
	if u.User == nil {
		return u.String()
	}
	if _, hasPass := u.User.Password(); !hasPass {
		return u.String()
	}
	username := u.User.Username()
	clone := *u
	clone.User = nil
	base := clone.String()
	// Insert unescaped user:***@ after scheme:// so "***" is never percent-encoded as %2A%2A%2A.
	authPrefix := "***@"
	if username != "" {
		authPrefix = url.QueryEscape(username) + ":***@"
		if !strings.ContainsAny(username, ":@/?#[]% ") {
			authPrefix = username + ":***@"
		}
	}
	if idx := strings.Index(base, "://"); idx >= 0 {
		return base[:idx+3] + authPrefix + base[idx+3:]
	}
	return authPrefix + base
}

// MaskAPIKey returns a masked representation of an API key (e.g., "***xxxx").
func MaskAPIKey(raw string) string {
	trimmed := strings.TrimSpace(raw)
	if trimmed == "" {
		return ""
	}
	if len(trimmed) <= 4 {
		return "***"
	}
	return "***" + trimmed[len(trimmed)-4:]
}

func formatAGYConfigAccountHint(cfg AGYSlotConfig) string {
	switch AGYAuthMethod(cfg.AuthMethod) {
	case AGYAuthGeminiAPIKey:
		if cfg.APIKey != "" {
			return fmt.Sprintf("API Key (%s)", MaskAPIKey(cfg.APIKey))
		}
	case AGYAuthAgentPlatform:
		if cfg.GCPProject != "" {
			return fmt.Sprintf("Vertex/Platform (%s)", cfg.GCPProject)
		}
		if cfg.APIKey != "" {
			return fmt.Sprintf("Platform (%s)", MaskAPIKey(cfg.APIKey))
		}
	}
	return ""
}

type agySlotConcurrencyGate struct {
	mu       sync.Mutex
	maxSlots int
	inFlight map[int]int
}

var agySlotGate = &agySlotConcurrencyGate{
	maxSlots: defaultAGYMaxConcurrentActiveSlots,
	inFlight: make(map[int]int),
}

// SetAGYMaxConcurrentActiveSlots configures the maximum number of distinct AGY slots
// allowed to execute concurrently (defaults to 2 when n <= 0, clamped to [1, 10]).
func SetAGYMaxConcurrentActiveSlots(n int) {
	if n <= 0 {
		n = defaultAGYMaxConcurrentActiveSlots
	} else if n > agyMaxSlot {
		n = agyMaxSlot
	}
	agySlotGate.mu.Lock()
	agySlotGate.maxSlots = n
	agySlotGate.mu.Unlock()
}

// GetAGYMaxConcurrentActiveSlots returns the configured maximum number of distinct concurrent active AGY slots.
func GetAGYMaxConcurrentActiveSlots() int {
	agySlotGate.mu.Lock()
	defer agySlotGate.mu.Unlock()
	if agySlotGate.maxSlots <= 0 {
		return defaultAGYMaxConcurrentActiveSlots
	}
	return agySlotGate.maxSlots
}

func acquireActiveAGYSlot(slot int) (func(), error) {
	agySlotGate.mu.Lock()
	limit := agySlotGate.maxSlots
	if limit <= 0 {
		limit = defaultAGYMaxConcurrentActiveSlots
	}
	if agySlotGate.inFlight[slot] == 0 && len(agySlotGate.inFlight) >= limit {
		agySlotGate.mu.Unlock()
		return func() {}, fmt.Errorf("agy_concurrent_slot_limit_reached: max %d concurrent active AGY slots reached", limit)
	}
	agySlotGate.inFlight[slot]++
	agySlotGate.mu.Unlock()

	var once sync.Once
	release := func() {
		once.Do(func() {
			agySlotGate.mu.Lock()
			if cur := agySlotGate.inFlight[slot]; cur <= 1 {
				delete(agySlotGate.inFlight, slot)
			} else {
				agySlotGate.inFlight[slot] = cur - 1
			}
			agySlotGate.mu.Unlock()
		})
	}
	return release, nil
}
