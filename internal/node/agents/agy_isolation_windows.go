//go:build windows

package agents

import (
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
)

const aclOwnerMarkerFileName = ".acl-owner-v1"

func verifyNotReparseOrSymlink(path string) error {
	for _, p := range agyIsolationPathSteps(path) {
		if err := checkSingleWindowsPathSafe(p); err != nil {
			return err
		}
	}
	return nil
}

func checkSingleWindowsPathSafe(p string) error {
	info, lerr := os.Lstat(p)
	if lerr != nil {
		if !os.IsNotExist(lerr) {
			return fmt.Errorf("lstat AGY isolation path %q: %w", p, lerr)
		}
	} else if info.Mode()&os.ModeSymlink != 0 {
		return fmt.Errorf("unsafe symlink detected at AGY isolation path %q", p)
	}

	ptr, err := windows.UTF16PtrFromString(p)
	if err != nil {
		return fmt.Errorf("encode AGY isolation path %q: %w", p, err)
	}
	attrs, attrErr := windows.GetFileAttributes(ptr)
	if attrErr != nil {
		if errors.Is(attrErr, windows.ERROR_FILE_NOT_FOUND) || errors.Is(attrErr, windows.ERROR_PATH_NOT_FOUND) {
			return nil
		}
		return fmt.Errorf("inspect attributes at AGY isolation path %q: %w", p, attrErr)
	}
	if attrs&windows.FILE_ATTRIBUTE_REPARSE_POINT != 0 {
		return fmt.Errorf("unsafe reparse point detected at AGY isolation path %q", p)
	}
	return nil
}

func hardenAGYSlotDirPermissions(slotRoot string) error {
	if err := verifyNotReparseOrSymlink(slotRoot); err != nil {
		return err
	}

	tok, err := windows.OpenCurrentProcessToken()
	if err != nil {
		return fmt.Errorf("open current process token: %w", err)
	}
	defer tok.Close()

	tu, err := tok.GetTokenUser()
	if err != nil {
		return fmt.Errorf("get token user: %w", err)
	}
	sidStr := tu.User.Sid.String()

	markerPath := filepath.Join(slotRoot, aclOwnerMarkerFileName)
	if err := checkSingleWindowsPathSafe(markerPath); err != nil {
		return err
	}
	if data, rerr := os.ReadFile(markerPath); rerr == nil && strings.TrimSpace(string(data)) == sidStr {
		return nil
	}

	cmd := exec.Command("icacls", slotRoot, "/inheritance:r", "/grant:r", "*"+sidStr+":(OI)(CI)F")
	if out, ierr := cmd.CombinedOutput(); ierr != nil {
		return fmt.Errorf("icacls harden %q: %w (%s)", slotRoot, ierr, strings.TrimSpace(string(out)))
	}

	if werr := writePrivateAtomicFile(markerPath, []byte(sidStr+"\n")); werr != nil {
		return fmt.Errorf("write acl owner marker %q: %w", markerPath, werr)
	}
	return nil
}
