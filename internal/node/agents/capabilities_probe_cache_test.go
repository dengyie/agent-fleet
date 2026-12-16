package agents

import (
	"context"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func buildVersionProbeMockBinary(t *testing.T, outPath, version string) {
	t.Helper()
	srcDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte("module probecachemock\n\ngo 1.21\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	src := fmt.Sprintf(`package main

import (
	"fmt"
	"os"
)

func main() {
	for _, a := range os.Args[1:] {
		if a == "--version" {
			if cf := os.Getenv("AGF_TEST_PROBE_COUNTER_FILE"); cf != "" {
				f, err := os.OpenFile(cf, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
				if err == nil {
					_, _ = f.WriteString("1\n")
					_ = f.Close()
				}
			}
			if os.Getenv("AGF_TEST_PROBE_FAIL") == "1" {
				os.Exit(1)
			}
			fmt.Fprintln(os.Stdout, %q)
			return
		}
	}
}
`, version)
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	tmpOut := filepath.Join(srcDir, filepath.Base(outPath))
	cmd := exec.Command("go", "build", "-o", tmpOut, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build probe mock binary: %v\n%s", err, string(out))
	}
	_ = os.Remove(outPath)
	if err := os.Rename(tmpOut, outPath); err != nil {
		// Cross-device or fallback copy if needed.
		raw, rerr := os.ReadFile(tmpOut)
		if rerr != nil {
			t.Fatalf("read built binary: %v", rerr)
		}
		if werr := os.WriteFile(outPath, raw, 0o755); werr != nil {
			t.Fatalf("write binary %s: %v (rename err=%v)", outPath, werr, err)
		}
	}
}

func countLines(t *testing.T, path string) int {
	t.Helper()
	data, err := os.ReadFile(path)
	if err != nil {
		if os.IsNotExist(err) {
			return 0
		}
		t.Fatal(err)
	}
	trimmed := strings.TrimSpace(string(data))
	if trimmed == "" {
		return 0
	}
	return len(strings.Split(trimmed, "\n"))
}

func TestProbeEngineVersionFingerprintCache(t *testing.T) {
	binDir := t.TempDir()
	binName := "mock-agy"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(binDir, binName)
	counterFile := filepath.Join(t.TempDir(), "probe-count.txt")

	buildVersionProbeMockBinary(t, binPath, "1.5.31")
	t.Setenv("AGF_AGY_BIN", binPath)
	t.Setenv("AGF_TEST_PROBE_COUNTER_FILE", counterFile)

	// 1. First probe runs subprocess and caches version.
	installed, ver := ProbeEngineVersion(context.Background(), protocol.EngineAGY)
	if !installed || ver != "1.5.31" {
		t.Fatalf("first probe = (%v, %q), want (true, \"1.5.31\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 1 {
		t.Fatalf("after 1st probe counter = %d, want 1", got)
	}

	// 2. Second probe hits cache without spawning subprocess.
	installed, ver = ProbeEngineVersion(context.Background(), protocol.EngineAGY)
	if !installed || ver != "1.5.31" {
		t.Fatalf("second probe = (%v, %q), want (true, \"1.5.31\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 1 {
		t.Fatalf("after 2nd cached probe counter = %d, want 1", got)
	}

	// 3. Touching modtime invalidates cache and re-runs subprocess.
	info, err := os.Stat(binPath)
	if err != nil {
		t.Fatal(err)
	}
	bumpedTime := info.ModTime().Add(5 * time.Second)
	if err := os.Chtimes(binPath, bumpedTime, bumpedTime); err != nil {
		t.Fatal(err)
	}
	installed, ver = ProbeEngineVersion(context.Background(), protocol.EngineAGY)
	if !installed || ver != "1.5.31" {
		t.Fatalf("third probe after mtime bump = (%v, %q), want (true, \"1.5.31\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 2 {
		t.Fatalf("after mtime bump counter = %d, want 2", got)
	}

	// 4. Rebuilding with a new version string & size/mtime updates cached version.
	buildVersionProbeMockBinary(t, binPath, "1.5.32-updated")
	bumpedTime2 := bumpedTime.Add(10 * time.Second)
	if err := os.Chtimes(binPath, bumpedTime2, bumpedTime2); err != nil {
		t.Fatal(err)
	}
	installed, ver = ProbeEngineVersion(context.Background(), protocol.EngineAGY)
	if !installed || ver != "1.5.32-updated" {
		t.Fatalf("fourth probe after binary upgrade = (%v, %q), want (true, \"1.5.32-updated\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 3 {
		t.Fatalf("after binary upgrade counter = %d, want 3", got)
	}

	// 5. Subsequent probe hits cache for the updated binary.
	installed, ver = ProbeEngineVersion(context.Background(), protocol.EngineAGY)
	if !installed || ver != "1.5.32-updated" {
		t.Fatalf("fifth probe cached upgrade = (%v, %q), want (true, \"1.5.32-updated\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 3 {
		t.Fatalf("after cached upgraded probe counter = %d, want 3", got)
	}
}

func TestProbeEngineVersionDoesNotCacheEmptyFailuresAndConcurrencySafe(t *testing.T) {
	binDir := t.TempDir()
	binName := "mock-claude"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(binDir, binName)
	counterFile := filepath.Join(t.TempDir(), "fail-counter.txt")

	buildVersionProbeMockBinary(t, binPath, "2.0.1")
	t.Setenv("AGF_CLAUDE_BIN", binPath)
	t.Setenv("AGF_TEST_PROBE_COUNTER_FILE", counterFile)

	// 1. Transient failure with empty version must NOT be cached.
	t.Setenv("AGF_TEST_PROBE_FAIL", "1")
	installed, ver := ProbeEngineVersion(context.Background(), protocol.EngineClaudeCode)
	if !installed || ver != "" {
		t.Fatalf("failed probe = (%v, %q), want (true, \"\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 1 {
		t.Fatalf("after failed probe counter = %d, want 1", got)
	}

	// 2. Recovery on next probe (same unchanged binary) succeeds and populates cache.
	t.Setenv("AGF_TEST_PROBE_FAIL", "")
	installed, ver = ProbeEngineVersion(context.Background(), protocol.EngineClaudeCode)
	if !installed || ver != "2.0.1" {
		t.Fatalf("recovered probe = (%v, %q), want (true, \"2.0.1\")", installed, ver)
	}
	if got := countLines(t, counterFile); got != 2 {
		t.Fatalf("after recovery probe counter = %d, want 2", got)
	}

	// 3. Concurrent probes hit cache safely.
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			inst, v := ProbeEngineVersion(context.Background(), protocol.EngineClaudeCode)
			if !inst || v != "2.0.1" {
				t.Errorf("concurrent probe = (%v, %q), want (true, \"2.0.1\")", inst, v)
			}
		}()
	}
	wg.Wait()
	if got := countLines(t, counterFile); got != 2 {
		t.Fatalf("after concurrent cached probes counter = %d, want 2", got)
	}
}

func TestProbeEngineVersionTimeoutAndCacheKeyNormalization(t *testing.T) {
	if runtime.GOOS == "windows" {
		if got := engineProbeTimeout(); got != 5*time.Second {
			t.Fatalf("engineProbeTimeout() on windows = %s, want 5s", got)
		}
		k1 := versionProbeCacheKey(`C:\Users\Test\BIN\AGY.EXE`)
		k2 := versionProbeCacheKey(`c:\users\test\bin\agy.exe`)
		if k1 != k2 {
			t.Fatalf("expected case-insensitive cache key on windows: %q vs %q", k1, k2)
		}
	} else {
		if got := engineProbeTimeout(); got != 2*time.Second {
			t.Fatalf("engineProbeTimeout() on %s = %s, want 2s", runtime.GOOS, got)
		}
	}
}
