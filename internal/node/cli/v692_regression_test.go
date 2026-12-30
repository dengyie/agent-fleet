package cli

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestRotatingLogWriterRotatesAtRuntime(t *testing.T) {
	logPath := filepath.Join(t.TempDir(), "daemon.log")
	w, err := newRotatingLogWriter(logPath, 64)
	if err != nil {
		t.Fatalf("newRotatingLogWriter: %v", err)
	}
	defer func() { _ = w.Close() }()

	first := strings.Repeat("a", 50) + "\n"
	second := strings.Repeat("b", 50) + "\n"

	if _, err := w.Write([]byte(first)); err != nil {
		t.Fatalf("first write: %v", err)
	}
	if _, err := os.Stat(logPath + ".1"); !os.IsNotExist(err) {
		t.Fatalf("expected no backup file before exceeding maxBytes, statErr=%v", err)
	}

	if _, err := w.Write([]byte(second)); err != nil {
		t.Fatalf("second write (triggers rotation): %v", err)
	}

	backupBytes, err := os.ReadFile(logPath + ".1")
	if err != nil {
		t.Fatalf("expected rotated backup file: %v", err)
	}
	if string(backupBytes) != first {
		t.Fatalf("backup content mismatch: got %q want %q", string(backupBytes), first)
	}

	activeBytes, err := os.ReadFile(logPath)
	if err != nil {
		t.Fatalf("read active log: %v", err)
	}
	if string(activeBytes) != second {
		t.Fatalf("active log mismatch: got %q want %q", string(activeBytes), second)
	}
}
