package cli

import (
	"context"
	"errors"
	"fmt"
	"io"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// RunNodeInit generates an Ed25519 keypair, enrolls the node with the Hub,
// writes node.yaml and node.key, and runs diagnostic checks via RunDoctor.
func RunNodeInit(
	ctx context.Context,
	hubURL string,
	token string,
	nodeName string,
	configPath string,
	projects []config.ProjectConfig,
) error {
	hubURL = strings.TrimRight(strings.TrimSpace(hubURL), "/")
	token = strings.TrimSpace(token)
	nodeName = strings.TrimSpace(nodeName)
	if hubURL == "" {
		return errors.New("--hub is required")
	}
	if token == "" {
		return errors.New("--token is required")
	}
	if nodeName == "" {
		host, err := os.Hostname()
		if err != nil || strings.TrimSpace(host) == "" {
			nodeName = "agf-node"
		} else {
			nodeName = host
		}
	}
	if strings.TrimSpace(configPath) == "" {
		configPath = config.DefaultConfigPath()
	}

	normalizedProjects, projectNames, err := normalizeProjects(projects)
	if err != nil {
		return err
	}

	pub, priv, err := protocol.GenerateKeyPair()
	if err != nil {
		return fmt.Errorf("generate ed25519 keypair: %w", err)
	}

	enrollReq := protocol.EnrollRequest{
		Token:     token,
		NodeName:  nodeName,
		PublicKey: protocol.EncodePublicKey(pub),
		OS:        runtime.GOOS,
		Arch:      runtime.GOARCH,
		Projects:  projectNames,
	}

	tr := daemon.NewTransport(config.ProxyModeAuto)
	var enrollResp protocol.EnrollResponse
	if _, err := tr.DoJSON(ctx, http.MethodPost, hubURL+"/api/v1/nodes/enroll", enrollReq, &enrollResp, nil); err != nil {
		return fmt.Errorf("enroll node with hub: %w", err)
	}
	if enrollResp.NodeID == "" || enrollResp.HubPublicKey == "" {
		return errors.New("hub enroll response missing node_id or hub_public_key")
	}
	if _, err := protocol.DecodePublicKey(enrollResp.HubPublicKey); err != nil {
		return fmt.Errorf("hub returned invalid hub_public_key: %w", err)
	}

	keyPath := filepath.Join(filepath.Dir(configPath), "node.key")
	if err := protocol.SavePrivateKey(keyPath, priv); err != nil {
		return fmt.Errorf("save private key: %w", err)
	}

	finalName := strings.TrimSpace(enrollResp.NodeName)
	if finalName == "" {
		finalName = nodeName
	}

	cfg := &config.NodeConfig{
		HubURL:              hubURL,
		NodeID:              enrollResp.NodeID,
		NodeName:            finalName,
		PrivateKeyPath:      keyPath,
		HubPublicKey:        enrollResp.HubPublicKey,
		Projects:            normalizedProjects,
		MaxParallelSessions: config.DefaultMaxParallelSessions,
		ProxyMode:           config.ProxyModeAuto,
	}
	if err := config.Save(configPath, cfg); err != nil {
		return fmt.Errorf("save node config: %w", err)
	}

	fmt.Fprintf(os.Stdout, "Enrolled node %s (%s)\nConfig: %s\nKey:    %s\n\n", cfg.NodeName, cfg.NodeID, configPath, keyPath)
	return RunDoctor(ctx, configPath, os.Stdout)
}

// RunDoctor validates local node config, keys, allowlisted projects, engine binaries, and Hub reachability.
func RunDoctor(ctx context.Context, configPath string, out io.Writer) error {
	if strings.TrimSpace(configPath) == "" {
		configPath = config.DefaultConfigPath()
	}

	var failures []string
	recordFail := func(msg string) {
		failures = append(failures, msg)
		fmt.Fprintf(out, "[FAIL] %s\n", msg)
	}
	recordOK := func(msg string) {
		fmt.Fprintf(out, "[OK]   %s\n", msg)
	}

	cfg, err := config.Load(configPath)
	if err != nil {
		recordFail(fmt.Sprintf("config %s: %v", configPath, err))
		return fmt.Errorf("doctor failed: %s", strings.Join(failures, "; "))
	}
	recordOK(fmt.Sprintf("config loaded (%s)", configPath))

	if cfg.NodeID == "" {
		recordFail("node_id is empty")
	} else {
		recordOK(fmt.Sprintf("node identity: %s (%s)", cfg.NodeName, cfg.NodeID))
	}

	if _, err := protocol.LoadPrivateKey(cfg.PrivateKeyPath); err != nil {
		recordFail(fmt.Sprintf("private key %s: %v", cfg.PrivateKeyPath, err))
	} else {
		recordOK(fmt.Sprintf("private key readable (%s)", cfg.PrivateKeyPath))
	}

	if _, err := protocol.DecodePublicKey(cfg.HubPublicKey); err != nil {
		recordFail(fmt.Sprintf("hub_public_key invalid: %v", err))
	} else {
		recordOK("hub_public_key valid")
	}

	for _, p := range cfg.Projects {
		resolved, err := cfg.ResolveProject(p.Name)
		if err != nil {
			recordFail(fmt.Sprintf("project %q: %v", p.Name, err))
			continue
		}
		info, err := os.Stat(resolved)
		if err != nil || !info.IsDir() {
			recordFail(fmt.Sprintf("project %q path missing or not a directory: %s", p.Name, resolved))
			continue
		}
		recordOK(fmt.Sprintf("project %q => %s", p.Name, resolved))
	}

	tel := daemon.CollectTelemetry(ctx, cfg, "doctor", time.Now().UTC())
	engines := make([]string, 0, len(tel.Engines))
	for eng := range tel.Engines {
		engines = append(engines, string(eng))
	}
	sort.Strings(engines)
	for _, eng := range engines {
		available := tel.Engines[protocol.Engine(eng)]
		fmt.Fprintf(out, "[INFO] engine %-12s available=%v\n", eng, available)
	}

	if cfg.HubURL == "" {
		recordFail("hub_url is empty")
	} else {
		tr := daemon.NewTransport(cfg.ProxyMode)
		checkCtx, cancel := context.WithTimeout(ctx, 10*time.Second)
		var me authMeResponse
		_, err := tr.DoJSON(checkCtx, http.MethodGet, cfg.HubURL+"/api/v1/auth/me", nil, &me, nil)
		cancel()
		if err != nil {
			recordFail(fmt.Sprintf("hub reachability (%s): %v", cfg.HubURL, err))
		} else {
			recordOK(fmt.Sprintf("hub reachable (%s via %s)", cfg.HubURL, tr.EffectiveMode()))
		}
	}

	if len(failures) > 0 {
		return fmt.Errorf("doctor detected %d issue(s): %s", len(failures), strings.Join(failures, "; "))
	}
	return nil
}

// ParseProjectFlag parses "name=path" or "path" into a ProjectConfig.
func ParseProjectFlag(raw string) (config.ProjectConfig, error) {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return config.ProjectConfig{}, errors.New("project flag must not be empty")
	}
	var name, path string
	if idx := strings.IndexByte(raw, '='); idx >= 0 {
		name = strings.TrimSpace(raw[:idx])
		path = strings.TrimSpace(raw[idx+1:])
	} else {
		path = raw
	}
	if path == "" {
		return config.ProjectConfig{}, fmt.Errorf("project %q has empty path", raw)
	}
	abs, err := filepath.Abs(filepath.Clean(path))
	if err != nil {
		return config.ProjectConfig{}, fmt.Errorf("resolve project path %q: %w", path, err)
	}
	if name == "" {
		name = filepath.Base(abs)
	}
	return config.ProjectConfig{Name: name, Path: abs}, nil
}

func normalizeProjects(in []config.ProjectConfig) ([]config.ProjectConfig, []string, error) {
	if len(in) == 0 {
		return nil, nil, nil
	}
	out := make([]config.ProjectConfig, 0, len(in))
	names := make([]string, 0, len(in))
	seen := make(map[string]struct{}, len(in))
	for _, p := range in {
		name := strings.TrimSpace(p.Name)
		path := strings.TrimSpace(p.Path)
		if path == "" {
			return nil, nil, fmt.Errorf("project %q path must not be empty", p.Name)
		}
		abs, err := filepath.Abs(filepath.Clean(path))
		if err != nil {
			return nil, nil, fmt.Errorf("resolve project %q path: %w", p.Name, err)
		}
		if name == "" {
			name = filepath.Base(abs)
		}
		if _, dup := seen[name]; dup {
			return nil, nil, fmt.Errorf("duplicate project name %q", name)
		}
		seen[name] = struct{}{}
		out = append(out, config.ProjectConfig{Name: name, Path: abs})
		names = append(names, name)
	}
	return out, names, nil
}
