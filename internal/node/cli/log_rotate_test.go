package cli

import (
	"os"
	"path/filepath"
	"testing"
)

func TestRotatingLogWriterRecoversAfterRenameFailure(t *testing.T) {
	dir := t.TempDir()
	logPath := filepath.Join(dir, "daemon.log")
	backupPath := logPath + ".1"
	// Place a non-empty directory at daemon.log.1 so os.Remove + os.Rename both fail reliably across OSes.
	if err := os.MkdirAll(filepath.Join(backupPath, "blocker"), 0o755); err != nil {
		t.Fatal(err)
	}
	w, err := newRotatingLogWriter(logPath, 10)
	if err != nil {
		t.Fatalf("newRotatingLogWriter: %v", err)
	}
	defer func() { _ = w.Close() }()

	if _, err := w.Write([]byte("12345678\n")); err != nil {
		t.Fatalf("initial write: %v", err)
	}
	if _, err := w.Write([]byte("trigger-rotate\n")); err == nil {
		t.Fatal("expected rotation failure when backup path is a non-empty directory")
	}

	// Remove the blocker; subsequent writes must succeed instead of returning os.ErrClosed.
	if err := os.RemoveAll(backupPath); err != nil {
		t.Fatal(err)
	}
	if _, err := w.Write([]byte("recovered-line\n")); err != nil {
		t.Fatalf("expected writer to recover after failed rename, got: %v", err)
	}
}
