package config

import (
	"errors"
	"fmt"
	"net/netip"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"gopkg.in/yaml.v3"
)

const (
	DefaultListen                   = ":8790"
	DefaultDataDir                  = "./data"
	DefaultWebDir                   = "./web/dist"
	DefaultCacheRetentionDays       = 3
	DefaultCacheMaxEventsPerSession = 100
	DefaultCacheMaxBytes            = int64(256 * 1024 * 1024)
)

// Config holds the runtime configuration for fleet-hub.
type Config struct {
	Listen                   string   `yaml:"listen"`
	DataDir                  string   `yaml:"data_dir"`
	WebDir                   string   `yaml:"web_dir"`
	ReleasesDir              string   `yaml:"releases_dir"`
	ArtifactsDir             string   `yaml:"artifacts_dir"`
	PublicURL                string   `yaml:"public_url"`
	TrustedProxies           []string `yaml:"trusted_proxies"`
	CookieSecure             bool     `yaml:"cookie_secure"`
	CacheRetentionDays       int      `yaml:"cache_retention_days"`
	CacheMaxEventsPerSession int      `yaml:"cache_max_events_per_session"`
	CacheMaxBytes            int64    `yaml:"cache_max_bytes"`
}

// Default returns a Config populated with safe local development defaults.
func Default() *Config {
	return &Config{
		Listen:                   DefaultListen,
		DataDir:                  DefaultDataDir,
		WebDir:                   DefaultWebDir,
		CookieSecure:             false,
		CacheRetentionDays:       DefaultCacheRetentionDays,
		CacheMaxEventsPerSession: DefaultCacheMaxEventsPerSession,
		CacheMaxBytes:            DefaultCacheMaxBytes,
	}
}

// Load reads a YAML configuration file from path, applies defaults and env overrides, and validates it.
func Load(path string) (*Config, error) {
	cfg := Default()
	if strings.TrimSpace(path) != "" {
		raw, err := os.ReadFile(path)
		if err != nil {
			return nil, fmt.Errorf("read config %s: %w", path, err)
		}
		if err := yaml.Unmarshal(raw, cfg); err != nil {
			return nil, fmt.Errorf("parse config %s: %w", path, err)
		}
	}
	cfg.ApplyEnv()
	cfg.ApplyDefaults()
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return cfg, nil
}

// LoadOptional reads path if it exists; if path does not exist, it returns Default() with env overrides applied.
func LoadOptional(path string) (*Config, error) {
	if strings.TrimSpace(path) != "" {
		if _, err := os.Stat(path); err == nil {
			return Load(path)
		} else if !os.IsNotExist(err) {
			return nil, fmt.Errorf("stat config %s: %w", path, err)
		}
	}
	cfg := Default()
	cfg.ApplyEnv()
	cfg.ApplyDefaults()
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return cfg, nil
}

// ApplyEnv applies optional FLEET_* environment variable overrides.
func (c *Config) ApplyEnv() {
	if v := strings.TrimSpace(os.Getenv("FLEET_LISTEN")); v != "" {
		c.Listen = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_DATA_DIR")); v != "" {
		c.DataDir = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_WEB_DIR")); v != "" {
		c.WebDir = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_RELEASES_DIR")); v != "" {
		c.ReleasesDir = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_ARTIFACTS_DIR")); v != "" {
		c.ArtifactsDir = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_PUBLIC_URL")); v != "" {
		c.PublicURL = v
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_TRUSTED_PROXIES")); v != "" {
		parts := strings.Split(v, ",")
		out := make([]string, 0, len(parts))
		for _, part := range parts {
			if trimmed := strings.TrimSpace(part); trimmed != "" {
				out = append(out, trimmed)
			}
		}
		c.TrustedProxies = out
	}
	if v := strings.TrimSpace(os.Getenv("FLEET_COOKIE_SECURE")); v != "" {
		if b, err := strconv.ParseBool(v); err == nil {
			c.CookieSecure = b
		}
	}
}

// ApplyDefaults fills any zero-valued fields with defaults and normalizes strings.
func (c *Config) ApplyDefaults() {
	c.Listen = strings.TrimSpace(c.Listen)
	if c.Listen == "" {
		c.Listen = DefaultListen
	}
	c.DataDir = strings.TrimSpace(c.DataDir)
	if c.DataDir == "" {
		c.DataDir = DefaultDataDir
	}
	c.WebDir = strings.TrimSpace(c.WebDir)
	c.ReleasesDir = strings.TrimSpace(c.ReleasesDir)
	if c.ReleasesDir == "" {
		c.ReleasesDir = filepath.Join(c.DataDir, "releases")
	}
	c.ArtifactsDir = strings.TrimSpace(c.ArtifactsDir)
	if c.ArtifactsDir == "" {
		c.ArtifactsDir = filepath.Join(c.DataDir, "artifacts")
	}
	c.PublicURL = strings.TrimRight(strings.TrimSpace(c.PublicURL), "/")
	if c.CacheRetentionDays <= 0 {
		c.CacheRetentionDays = DefaultCacheRetentionDays
	}
	if c.CacheMaxEventsPerSession <= 0 {
		c.CacheMaxEventsPerSession = DefaultCacheMaxEventsPerSession
	}
	if c.CacheMaxBytes <= 0 {
		c.CacheMaxBytes = DefaultCacheMaxBytes
	}
}

// Validate verifies required configuration invariants.
func (c *Config) Validate() error {
	if strings.TrimSpace(c.Listen) == "" {
		return errors.New("listen address must not be empty")
	}
	if strings.TrimSpace(c.DataDir) == "" {
		return errors.New("data_dir must not be empty")
	}
	for _, raw := range c.TrustedProxies {
		entry := strings.TrimSpace(raw)
		if entry == "" {
			continue
		}
		if _, err := netip.ParsePrefix(entry); err == nil {
			continue
		}
		if _, err := netip.ParseAddr(entry); err != nil {
			return fmt.Errorf("invalid trusted_proxies entry %q: expected IP or CIDR", entry)
		}
	}
	return nil
}

// CacheMaxAge returns the configured cache retention window as a time.Duration.
func (c *Config) CacheMaxAge() time.Duration {
	days := c.CacheRetentionDays
	if days <= 0 {
		days = DefaultCacheRetentionDays
	}
	return time.Duration(days) * 24 * time.Hour
}
