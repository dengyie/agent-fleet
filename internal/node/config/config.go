package config

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"gopkg.in/yaml.v3"
)

const (
	DefaultMaxParallelSessions       = 4
	DefaultQuotaProbeIntervalMinutes = 15
	DefaultQuotaProbeJitterSeconds   = 12
	DefaultMaxConcurrentActiveSlots  = 2
	ProxyModeAuto                    = "auto"
	ProxyModeDirect                  = "direct"
	ProxyModeSystem                  = "system"
)

var (
	ErrProjectNotAllowed = errors.New("project not in allowlist")
	ErrInvalidConfig     = errors.New("invalid node config")
)

type ProjectConfig struct {
	Name string `yaml:"name" json:"name"`
	Path string `yaml:"path" json:"path"`
}

type AGYPolicyConfig struct {
	AutoQuotaProbe            *bool `yaml:"auto_quota_probe,omitempty" json:"auto_quota_probe,omitempty"`
	QuotaProbeIntervalMinutes int   `yaml:"quota_probe_interval_minutes,omitempty" json:"quota_probe_interval_minutes,omitempty"`
	QuotaProbeJitterSeconds   *int  `yaml:"quota_probe_jitter_seconds,omitempty" json:"quota_probe_jitter_seconds,omitempty"`
	MaxConcurrentActiveSlots  int   `yaml:"max_concurrent_active_slots,omitempty" json:"max_concurrent_active_slots,omitempty"`
}

type NodeConfig struct {
	mu sync.RWMutex `yaml:"-" json:"-"`

	HubURL               string          `yaml:"hub_url" json:"hub_url"`
	NodeID               string          `yaml:"node_id" json:"node_id"`
	NodeName             string          `yaml:"node_name" json:"node_name"`
	PrivateKeyPath       string          `yaml:"private_key_path" json:"private_key_path"`
	HubPublicKey         string          `yaml:"hub_public_key" json:"hub_public_key"`
	Projects             []ProjectConfig `yaml:"projects,omitempty" json:"projects,omitempty"`
	MaxParallelSessions  int             `yaml:"max_parallel_sessions" json:"max_parallel_sessions"`
	ProxyMode            string          `yaml:"proxy_mode" json:"proxy_mode"`
	DisableSelfRestart   bool            `yaml:"disable_self_restart,omitempty" json:"disable_self_restart,omitempty"`
	AGYPolicy            AGYPolicyConfig `yaml:"agy_policy,omitempty" json:"agy_policy,omitempty"`
	EnableTerminalBroker *bool           `yaml:"enable_terminal_broker,omitempty" json:"enable_terminal_broker,omitempty"`
}

// DefaultConfigDir returns the default ~/.config/agent-fleet directory.
func DefaultConfigDir() string {
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		if cfgDir, cerr := os.UserConfigDir(); cerr == nil && strings.TrimSpace(cfgDir) != "" {
			return filepath.Join(cfgDir, "agent-fleet")
		}
		return filepath.Join(os.TempDir(), "agent-fleet")
	}
	return filepath.Join(home, ".config", "agent-fleet")
}

// DefaultConfigPath returns the default node.yaml configuration path.
func DefaultConfigPath() string {
	return filepath.Join(DefaultConfigDir(), "node.yaml")
}

// DefaultPrivateKeyPath returns the default node Ed25519 private key path.
func DefaultPrivateKeyPath() string {
	return filepath.Join(DefaultConfigDir(), "node.key")
}

// Load reads, applies defaults to, and validates a NodeConfig YAML file.
func Load(path string) (*NodeConfig, error) {
	data, err := os.ReadFile(path)
	if err != nil {
		return nil, fmt.Errorf("read config %s: %w", path, err)
	}
	var cfg NodeConfig
	if err := yaml.Unmarshal(data, &cfg); err != nil {
		return nil, fmt.Errorf("parse config %s: %w", path, err)
	}
	cfg.ApplyDefaults()
	if err := cfg.Validate(); err != nil {
		return nil, err
	}
	return &cfg, nil
}

// Save writes cfg as YAML to path atomically with 0600 permissions on POSIX.
func Save(path string, cfg *NodeConfig) error {
	if cfg == nil {
		return fmt.Errorf("%w: nil config", ErrInvalidConfig)
	}
	copyCfg := cfg.cloneSnapshot()
	copyCfg.ApplyDefaults()
	if err := copyCfg.Validate(); err != nil {
		return err
	}

	data, err := yaml.Marshal(copyCfg)
	if err != nil {
		return fmt.Errorf("marshal config: %w", err)
	}

	dir := filepath.Dir(path)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("create config dir: %w", err)
	}
	if runtime.GOOS != "windows" {
		_ = os.Chmod(dir, 0o700)
	}

	tmp, err := os.CreateTemp(dir, ".node.yaml.tmp-*")
	if err != nil {
		return fmt.Errorf("create temp config: %w", err)
	}
	tmpName := tmp.Name()
	cleanup := func() {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
	}

	if runtime.GOOS != "windows" {
		if err := tmp.Chmod(0o600); err != nil {
			cleanup()
			return fmt.Errorf("chmod temp config: %w", err)
		}
	}
	if _, err := tmp.Write(data); err != nil {
		cleanup()
		return fmt.Errorf("write temp config: %w", err)
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpName)
		return fmt.Errorf("close temp config: %w", err)
	}
	if err := os.Rename(tmpName, path); err != nil {
		_ = os.Remove(tmpName)
		return fmt.Errorf("rename config: %w", err)
	}
	return nil
}

// Clone returns a heap-allocated deep copy of NodeConfig without copying the internal mutex.
func (c *NodeConfig) Clone() *NodeConfig {
	return c.cloneSnapshot()
}

func (c *NodeConfig) cloneSnapshot() *NodeConfig {
	if c == nil {
		return &NodeConfig{}
	}
	c.mu.RLock()
	defer c.mu.RUnlock()

	var projectsCopy []ProjectConfig
	if c.Projects != nil {
		projectsCopy = make([]ProjectConfig, len(c.Projects))
		copy(projectsCopy, c.Projects)
	}
	var autoQuotaProbeCopy *bool
	if c.AGYPolicy.AutoQuotaProbe != nil {
		v := *c.AGYPolicy.AutoQuotaProbe
		autoQuotaProbeCopy = &v
	}
	var quotaProbeJitterCopy *int
	if c.AGYPolicy.QuotaProbeJitterSeconds != nil {
		v := *c.AGYPolicy.QuotaProbeJitterSeconds
		quotaProbeJitterCopy = &v
	}
	var enableTerminalBrokerCopy *bool
	if c.EnableTerminalBroker != nil {
		v := *c.EnableTerminalBroker
		enableTerminalBrokerCopy = &v
	}
	return &NodeConfig{
		HubURL:              c.HubURL,
		NodeID:              c.NodeID,
		NodeName:            c.NodeName,
		PrivateKeyPath:      c.PrivateKeyPath,
		HubPublicKey:        c.HubPublicKey,
		Projects:            projectsCopy,
		MaxParallelSessions: c.MaxParallelSessions,
		ProxyMode:           c.ProxyMode,
		DisableSelfRestart:  c.DisableSelfRestart,
		AGYPolicy: AGYPolicyConfig{
			AutoQuotaProbe:            autoQuotaProbeCopy,
			QuotaProbeIntervalMinutes: c.AGYPolicy.QuotaProbeIntervalMinutes,
			QuotaProbeJitterSeconds:   quotaProbeJitterCopy,
			MaxConcurrentActiveSlots:  c.AGYPolicy.MaxConcurrentActiveSlots,
		},
		EnableTerminalBroker: enableTerminalBrokerCopy,
	}
}

// GetProjects returns a defensive copy of the configured projects allowlist.
func (c *NodeConfig) GetProjects() []ProjectConfig {
	if c == nil {
		return nil
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	if len(c.Projects) == 0 {
		return nil
	}
	out := make([]ProjectConfig, len(c.Projects))
	copy(out, c.Projects)
	return out
}

// SetProjects validates, cleans, and atomically replaces the configured projects allowlist.
func (c *NodeConfig) SetProjects(projects []ProjectConfig) error {
	if c == nil {
		return fmt.Errorf("%w: nil config", ErrInvalidConfig)
	}
	cleaned, err := cleanAndValidateProjects(projects)
	if err != nil {
		return err
	}
	c.mu.Lock()
	c.Projects = cleaned
	c.mu.Unlock()
	return nil
}

// ApplyDefaults populates missing default values on cfg.
func (c *NodeConfig) ApplyDefaults() {
	if c == nil {
		return
	}
	c.mu.Lock()
	defer c.mu.Unlock()
	c.HubURL = strings.TrimRight(strings.TrimSpace(c.HubURL), "/")
	c.NodeID = strings.TrimSpace(c.NodeID)
	c.NodeName = strings.TrimSpace(c.NodeName)
	c.HubPublicKey = strings.TrimSpace(c.HubPublicKey)
	if c.PrivateKeyPath != "" {
		c.PrivateKeyPath = ExpandTilde(strings.TrimSpace(c.PrivateKeyPath))
	}
	if c.MaxParallelSessions <= 0 {
		c.MaxParallelSessions = DefaultMaxParallelSessions
	}
	c.ProxyMode = strings.ToLower(strings.TrimSpace(c.ProxyMode))
	if c.ProxyMode == "" {
		c.ProxyMode = ProxyModeAuto
	}
	c.applyAGYPolicyDefaultsLocked()
	if c.EnableTerminalBroker == nil {
		v := true
		c.EnableTerminalBroker = &v
	}
}

func (c *NodeConfig) applyAGYPolicyDefaultsLocked() {
	if c.AGYPolicy.AutoQuotaProbe == nil {
		v := true
		c.AGYPolicy.AutoQuotaProbe = &v
	}
	if c.AGYPolicy.QuotaProbeIntervalMinutes <= 0 {
		c.AGYPolicy.QuotaProbeIntervalMinutes = DefaultQuotaProbeIntervalMinutes
	}
	if c.AGYPolicy.QuotaProbeJitterSeconds == nil {
		v := DefaultQuotaProbeJitterSeconds
		c.AGYPolicy.QuotaProbeJitterSeconds = &v
	}
	if c.AGYPolicy.MaxConcurrentActiveSlots <= 0 {
		c.AGYPolicy.MaxConcurrentActiveSlots = DefaultMaxConcurrentActiveSlots
	}
}

// HasExplicitAGYPolicy reports whether AGY policy fields were explicitly configured.
func (c *NodeConfig) HasExplicitAGYPolicy() bool {
	if c == nil {
		return false
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	return c.AGYPolicy.AutoQuotaProbe != nil
}

// GetAGYPolicy returns the effective AGY quota and concurrency policy snapshot.
func (c *NodeConfig) GetAGYPolicy() protocol.AGYPolicySummary {
	if c == nil {
		return defaultAGYPolicySummary()
	}
	c.mu.RLock()
	defer c.mu.RUnlock()

	if c.AGYPolicy.AutoQuotaProbe == nil &&
		c.AGYPolicy.QuotaProbeIntervalMinutes <= 0 &&
		c.AGYPolicy.QuotaProbeJitterSeconds == nil &&
		c.AGYPolicy.MaxConcurrentActiveSlots <= 0 {
		return defaultAGYPolicySummary()
	}

	autoProbe := true
	if c.AGYPolicy.AutoQuotaProbe != nil {
		autoProbe = *c.AGYPolicy.AutoQuotaProbe
	}
	interval := c.AGYPolicy.QuotaProbeIntervalMinutes
	if interval <= 0 {
		interval = DefaultQuotaProbeIntervalMinutes
	}
	jitter := DefaultQuotaProbeJitterSeconds
	if c.AGYPolicy.QuotaProbeJitterSeconds != nil && *c.AGYPolicy.QuotaProbeJitterSeconds >= 0 {
		jitter = *c.AGYPolicy.QuotaProbeJitterSeconds
	}
	maxActive := c.AGYPolicy.MaxConcurrentActiveSlots
	if maxActive <= 0 {
		maxActive = DefaultMaxConcurrentActiveSlots
	}
	return protocol.AGYPolicySummary{
		AutoQuotaProbe:            autoProbe,
		QuotaProbeIntervalMinutes: interval,
		QuotaProbeJitterSeconds:   jitter,
		MaxConcurrentActiveSlots:  maxActive,
	}
}

func defaultAGYPolicySummary() protocol.AGYPolicySummary {
	return protocol.AGYPolicySummary{
		AutoQuotaProbe:            true,
		QuotaProbeIntervalMinutes: DefaultQuotaProbeIntervalMinutes,
		QuotaProbeJitterSeconds:   DefaultQuotaProbeJitterSeconds,
		MaxConcurrentActiveSlots:  DefaultMaxConcurrentActiveSlots,
	}
}

// SetAGYPolicy validates and atomically updates AGY policy settings.
func (c *NodeConfig) SetAGYPolicy(args protocol.AGYSetPolicyArgs) error {
	if c == nil {
		return fmt.Errorf("%w: nil config", ErrInvalidConfig)
	}
	if args.QuotaProbeIntervalMinutes != nil && (*args.QuotaProbeIntervalMinutes < 1 || *args.QuotaProbeIntervalMinutes > 1440) {
		return fmt.Errorf("%w: quota_probe_interval_minutes must be between 1 and 1440", ErrInvalidConfig)
	}
	if args.QuotaProbeJitterSeconds != nil && (*args.QuotaProbeJitterSeconds < 0 || *args.QuotaProbeJitterSeconds > 120) {
		return fmt.Errorf("%w: quota_probe_jitter_seconds must be between 0 and 120", ErrInvalidConfig)
	}
	if args.MaxConcurrentActiveSlots != nil && (*args.MaxConcurrentActiveSlots < 1 || *args.MaxConcurrentActiveSlots > 10) {
		return fmt.Errorf("%w: max_concurrent_active_slots must be between 1 and 10", ErrInvalidConfig)
	}

	c.mu.Lock()
	defer c.mu.Unlock()
	c.applyAGYPolicyDefaultsLocked()
	if args.AutoQuotaProbe != nil {
		v := *args.AutoQuotaProbe
		c.AGYPolicy.AutoQuotaProbe = &v
	}
	if args.QuotaProbeIntervalMinutes != nil {
		c.AGYPolicy.QuotaProbeIntervalMinutes = *args.QuotaProbeIntervalMinutes
	}
	if args.QuotaProbeJitterSeconds != nil {
		v := *args.QuotaProbeJitterSeconds
		c.AGYPolicy.QuotaProbeJitterSeconds = &v
	}
	if args.MaxConcurrentActiveSlots != nil {
		c.AGYPolicy.MaxConcurrentActiveSlots = *args.MaxConcurrentActiveSlots
	}
	return nil
}

// TerminalBrokerEnabled reports whether the node terminal broker is enabled.
func (c *NodeConfig) TerminalBrokerEnabled() bool {
	if c == nil {
		return true
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	if c.EnableTerminalBroker == nil {
		return true
	}
	return *c.EnableTerminalBroker
}

// Validate checks static invariants of NodeConfig.
func (c *NodeConfig) Validate() error {
	if c == nil {
		return fmt.Errorf("%w: nil config", ErrInvalidConfig)
	}
	c.mu.RLock()
	proxyMode := c.ProxyMode
	agyPolicy := c.AGYPolicy
	projects := make([]ProjectConfig, len(c.Projects))
	copy(projects, c.Projects)
	c.mu.RUnlock()

	switch proxyMode {
	case ProxyModeAuto, ProxyModeDirect, ProxyModeSystem:
	default:
		return fmt.Errorf("%w: unsupported proxy_mode %q (expected auto, direct, or system)", ErrInvalidConfig, proxyMode)
	}
	if agyPolicy.QuotaProbeIntervalMinutes < 0 || agyPolicy.QuotaProbeIntervalMinutes > 1440 {
		return fmt.Errorf("%w: quota_probe_interval_minutes %d out of range [0..1440]", ErrInvalidConfig, agyPolicy.QuotaProbeIntervalMinutes)
	}
	if agyPolicy.QuotaProbeJitterSeconds != nil && (*agyPolicy.QuotaProbeJitterSeconds < 0 || *agyPolicy.QuotaProbeJitterSeconds > 120) {
		return fmt.Errorf("%w: quota_probe_jitter_seconds %d out of range [0..120]", ErrInvalidConfig, *agyPolicy.QuotaProbeJitterSeconds)
	}
	if agyPolicy.MaxConcurrentActiveSlots < 0 || agyPolicy.MaxConcurrentActiveSlots > 10 {
		return fmt.Errorf("%w: max_concurrent_active_slots %d out of range [0..10]", ErrInvalidConfig, agyPolicy.MaxConcurrentActiveSlots)
	}
	_, err := cleanAndValidateProjects(projects)
	return err
}

func cleanAndValidateProjects(projects []ProjectConfig) ([]ProjectConfig, error) {
	if len(projects) == 0 {
		return nil, nil
	}
	cleaned := make([]ProjectConfig, 0, len(projects))
	seen := make(map[string]struct{}, len(projects))
	for _, p := range projects {
		name := strings.TrimSpace(p.Name)
		if name == "" {
			return nil, fmt.Errorf("%w: project name must not be empty", ErrInvalidConfig)
		}
		if strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
			return nil, fmt.Errorf("%w: invalid project name %q", ErrInvalidConfig, p.Name)
		}
		path := strings.TrimSpace(p.Path)
		if path == "" {
			return nil, fmt.Errorf("%w: project %q path must not be empty", ErrInvalidConfig, p.Name)
		}
		if _, exists := seen[name]; exists {
			return nil, fmt.Errorf("%w: duplicate project %q", ErrInvalidConfig, name)
		}
		seen[name] = struct{}{}
		cleaned = append(cleaned, ProjectConfig{
			Name: name,
			Path: path,
		})
	}
	return cleaned, nil
}

// ResolveProject checks whether name is in the configured project allowlist
// and returns its cleaned absolute path.
func (c *NodeConfig) ResolveProject(name string) (string, error) {
	if c == nil {
		return "", fmt.Errorf("%w: nil config", ErrProjectNotAllowed)
	}
	cleanName := strings.TrimSpace(name)
	if cleanName == "" || cleanName == "." || cleanName == ".." || strings.ContainsAny(cleanName, `/\`) {
		return "", fmt.Errorf("%w: %q", ErrProjectNotAllowed, name)
	}
	c.mu.RLock()
	var matchedPath string
	var found bool
	for _, p := range c.Projects {
		if strings.TrimSpace(p.Name) == cleanName {
			matchedPath = strings.TrimSpace(p.Path)
			found = true
			break
		}
	}
	c.mu.RUnlock()

	if !found {
		return "", fmt.Errorf("%w: %q", ErrProjectNotAllowed, name)
	}
	if matchedPath == "" {
		return "", fmt.Errorf("%w: project %q has empty path", ErrInvalidConfig, cleanName)
	}
	expanded := ExpandTilde(matchedPath)
	abs, err := filepath.Abs(filepath.Clean(expanded))
	if err != nil {
		return "", fmt.Errorf("resolve project %q path: %w", cleanName, err)
	}
	return abs, nil
}

// ProjectNames returns the configured allowlisted project names in order.
func (c *NodeConfig) ProjectNames() []string {
	if c == nil {
		return nil
	}
	c.mu.RLock()
	defer c.mu.RUnlock()
	if len(c.Projects) == 0 {
		return nil
	}
	names := make([]string, 0, len(c.Projects))
	for _, p := range c.Projects {
		if name := strings.TrimSpace(p.Name); name != "" {
			names = append(names, name)
		}
	}
	return names
}

// ExpandTilde expands a leading "~", "~/", or "~\" to the current user's home directory.
func ExpandTilde(p string) string {
	if p == "~" || strings.HasPrefix(p, "~/") || strings.HasPrefix(p, `~\`) {
		if home, err := os.UserHomeDir(); err == nil && home != "" {
			if p == "~" {
				return home
			}
			return filepath.Join(home, p[2:])
		}
	}
	return p
}
