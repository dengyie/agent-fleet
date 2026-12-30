package agents

import (
	"context"
	"fmt"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestClaudeModeAndEffortArgs(t *testing.T) {
	modeCases := []struct {
		mode string
		want []string
	}{
		{"plan", []string{"--permission-mode", "plan"}},
		{"read-only", []string{"--permission-mode", "plan"}},
		{"readonly", []string{"--permission-mode", "plan"}},
		{"full-access", []string{"--permission-mode", "bypassPermissions"}},
		{"yolo", []string{"--permission-mode", "bypassPermissions"}},
		{"accept-edits", []string{"--permission-mode", "acceptEdits"}},
		{"unknown", nil},
	}
	for _, tc := range modeCases {
		got := claudeModeArgs(tc.mode)
		if !reflect.DeepEqual(got, tc.want) {
			t.Fatalf("claudeModeArgs(%q) = %v, want %v", tc.mode, got, tc.want)
		}
	}

	effortCases := []struct {
		effort string
		want   []string
	}{
		{"low", []string{"--effort", "low"}},
		{"medium", []string{"--effort", "medium"}},
		{"high", []string{"--effort", "high"}},
		{"max", []string{"--effort", "max"}},
		{"xhigh", []string{"--effort", "max"}},
		{"", nil},
	}
	for _, tc := range effortCases {
		got := claudeEffortArgs(tc.effort)
		if !reflect.DeepEqual(got, tc.want) {
			t.Fatalf("claudeEffortArgs(%q) = %v, want %v", tc.effort, got, tc.want)
		}
	}
}

func TestCodexEffortArgsAndZCodeStreamStdin(t *testing.T) {
	cases := []struct {
		effort string
		want   []string
	}{
		{"minimal", []string{"-c", `model_reasoning_effort="minimal"`}},
		{"low", []string{"-c", `model_reasoning_effort="low"`}},
		{"medium", []string{"-c", `model_reasoning_effort="medium"`}},
		{"high", []string{"-c", `model_reasoning_effort="high"`}},
		{"xhigh", []string{"-c", `model_reasoning_effort="xhigh"`}},
		{"max", nil},
	}
	for _, tc := range cases {
		got := codexEffortArgs(tc.effort)
		if !reflect.DeepEqual(got, tc.want) {
			t.Fatalf("codexEffortArgs(%q) = %v, want %v", tc.effort, got, tc.want)
		}
	}

	opts := RunOptions{
		Engine:                     protocol.EngineZCode,
		EnableBidirectionalControl: true,
	}
	if opts.shouldEnableStreamStdin() {
		t.Fatal("expected ZCode shouldEnableStreamStdin() to return false")
	}
}

func TestHelperProcessTreeWave2(t *testing.T) {
	role := os.Getenv("AGF_TEST_PROCTREE_ROLE")
	hbPath := os.Getenv("AGF_TEST_PROCTREE_HEARTBEAT")
	if role == "" {
		return
	}
	if role == "child" {
		for {
			f, err := os.OpenFile(hbPath, os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o600)
			if err == nil {
				_, _ = f.WriteString("tick\n")
				_ = f.Close()
			}
			time.Sleep(80 * time.Millisecond)
		}
	}
	if role == "parent" {
		cmd := exec.Command(os.Args[0], "-test.run=^TestHelperProcessTreeWave2$")
		cmd.Env = append(os.Environ(), "AGF_TEST_PROCTREE_ROLE=child", "AGF_TEST_PROCTREE_HEARTBEAT="+hbPath)
		if err := cmd.Start(); err != nil {
			fmt.Fprintf(os.Stderr, "start child: %v\n", err)
			os.Exit(2)
		}
		deadline := time.Now().Add(3 * time.Second)
		for time.Now().Before(deadline) {
			if info, err := os.Stat(hbPath); err == nil && info.Size() > 0 {
				break
			}
			time.Sleep(25 * time.Millisecond)
		}
		fmt.Printf("READY:%d\n", cmd.Process.Pid)
		time.Sleep(30 * time.Second)
	}
}

func TestStreamCLINoDescendantLeakOnCancel(t *testing.T) {
	hbPath := filepath.Join(t.TempDir(), "heartbeat.log")
	exe, err := os.Executable()
	if err != nil {
		t.Fatalf("os.Executable: %v", err)
	}

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var childPID int
	t.Cleanup(func() {
		if childPID > 0 {
			if p, err := os.FindProcess(childPID); err == nil {
				_ = p.Kill()
			}
		}
	})

	env := []string{
		"AGF_TEST_PROCTREE_ROLE=parent",
		"AGF_TEST_PROCTREE_HEARTBEAT=" + hbPath,
	}
	readyCh := make(chan int, 1)
	done := make(chan error, 1)
	go func() {
		_, runErr := streamCLIWithLiveStdinInput(
			ctx,
			exe,
			[]string{"-test.run=^TestHelperProcessTreeWave2$"},
			"",
			env,
			false,
			nil,
			false,
			nil,
			func(line []byte, _ io.Writer) {
				txt := strings.TrimSpace(string(line))
				if strings.HasPrefix(txt, "READY:") {
					var pid int
					_, _ = fmt.Sscanf(txt, "READY:%d", &pid)
					select {
					case readyCh <- pid:
					default:
					}
				}
			},
		)
		done <- runErr
	}()

	select {
	case childPID = <-readyCh:
	case <-time.After(5 * time.Second):
		cancel()
		t.Fatal("timed out waiting for grandchild READY signal")
	}

	cancel()
	select {
	case <-done:
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for streamCLIWithLiveStdinInput to exit on cancel")
	}

	time.Sleep(350 * time.Millisecond)
	st1, err := os.Stat(hbPath)
	if err != nil {
		t.Fatalf("stat heartbeat 1: %v", err)
	}
	time.Sleep(500 * time.Millisecond)
	st2, err := os.Stat(hbPath)
	if err != nil {
		t.Fatalf("stat heartbeat 2: %v", err)
	}
	if st2.Size() != st1.Size() {
		t.Fatalf("grandchild kept writing after context cancel: size grew %d -> %d", st1.Size(), st2.Size())
	}
}
