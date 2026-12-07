package sandbox

import (
	"context"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestHelperProcess(t *testing.T) {
	if os.Getenv("GO_WANT_HELPER_PROCESS") != "1" {
		return
	}

	args := helperArgs(os.Args)
	if len(args) == 0 {
		os.Exit(2)
	}

	switch args[0] {
	case "normal":
		fmt.Println("hello stdout sk-proj-abcdefghijklmnopqrstuvwxyz123456")
		fmt.Fprintln(os.Stderr, "hello stderr ghp_abcdefghijklmnopqrstuvwxyz123456")
		os.Exit(0)
	case "exit7":
		fmt.Fprintln(os.Stderr, "failing stderr")
		os.Exit(7)
	case "noisy":
		fmt.Print(strings.Repeat("A", 4096))
		fmt.Fprint(os.Stderr, strings.Repeat("B", 4096))
		os.Exit(0)
	case "sleep_tree":
		if len(args) < 2 {
			os.Exit(2)
		}
		addrFile := args[1]
		child := exec.Command(os.Args[0], "-test.run=TestHelperProcess", "--", "grandchild", addrFile)
		child.Env = append(os.Environ(), "GO_WANT_HELPER_PROCESS=1")
		child.Stdout = os.Stdout
		child.Stderr = os.Stderr
		if err := child.Start(); err != nil {
			os.Exit(3)
		}
		time.Sleep(30 * time.Second)
		os.Exit(0)
	case "grandchild":
		if len(args) < 2 {
			os.Exit(2)
		}
		ln, err := net.Listen("tcp", "127.0.0.1:0")
		if err != nil {
			os.Exit(4)
		}
		defer ln.Close()
		tmpFile := args[1] + ".tmp"
		if err := os.WriteFile(tmpFile, []byte(ln.Addr().String()), 0o600); err != nil {
			os.Exit(5)
		}
		if err := os.Rename(tmpFile, args[1]); err != nil {
			os.Exit(6)
		}
		time.Sleep(30 * time.Second)
		os.Exit(0)
	default:
		os.Exit(2)
	}
}

func helperArgs(osArgs []string) []string {
	for i, a := range osArgs {
		if a == "--" {
			return osArgs[i+1:]
		}
	}
	return nil
}

func helperOpts(workDir string, helperCmd ...string) Options {
	args := append([]string{"-test.run=TestHelperProcess", "--"}, helperCmd...)
	return Options{
		WorkDir: workDir,
		Command: os.Args[0],
		Args:    args,
		Env:     []string{"GO_WANT_HELPER_PROCESS=1"},
	}
}

func TestRunNormalAndRedact(t *testing.T) {
	opts := helperOpts(t.TempDir(), "normal")
	res, err := Run(context.Background(), opts)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if res.ExitCode != 0 {
		t.Fatalf("ExitCode = %d, want 0", res.ExitCode)
	}
	if res.TimedOut {
		t.Fatal("TimedOut = true, want false")
	}
	if res.Duration <= 0 {
		t.Fatalf("Duration = %v, want > 0", res.Duration)
	}
	if runtime.GOOS == "windows" && res.SandboxedWith != "job_object" {
		t.Fatalf("SandboxedWith = %q, want job_object", res.SandboxedWith)
	}
	if !strings.Contains(res.Stdout, "hello stdout [REDACTED]") {
		t.Fatalf("Stdout = %q, expected redacted secret", res.Stdout)
	}
	if strings.Contains(res.Stdout, "sk-proj-") {
		t.Fatalf("Stdout leaked secret: %q", res.Stdout)
	}
	if !strings.Contains(res.Stderr, "hello stderr [REDACTED]") {
		t.Fatalf("Stderr = %q, expected redacted secret", res.Stderr)
	}
	if strings.Contains(res.Stderr, "ghp_") {
		t.Fatalf("Stderr leaked secret: %q", res.Stderr)
	}
}

func TestRunNonZeroExitCode(t *testing.T) {
	res, err := Run(context.Background(), helperOpts(t.TempDir(), "exit7"))
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if res.ExitCode != 7 {
		t.Fatalf("ExitCode = %d, want 7", res.ExitCode)
	}
	if !strings.Contains(res.Stderr, "failing stderr") {
		t.Fatalf("Stderr = %q, want failing stderr", res.Stderr)
	}
}

func TestRunMaxOutputBytes(t *testing.T) {
	opts := helperOpts(t.TempDir(), "noisy")
	opts.MaxOutputBytes = 256

	res, err := Run(context.Background(), opts)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if len(res.Stdout) != 256 {
		t.Fatalf("len(Stdout) = %d, want 256", len(res.Stdout))
	}
	if len(res.Stderr) != 256 {
		t.Fatalf("len(Stderr) = %d, want 256", len(res.Stderr))
	}
}

func TestRunTimeoutAndTreeCleanup(t *testing.T) {
	workDir := t.TempDir()
	addrFile := filepath.Join(workDir, "grandchild.addr")

	opts := helperOpts(workDir, "sleep_tree", addrFile)
	opts.Timeout = 2 * time.Second

	type runOut struct {
		res Result
		err error
	}
	ch := make(chan runOut, 1)
	go func() {
		res, err := Run(context.Background(), opts)
		ch <- runOut{res: res, err: err}
	}()

	var addr string
	deadline := time.Now().Add(1500 * time.Millisecond)
	for time.Now().Before(deadline) {
		if b, readErr := os.ReadFile(addrFile); readErr == nil && len(b) > 0 {
			addr = strings.TrimSpace(string(b))
			break
		}
		time.Sleep(25 * time.Millisecond)
	}
	if addr == "" {
		t.Fatal("grandchild process did not start listening before timeout")
	}

	out := <-ch
	if out.err != nil {
		t.Fatalf("Run() error = %v", out.err)
	}
	if !out.res.TimedOut {
		t.Fatal("TimedOut = false, want true")
	}
	if out.res.Duration > 6*time.Second {
		t.Fatalf("Duration = %v, expected prompt timeout cleanup", out.res.Duration)
	}

	conn, dialErr := net.DialTimeout("tcp", addr, 200*time.Millisecond)
	if dialErr == nil {
		_ = conn.Close()
		t.Fatalf("grandchild TCP listener %s still alive after sandbox timeout", addr)
	}
}

func TestRunValidation(t *testing.T) {
	validDir := t.TempDir()
	filePath := filepath.Join(validDir, "not-a-dir.txt")
	if err := os.WriteFile(filePath, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}

	cases := []struct {
		name string
		opts Options
	}{
		{name: "empty command", opts: Options{WorkDir: validDir}},
		{name: "empty workdir", opts: Options{Command: os.Args[0]}},
		{name: "missing workdir", opts: Options{Command: os.Args[0], WorkDir: filepath.Join(validDir, "missing")}},
		{name: "file as workdir", opts: Options{Command: os.Args[0], WorkDir: filePath}},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if _, err := Run(context.Background(), tc.opts); err == nil {
				t.Fatalf("Run(%s) expected error, got nil", tc.name)
			}
		})
	}
}

func TestRunOnChunkStreamingAndRedaction(t *testing.T) {
	opts := helperOpts(t.TempDir(), "normal")
	var mu sync.Mutex
	var chunks []string
	var streams []string
	opts.OnChunk = func(stream, text string) {
		mu.Lock()
		defer mu.Unlock()
		streams = append(streams, stream)
		chunks = append(chunks, text)
	}

	res, err := Run(context.Background(), opts)
	if err != nil {
		t.Fatalf("Run() error = %v", err)
	}
	if res.ExitCode != 0 {
		t.Fatalf("ExitCode = %d, want 0", res.ExitCode)
	}

	mu.Lock()
	defer mu.Unlock()
	joined := strings.Join(chunks, "")
	if !strings.Contains(joined, "hello stdout [REDACTED]") {
		t.Fatalf("expected redacted stdout chunk, got %q", joined)
	}
	if !strings.Contains(joined, "hello stderr [REDACTED]") {
		t.Fatalf("expected redacted stderr chunk, got %q", joined)
	}
	if strings.Contains(joined, "sk-proj-") || strings.Contains(joined, "ghp_") {
		t.Fatalf("OnChunk leaked secret: %q", joined)
	}
	var sawOut, sawErr bool
	for _, s := range streams {
		if s == "stdout" {
			sawOut = true
		}
		if s == "stderr" {
			sawErr = true
		}
	}
	if !sawOut || !sawErr {
		t.Fatalf("expected both stdout and stderr streams, got %v", streams)
	}
}
