package cli

import (
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestDaemonInstanceLockKey(t *testing.T) {
	dir := t.TempDir()
	cfgA := filepath.Join(dir, "a", "node.yaml")
	cfgB := filepath.Join(dir, "b", "node.yaml")

	canonA, hexA := daemonInstanceLockKey(cfgA)
	canonB, hexB := daemonInstanceLockKey(cfgB)
	if canonA == "" || len(hexA) != 16 {
		t.Fatalf("unexpected lock key for A: canon=%q hex=%q", canonA, hexA)
	}
	if hexA == hexB || canonA == canonB {
		t.Fatalf("expected distinct lock keys for %s and %s, got %q / %q", cfgA, cfgB, hexA, hexB)
	}

	if runtime.GOOS == "windows" {
		_, hexUpper := daemonInstanceLockKey(strings.ToUpper(cfgA))
		_, hexLower := daemonInstanceLockKey(strings.ToLower(cfgA))
		if hexUpper != hexLower {
			t.Fatalf("expected case-insensitive Windows lock hash, got %q vs %q", hexUpper, hexLower)
		}
	}
}

func TestAcquireDaemonInstanceLock(t *testing.T) {
	dir := t.TempDir()
	cfgA := filepath.Join(dir, "node-a.yaml")
	cfgB := filepath.Join(dir, "node-b.yaml")

	releaseA, err := acquireDaemonInstanceLock(cfgA)
	if err != nil {
		t.Fatalf("first lock acquisition failed: %v", err)
	}
	t.Cleanup(releaseA)

	if _, err := acquireDaemonInstanceLock(cfgA); err == nil || !strings.Contains(err.Error(), "already running") {
		t.Fatalf("expected duplicate lock acquisition to fail with already running, got %v", err)
	}

	if runtime.GOOS == "windows" {
		if _, err := acquireDaemonInstanceLock(strings.ToUpper(cfgA)); err == nil || !strings.Contains(err.Error(), "already running") {
			t.Fatalf("expected case-variant Windows duplicate lock to fail, got %v", err)
		}
	}

	releaseB, err := acquireDaemonInstanceLock(cfgB)
	if err != nil {
		t.Fatalf("distinct config lock acquisition failed: %v", err)
	}
	releaseB()

	// Releasing A (idempotently) must allow re-acquisition.
	releaseA()
	releaseA()

	releaseA2, err := acquireDaemonInstanceLock(cfgA)
	if err != nil {
		t.Fatalf("re-acquisition after release failed: %v", err)
	}
	releaseA2()
}
