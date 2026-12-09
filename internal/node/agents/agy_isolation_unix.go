//go:build !windows

package agents

import (
	"fmt"
	"os"
)

func verifyNotReparseOrSymlink(path string) error {
	for _, p := range agyIsolationPathSteps(path) {
		info, err := os.Lstat(p)
		if err != nil {
			if os.IsNotExist(err) {
				continue
			}
			return fmt.Errorf("lstat AGY isolation path %q: %w", p, err)
		}
		if info.Mode()&os.ModeSymlink != 0 {
			return fmt.Errorf("unsafe symlink detected at AGY isolation path %q", p)
		}
	}
	return nil
}

func hardenAGYSlotDirPermissions(slotRoot string) error {
	if err := verifyNotReparseOrSymlink(slotRoot); err != nil {
		return err
	}
	if err := os.Chmod(slotRoot, 0o700); err != nil {
		return fmt.Errorf("chmod agy slot dir %q: %w", slotRoot, err)
	}
	return nil
}
