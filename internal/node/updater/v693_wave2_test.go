package updater

import (
	"os"
	"path/filepath"
	"runtime"
	"testing"
	"time"
)

func TestCleanupStaleHelpers(t *testing.T) {
	dir := t.TempDir()
	exePath := filepath.Join(dir, "agf.exe")
	stalePath := filepath.Join(dir, ".agf-updater-stale.exe")
	freshPath := filepath.Join(dir, ".agf-updater-fresh.exe")

	for _, p := range []string{exePath, stalePath, freshPath} {
		if err := os.WriteFile(p, []byte("bin"), 0o700); err != nil {
			t.Fatalf("write %s: %v", p, err)
		}
	}

	oldTime := time.Now().Add(-5 * time.Minute)
	if err := os.Chtimes(stalePath, oldTime, oldTime); err != nil {
		t.Fatalf("chtimes stale: %v", err)
	}
	if err := os.Chtimes(exePath, oldTime, oldTime); err != nil {
		t.Fatalf("chtimes exe: %v", err)
	}

	CleanupStaleHelpers(exePath)

	_, staleErr := os.Stat(stalePath)
	_, freshErr := os.Stat(freshPath)
	_, exeErr := os.Stat(exePath)

	if runtime.GOOS == "windows" {
		if !os.IsNotExist(staleErr) {
			t.Fatalf("expected stale helper removed on Windows, stat err=%v", staleErr)
		}
		if freshErr != nil {
			t.Fatalf("expected fresh helper preserved, stat err=%v", freshErr)
		}
		if exeErr != nil {
			t.Fatalf("expected agf.exe preserved, stat err=%v", exeErr)
		}
	} else {
		if staleErr != nil || freshErr != nil || exeErr != nil {
			t.Fatalf("expected no-op on non-Windows, errs stale=%v fresh=%v exe=%v", staleErr, freshErr, exeErr)
		}
	}
}
