package sandbox

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"
)

func TestRunEnvPropagationAndDefaults(t *testing.T) {
	if DefaultTimeout <= 0 || DefaultMaxOutputBytes <= 0 {
		t.Fatalf("expected positive defaults, got timeout=%v maxBytes=%d", DefaultTimeout, DefaultMaxOutputBytes)
	}

	var cmd string
	var args []string
	if runtime.GOOS == "windows" {
		cmd = "cmd"
		args = []string{"/c", "echo %AGF_SANDBOX_ECHO_VAL%"}
	} else {
		cmd = "sh"
		args = []string{"-c", "printf '%s' \"$AGF_SANDBOX_ECHO_VAL\""}
	}

	res, err := Run(context.Background(), Options{
		WorkDir: t.TempDir(),
		Command: cmd,
		Args:    args,
		Env:     []string{"AGF_SANDBOX_ECHO_VAL=wave10-env-ok"},
	})
	if err != nil {
		t.Fatalf("Run env propagation: %v", err)
	}
	if res.ExitCode != 0 || !strings.Contains(res.Stdout, "wave10-env-ok") {
		t.Fatalf("expected stdout to contain propagated env value, exit=%d stdout=%q stderr=%q", res.ExitCode, res.Stdout, res.Stderr)
	}
}

func TestRunContextCancellationStopsProcess(t *testing.T) {
	workDir := t.TempDir()
	addrFile := filepath.Join(workDir, "cancel-grandchild.addr")

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	type out struct {
		res Result
		err error
	}
	ch := make(chan out, 1)
	go func() {
		r, e := Run(ctx, helperOpts(workDir, "sleep_tree", addrFile))
		ch <- out{res: r, err: e}
	}()

	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		if b, err := os.ReadFile(addrFile); err == nil && len(b) > 0 {
			break
		}
		time.Sleep(25 * time.Millisecond)
	}

	cancel()
	select {
	case got := <-ch:
		if got.err != nil && !errors.Is(got.err, context.Canceled) {
			t.Fatalf("Run after cancel returned unexpected err: %v", got.err)
		}
		if got.res.Duration > 6*time.Second {
			t.Fatalf("expected prompt termination after cancel, got %v", got.res.Duration)
		}
	case <-time.After(8 * time.Second):
		t.Fatal("sandbox Run did not exit promptly after context cancellation")
	}
}
