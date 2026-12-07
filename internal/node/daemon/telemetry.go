package daemon

import (
	"context"
	"os"
	"os/exec"
	"runtime"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

var engineBinaries = map[protocol.Engine]string{
	protocol.EngineClaudeCode: "claude",
	protocol.EngineCodex:      "codex",
	protocol.EngineZCode:      "zcode",
	protocol.EngineAGY:        "agy",
	protocol.EngineHermes:     "hermes",
	protocol.EnginePi:         "pi",
}

// CollectTelemetry gathers cross-platform host, engine, and project telemetry.
// Engine probes only report booleans and never expose filesystem paths.
func CollectTelemetry(ctx context.Context, cfg *config.NodeConfig, agentVersion string, startedAt time.Time) protocol.NodeTelemetry {
	hostname, _ := os.Hostname()
	if hostname == "" {
		hostname = "unknown"
	}

	var projects []string
	if cfg != nil {
		projects = make([]string, 0, len(cfg.Projects))
		for _, p := range cfg.Projects {
			if p.Name != "" {
				projects = append(projects, p.Name)
			}
		}
	} else {
		projects = []string{}
	}

	uptime := int64(time.Since(startedAt).Seconds())
	if uptime < 0 {
		uptime = 0
	}

	memTotal, memUsed := readMemoryStats()
	diskTotal, diskUsed := readDiskStats(pickDiskProbePath(cfg))

	engines := probeEngines(ctx, exec.LookPath)
	if ctx == nil || ctx.Err() == nil {
		for eng, avail := range agents.NewManager(cfg).AvailableEngines() {
			engines[eng] = avail
		}
	}

	probeBase := ctx
	if probeBase == nil {
		probeBase = context.Background()
	}
	probeCtx, cancel := context.WithTimeout(probeBase, 2*time.Second)
	defer cancel()
	ghStatus := ProbeGHAuthStatus(probeCtx)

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
		for _, p := range cfg.Projects {
			if p.Path != "" {
				if _, err := os.Stat(p.Path); err == nil {
					return p.Path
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
