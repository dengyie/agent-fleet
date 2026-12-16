//go:build windows

package cli

import (
	"bufio"
	"bytes"
	"context"
	"errors"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"golang.org/x/sys/windows"
)

func buildInteractiveTestHelper(t *testing.T) string {
	t.Helper()
	srcDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte("module interactivehelper\n\ngo 1.21\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	src := `package main

import (
	"fmt"
	"os"
	"time"
)

func main() {
	mode := "exit0"
	if len(os.Args) > 1 {
		mode = os.Args[1]
	}
	switch mode {
	case "sleep":
		fmt.Fprintln(os.Stdout, "ready")
		_ = os.Stdout.Sync()
		time.Sleep(30 * time.Second)
	case "exit42":
		os.Exit(42)
	default:
		fmt.Fprintln(os.Stdout, "interactive-ok")
	}
}
`
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	binPath := filepath.Join(srcDir, "interactivehelper.exe")
	cmd := exec.Command("go", "build", "-o", binPath, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build interactive helper: %v\n%s", err, string(out))
	}
	return binPath
}

func TestJobObjectKillOnClose_Windows(t *testing.T) {
	helperBin := buildInteractiveTestHelper(t)

	pr, pw, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer pr.Close()

	cmd := exec.Command(helperBin, "sleep")
	cmd.Stdout = pw
	if err := cmd.Start(); err != nil {
		_ = pw.Close()
		t.Fatalf("start helper child: %v", err)
	}
	_ = pw.Close()

	readyCh := make(chan string, 1)
	go func() {
		sc := bufio.NewScanner(pr)
		if sc.Scan() {
			readyCh <- strings.TrimSpace(sc.Text())
			return
		}
		readyCh <- ""
	}()

	select {
	case line := <-readyCh:
		if line != "ready" {
			_ = cmd.Process.Kill()
			_ = cmd.Wait()
			t.Fatalf("expected helper child ready line, got %q", line)
		}
	case <-time.After(5 * time.Second):
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		t.Fatal("timed out waiting for helper child startup")
	}

	job, ok := assignProcessToKillOnCloseJob(cmd.Process.Pid)
	if !ok || job == 0 {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		t.Fatal("expected assignProcessToKillOnCloseJob to succeed")
	}

	waitCh := make(chan error, 1)
	go func() {
		waitCh <- cmd.Wait()
	}()

	if err := windows.CloseHandle(job); err != nil {
		_ = cmd.Process.Kill()
		<-waitCh
		t.Fatalf("CloseHandle(job): %v", err)
	}

	select {
	case <-waitCh:
		// Child exited immediately upon Job Object handle close.
	case <-time.After(5 * time.Second):
		_ = cmd.Process.Kill()
		<-waitCh
		t.Fatal("child process did not exit promptly after closing kill-on-close Job Object")
	}
}

func TestRunInteractiveCommandContextCancel_Windows(t *testing.T) {
	helperBin := buildInteractiveTestHelper(t)

	pr, pw := io.Pipe()
	defer pr.Close()
	defer pw.Close()

	readyCh := make(chan struct{}, 1)
	go func() {
		sc := bufio.NewScanner(pr)
		for sc.Scan() {
			if strings.TrimSpace(sc.Text()) == "ready" {
				select {
				case readyCh <- struct{}{}:
				default:
				}
			}
		}
	}()

	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	doneCh := make(chan error, 1)
	go func() {
		doneCh <- runInteractiveCommand(ctx, helperBin, []string{"sleep"}, nil, strings.NewReader(""), pw, io.Discard)
	}()

	select {
	case <-readyCh:
	case err := <-doneCh:
		t.Fatalf("runInteractiveCommand exited unexpectedly before ready: %v", err)
	case <-time.After(5 * time.Second):
		cancel()
		<-doneCh
		t.Fatal("timed out waiting for interactive child startup")
	}

	cancel()

	select {
	case err := <-doneCh:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("expected context.Canceled, got %v", err)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("runInteractiveCommand did not terminate child promptly after context cancellation")
	}
}

func TestRunInteractiveCommandNormalExit_Windows(t *testing.T) {
	helperBin := buildInteractiveTestHelper(t)

	var stdout, stderr bytes.Buffer
	if err := runInteractiveCommand(context.Background(), helperBin, []string{"exit0"}, nil, strings.NewReader(""), &stdout, &stderr); err != nil {
		t.Fatalf("runInteractiveCommand(exit0) failed: %v (stderr=%q)", err, stderr.String())
	}
	if strings.TrimSpace(stdout.String()) != "interactive-ok" {
		t.Fatalf("stdout = %q, want interactive-ok", stdout.String())
	}

	stdout.Reset()
	stderr.Reset()
	err := runInteractiveCommand(context.Background(), helperBin, []string{"exit42"}, nil, strings.NewReader(""), &stdout, &stderr)
	var exitErr *exec.ExitError
	if !errors.As(err, &exitErr) || exitErr.ExitCode() != 42 {
		t.Fatalf("expected exit code 42 from exit42 helper, got err=%v", err)
	}
}

func TestInitCLIConsoleAndModeRestore_Windows(t *testing.T) {
	restore := initCLIConsole()
	if restore == nil {
		t.Fatal("expected non-nil restore closure from initCLIConsole")
	}
	restore()
	restore()

	pr, pw, err := os.Pipe()
	if err != nil {
		t.Fatal(err)
	}
	defer pr.Close()
	defer pw.Close()

	if _, _, ok := getFileConsoleMode(pr); ok {
		t.Fatal("expected pipe file not to be treated as a Windows console handle")
	}
	if _, _, ok := getFileConsoleMode(nil); ok {
		t.Fatal("expected nil not to be treated as a Windows console handle")
	}
	var nilFile *os.File
	if _, _, ok := getFileConsoleMode(nilFile); ok {
		t.Fatal("expected typed nil *os.File not to be treated as a Windows console handle")
	}

	if saved := snapshotConsoleModes(pr, pw, &bytes.Buffer{}, nil); len(saved) != 0 {
		t.Fatalf("expected no saved console modes for non-console handles, got %+v", saved)
	}

	// Restoring saved entries including non-console / invalid handles must not panic or fail.
	restoreConsoleModes([]savedConsoleHandleMode{
		{handle: windows.Handle(pr.Fd()), mode: 0},
		{handle: windows.InvalidHandle, mode: 0},
		{handle: 0, mode: 0},
	})

	restoreInteractive := prepareInteractiveConsole(pr, pw, &bytes.Buffer{})
	if restoreInteractive == nil {
		t.Fatal("expected non-nil restore closure from prepareInteractiveConsole")
	}
	restoreInteractive()
	restoreInteractive()
}
