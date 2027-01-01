package main

import (
	"os"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/cli"
)

func TestAGFBuildInfoAndCLIExecute(t *testing.T) {
	if Version == "" || Commit == "" || BuildDate == "" {
		t.Fatalf("expected non-empty default build metadata, got version=%q commit=%q date=%q", Version, Commit, BuildDate)
	}

	tmpHome := t.TempDir()
	t.Setenv("HOME", tmpHome)
	t.Setenv("USERPROFILE", tmpHome)
	t.Setenv("AGF_AGY_NATIVE_HOME", tmpHome)

	origArgs := os.Args
	t.Cleanup(func() { os.Args = origArgs })

	os.Args = []string{"agf", "version"}
	if err := cli.Execute(cli.BuildInfo{
		Version:   "v0.0.0-test",
		Commit:    "abc1234",
		BuildDate: "2027-01-01",
	}); err != nil {
		t.Fatalf("cli.Execute(version) unexpected error: %v", err)
	}

	os.Args = []string{"agf", "no-such-command-xyz"}
	if err := cli.Execute(cli.BuildInfo{
		Version:   "v0.0.0-test",
		Commit:    "abc1234",
		BuildDate: "2027-01-01",
	}); err == nil {
		t.Fatal("cli.Execute(unknown) expected error, got nil")
	}
}
