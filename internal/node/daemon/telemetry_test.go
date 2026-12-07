package daemon

import (
	"context"
	"errors"
	"runtime"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCollectTelemetry(t *testing.T) {
	projDir := t.TempDir()
	cfg := &config.NodeConfig{
		HubURL:   "https://hub.example.com",
		NodeID:   "node-1",
		NodeName: "test-node",
		Projects: []config.ProjectConfig{
			{Name: "fleet", Path: projDir},
			{Name: "api", Path: projDir},
		},
	}

	startedAt := time.Now().Add(-5 * time.Second)
	tel := CollectTelemetry(context.Background(), cfg, "0.1.0-test", startedAt)

	if tel.OS != runtime.GOOS {
		t.Fatalf("OS = %q, want %q", tel.OS, runtime.GOOS)
	}
	if tel.Arch != runtime.GOARCH {
		t.Fatalf("Arch = %q, want %q", tel.Arch, runtime.GOARCH)
	}
	if tel.Hostname == "" {
		t.Fatalf("Hostname should not be empty")
	}
	if tel.CPUCores != runtime.NumCPU() || tel.CPUCores <= 0 {
		t.Fatalf("unexpected CPUCores = %d", tel.CPUCores)
	}
	if tel.AgentVersion != "0.1.0-test" {
		t.Fatalf("AgentVersion = %q, want %q", tel.AgentVersion, "0.1.0-test")
	}
	if tel.UptimeSeconds < 4 {
		t.Fatalf("UptimeSeconds = %d, expected >= 4", tel.UptimeSeconds)
	}
	if tel.CollectedAt.IsZero() {
		t.Fatalf("CollectedAt should not be zero")
	}
	if len(tel.Projects) != 2 || tel.Projects[0] != "fleet" || tel.Projects[1] != "api" {
		t.Fatalf("unexpected Projects = %v", tel.Projects)
	}
	if len(tel.Engines) != len(engineBinaries) {
		t.Fatalf("expected %d engine keys, got %d", len(engineBinaries), len(tel.Engines))
	}
	for eng := range engineBinaries {
		if _, ok := tel.Engines[eng]; !ok {
			t.Fatalf("missing engine key %q", eng)
		}
	}
	if tel.MemUsedBytes > tel.MemTotalBytes && tel.MemTotalBytes > 0 {
		t.Fatalf("MemUsedBytes (%d) > MemTotalBytes (%d)", tel.MemUsedBytes, tel.MemTotalBytes)
	}
	if tel.DiskUsedBytes > tel.DiskTotalBytes && tel.DiskTotalBytes > 0 {
		t.Fatalf("DiskUsedBytes (%d) > DiskTotalBytes (%d)", tel.DiskUsedBytes, tel.DiskTotalBytes)
	}
}

func TestProbeEnginesBooleansOnly(t *testing.T) {
	mockLookPath := func(name string) (string, error) {
		if name == "claude" || name == "codex" {
			return "/usr/local/bin/" + name, nil
		}
		return "", errors.New("not found")
	}

	got := probeEngines(context.Background(), mockLookPath)
	if !got[protocol.EngineClaudeCode] || !got[protocol.EngineCodex] {
		t.Fatalf("expected claude_code and codex to be true, got %+v", got)
	}
	for _, eng := range []protocol.Engine{protocol.EngineZCode, protocol.EngineAGY, protocol.EngineHermes, protocol.EnginePi} {
		if got[eng] {
			t.Fatalf("expected %s to be false, got true", eng)
		}
	}
}
