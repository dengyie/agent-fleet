package daemon

import (
	"context"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	ghAuthCacheTTL  = 10 * time.Minute
	enginesCacheTTL = 5 * time.Minute
)

var engineBinaries = map[protocol.Engine]string{
	protocol.EngineClaudeCode: "claude",
	protocol.EngineCodex:      "codex",
	protocol.EngineZCode:      "zcode",
	protocol.EngineAGY:        "agy",
	protocol.EngineHermes:     "hermes",
	protocol.EnginePi:         "pi",
}

type telemetryProbeCache struct {
	mu sync.Mutex

	ghKey      string
	ghStatus   *protocol.GHAuthStatus
	ghCachedAt time.Time

	engKey      string
	engines     map[protocol.Engine]bool
	engCachedAt time.Time
}

var defaultTelemetryCache = &telemetryProbeCache{}

func ghCacheKey() string {
	return strings.Join([]string{
		os.Getenv("AGF_GH_BIN"),
		os.Getenv("AGF_TEST_HELPER_MODE"),
		os.Getenv("AGF_SERVICE_TEST_HELPER"),
		os.Getenv("PATH"),
	}, "\x00")
}

func enginesCacheKey() string {
	return strings.Join([]string{
		os.Getenv("PATH"),
		os.Getenv("AGF_CLAUDE_BIN"),
		os.Getenv("AGF_CODEX_BIN"),
		os.Getenv("AGF_ZCODE_BIN"),
		os.Getenv("AGF_AGY_BIN"),
		os.Getenv("AGF_HERMES_BIN"),
		os.Getenv("AGF_PI_BIN"),
		os.Getenv("AGF_ZCODE_BRIDGE_FILE"),
	}, "\x00")
}

func (c *telemetryProbeCache) getGHStatus(ctx context.Context) *protocol.GHAuthStatus {
	key := ghCacheKey()
	now := time.Now()

	c.mu.Lock()
	if c.ghStatus != nil && c.ghKey == key && now.Sub(c.ghCachedAt) < ghAuthCacheTTL {
		copyStatus := *c.ghStatus
		c.mu.Unlock()
		return &copyStatus
	}
	c.mu.Unlock()

	fresh := ProbeGHAuthStatus(ctx)
	if fresh == nil {
		return nil
	}

	c.mu.Lock()
	stored := *fresh
	c.ghKey = key
	c.ghStatus = &stored
	c.ghCachedAt = time.Now()
	c.mu.Unlock()

	copyStatus := *fresh
	return &copyStatus
}

func (c *telemetryProbeCache) getEngines(ctx context.Context, cfg *config.NodeConfig) map[protocol.Engine]bool {
	key := enginesCacheKey()
	now := time.Now()

	c.mu.Lock()
	if c.engines != nil && c.engKey == key && now.Sub(c.engCachedAt) < enginesCacheTTL {
		out := make(map[protocol.Engine]bool, len(c.engines))
		for k, v := range c.engines {
			out[k] = v
		}
		c.mu.Unlock()
		return out
	}
	c.mu.Unlock()

	engines := probeEngines(ctx, exec.LookPath)
	if ctx == nil || ctx.Err() == nil {
		for eng, avail := range agents.NewManager(cfg).AvailableEngines() {
			engines[eng] = avail
		}
	}

	c.mu.Lock()
	stored := make(map[protocol.Engine]bool, len(engines))
	for k, v := range engines {
		stored[k] = v
	}
	c.engKey = key
	c.engines = stored
	c.engCachedAt = time.Now()
	c.mu.Unlock()

	return engines
}

// CollectProjectRoots returns the resolved allowlisted project name/path pairs in order.
func CollectProjectRoots(cfg *config.NodeConfig) []protocol.ProjectRoot {
	if cfg == nil {
		return nil
	}
	projects := cfg.GetProjects()
	if len(projects) == 0 {
		return nil
	}
	roots := make([]protocol.ProjectRoot, 0, len(projects))
	for _, p := range projects {
		name := strings.TrimSpace(p.Name)
		if name == "" {
			continue
		}
		resolved, err := cfg.ResolveProject(name)
		if err != nil {
			rawPath := strings.TrimSpace(p.Path)
			if rawPath == "" {
				continue
			}
			resolved = filepath.Clean(config.ExpandTilde(rawPath))
		}
		roots = append(roots, protocol.ProjectRoot{
			Name: name,
			Path: resolved,
		})
	}
	return roots
}

// CollectTelemetry gathers cross-platform host, engine, and project telemetry.
// Engine probes only report booleans and never expose filesystem paths.
func CollectTelemetry(ctx context.Context, cfg *config.NodeConfig, agentVersion string, startedAt time.Time) protocol.NodeTelemetry {
	hostname, _ := os.Hostname()
	if hostname == "" {
		hostname = "unknown"
	}

	projects := cfg.ProjectNames()
	if projects == nil {
		projects = []string{}
	}
	projectRoots := CollectProjectRoots(cfg)

	uptime := int64(time.Since(startedAt).Seconds())
	if uptime < 0 {
		uptime = 0
	}

	memTotal, memUsed := readMemoryStats()
	diskTotal, diskUsed := readDiskStats(pickDiskProbePath(cfg))

	engines := defaultTelemetryCache.getEngines(ctx, cfg)

	probeBase := ctx
	if probeBase == nil {
		probeBase = context.Background()
	}
	probeCtx, cancel := context.WithTimeout(probeBase, 2*time.Second)
	defer cancel()
	ghStatus := defaultTelemetryCache.getGHStatus(probeCtx)

	return protocol.NodeTelemetry{
		OS:             runtime.GOOS,
		Arch:           runtime.GOARCH,
		Hostname:       hostname,
		CPUCores:       runtime.NumCPU(),
		MemTotalBytes:  memTotal,
		MemUsedBytes:   memUsed,
		DiskTotalBytes: diskTotal,
		DiskUsedBytes:  diskUsed,
		Engines:        engines,
		Projects:       projects,
		ProjectRoots:   projectRoots,
		AGYSlots:       agents.ListAGYSlots(),
		GHStatus:       ghStatus,
		AgentVersion:   agentVersion,
		UptimeSeconds:  uptime,
		CollectedAt:    time.Now().UTC(),
	}
}

func probeEngines(ctx context.Context, lookPath func(string) (string, error)) map[protocol.Engine]bool {
	engines := make(map[protocol.Engine]bool, len(engineBinaries))
	for engine, bin := range engineBinaries {
		if ctx != nil && ctx.Err() != nil {
			engines[engine] = false
			continue
		}
		_, err := lookPath(bin)
		engines[engine] = err == nil
	}
	return engines
}

func pickDiskProbePath(cfg *config.NodeConfig) string {
	if cfg != nil {
		for _, p := range cfg.GetProjects() {
			probePath := strings.TrimSpace(p.Path)
			if resolved, err := cfg.ResolveProject(p.Name); err == nil {
				probePath = resolved
			}
			if probePath != "" {
				if _, err := os.Stat(probePath); err == nil {
					return probePath
				}
			}
		}
	}
	if wd, err := os.Getwd(); err == nil && wd != "" {
		return wd
	}
	if runtime.GOOS == "windows" {
		if sysDrive := os.Getenv("SystemDrive"); sysDrive != "" {
			return sysDrive + `\`
		}
		return `C:\`
	}
	return "/"
}
