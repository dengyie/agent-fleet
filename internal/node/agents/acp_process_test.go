package agents

import (
	"bufio"
	"io"
	"os"
	"os/exec"
	"sync"
	"testing"
	"time"
)

// A real helper tree proves the platform ownership primitive closes descendant
// handles. It never resolves or invokes an installed Agent executable.
func runACPProcessTreeFixture() {
	if len(os.Args) > 1 && os.Args[1] == "--acp-descendant" {
		_, _ = io.WriteString(os.Stdout, "descendant-ready\n")
		time.Sleep(30 * time.Second) // safety exit if the ownership regression fails
		return
	}
	var start [1]byte
	if _, err := io.ReadFull(os.Stdin, start[:]); err != nil {
		return
	}
	child := exec.Command(os.Args[0], "--acp-descendant")
	child.Stdout, child.Stderr = os.Stdout, os.Stderr
	if child.Start() == nil {
		_ = child.Wait()
	}
}

func TestACPOwnedProcessCleanupReapsDescendants(t *testing.T) {
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_TEST_MODE", "acp_process_tree")
	cmd := exec.Command(os.Args[0], "--acp-parent")
	prepareACPProcess(cmd)
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		t.Fatal(err)
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		t.Fatal(err)
	}
	if err = cmd.Start(); err != nil {
		t.Fatal(err)
	}
	killTree, err := ownACPProcess(cmd)
	if err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		t.Fatal(err)
	}
	var once sync.Once
	cleanup := func() { once.Do(killTree) }
	defer func() { cleanup(); _ = stdin.Close(); _ = stdout.Close(); _ = cmd.Wait() }()
	ready := make(chan string, 1)
	closed := make(chan error, 1)
	go func() {
		reader := bufio.NewReader(stdout)
		line, err := reader.ReadString('\n')
		if err != nil {
			closed <- err
			return
		}
		ready <- line
		_, err = io.Copy(io.Discard, reader)
		closed <- err
	}()
	// Descendant creation occurs after ownership is established, just like a
	// cooperative ACP peer begins work only after initialize/session/prompt.
	if _, err = stdin.Write([]byte{1}); err != nil {
		t.Fatal(err)
	}
	select {
	case line := <-ready:
		if line != "descendant-ready\n" {
			t.Fatalf("unexpected child output: %q", line)
		}
	case err := <-closed:
		t.Fatalf("helper exited before spawning descendant: %v", err)
	case <-time.After(10 * time.Second):
		t.Fatal("helper descendant did not start")
	}
	cleanup()
	cleanup() // ownership release must be safe to repeat
	select {
	case err := <-closed:
		if err != nil {
			t.Fatalf("stdout drain: %v", err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("owned descendant retained stdout after cleanup")
	}
}
