package config

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"

	"gopkg.in/yaml.v3"
)

const (
	DefaultMaxParallelSessions = 4
	ProxyModeAuto              = "auto"
	ProxyModeDirect            = "direct"
	ProxyModeSystem            = "system"
)

var (
	ErrProjectNotAllowed = errors.New("project not in allowlist")
	ErrInvalidConfig     = errors.New("invalid node config")
)

type ProjectConfig struct {
	Name string `yaml:"name" json:"name"`
	Path string `yaml:"path" json:"path"`
}

type NodeConfig struct {
	mu sync.RWMutex `yaml:"-" json:"-"`

	HubURL              string          `yaml:"hub_url" json:"hub_url"`
	NodeID              string          `yaml:"node_id" json:"node_id"`
	NodeName            string          `yaml:"node_name" json:"node_name"`
	PrivateKeyPath      string          `yaml:"private_key_path" json:"private_key_path"`
	HubPublicKey        string          `yaml:"hub_public_key" json:"hub_public_key"`
	Projects            []ProjectConfig `yaml:"projects,omitempty" json:"projects,omitempty"`
	MaxParallelSessions int             `yaml:"max_parallel_sessions" json:"max_parallel_sessions"`
	ProxyMode           string          `yaml:"proxy_mode" json:"proxy_mode"`
	DisableSelfRestart  bool            `yaml:"disable_self_restart,omitempty" json:"disable_self_restart,omitempty"`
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
}

// Validate checks static invariants of NodeConfig.
func (c *NodeConfig) Validate() error {
	if c == nil {
		return fmt.Errorf("%w: nil config", ErrInvalidConfig)
	}
	c.mu.RLock()
	proxyMode := c.ProxyMode
	projects := make([]ProjectConfig, len(c.Projects))
	copy(projects, c.Projects)
	c.mu.RUnlock()

	switch proxyMode {
	case ProxyModeAuto, ProxyModeDirect, ProxyModeSystem:
	default:
		return fmt.Errorf("%w: unsupported proxy_mode %q (expected auto, direct, or system)", ErrInvalidConfig, proxyMode)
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
