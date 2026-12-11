//go:build windows

package agents

import (
	"errors"
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"unsafe"

	"golang.org/x/sys/windows"
)

const aclOwnerMarkerFileName = ".acl-owner-v2"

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

// hardenAGYSlotDirPermissions isolates a slot from other OS users. Processes
// running as the owner SID are trusted, just as on Unix: this is not a sandbox
// against owner-initiated changes to descendant ACLs or files.
func hardenAGYSlotDirPermissions(slotRoot string) error {
	return hardenAGYSlotDirPermissionsWith(slotRoot, setAGYOwnerDACL, filepath.WalkDir)
}

func hardenAGYSlotDirPermissionsWith(slotRoot string, applyDACL func(string, *windows.SID, bool) error, walkTree func(string, fs.WalkDirFunc) error) error {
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
	ownerSID := tu.User.Sid
	sidStr := ownerSID.String()
	markerPath := filepath.Join(slotRoot, aclOwnerMarkerFileName)
	if err := checkSingleWindowsPathSafe(markerPath); err != nil {
		return err
	}

	// Only a verified protected, inheritable root DACL and owner-only marker
	// certify the completed v2 migration. New files inherit that private ACL.
	// Do not rescan native history or rewrite this marker on every CLI launch.
	rootSD, rootErr := windows.GetNamedSecurityInfo(slotRoot, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if rootErr == nil && agySlotDACLMatches(rootSD, ownerSID, true) {
		markerSD, markerErr := windows.GetNamedSecurityInfo(markerPath, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
		if markerErr == nil && agySlotDACLMatches(markerSD, ownerSID, false) {
			if data, readErr := os.ReadFile(markerPath); readErr == nil && strings.TrimSpace(string(data)) == sidStr {
				return nil
			}
		}
	}

	// Preflight before applying inheritable ACLs: Windows may propagate a
	// directory DACL to existing children. Never follow a reparse point in a
	// legacy tree during migration; BuildAGYSlotEnv also checks every path it
	// uses on subsequent starts.
	if err := walkTree(slotRoot, func(path string, _ os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		return checkSingleWindowsPathSafe(path)
	}); err != nil {
		return err
	}

	// Invalidate the receipt before repairing the root: if a later operation
	// fails, a still-valid old marker must not suppress the next migration.
	if err := writePrivateAtomicFile(markerPath, []byte("migration-pending\n")); err != nil {
		return fmt.Errorf("invalidate acl owner marker %q: %w", markerPath, err)
	}
	// Replace the root DACL in one operation before touching child ACLs. A
	// later child failure cannot reopen inherited permissions on the root.
	if err := applyDACL(slotRoot, ownerSID, true); err != nil {
		return err
	}
	if err := applyDACL(markerPath, ownerSID, false); err != nil {
		return err
	}
	if err := walkTree(slotRoot, func(path string, entry os.DirEntry, walkErr error) error {
		if walkErr != nil {
			return walkErr
		}
		if path == slotRoot || path == markerPath {
			return nil
		}
		if err := checkSingleWindowsPathSafe(path); err != nil {
			return err
		}
		return applyDACL(path, ownerSID, entry.IsDir())
	}); err != nil {
		return err
	}
	if err := writePrivateAtomicFile(markerPath, []byte(sidStr+"\n")); err != nil {
		return fmt.Errorf("write acl owner marker %q: %w", markerPath, err)
	}
	return applyDACL(markerPath, ownerSID, false)
}

// Replace the DACL in one operation. Unlike icacls /reset followed by grants,
// this never opens an intermediate window with inherited parent permissions.
// Directory ACEs remain inheritable so native AGY-created content stays private.
func setAGYOwnerDACL(path string, ownerSID *windows.SID, isDir bool) error {
	flags := ""
	if isDir {
		flags = "OICI"
	}
	sd, err := windows.SecurityDescriptorFromString("D:P(A;" + flags + ";FA;;;" + ownerSID.String() + ")")
	if err != nil {
		return fmt.Errorf("build AGY owner DACL: %w", err)
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		return fmt.Errorf("read AGY owner DACL: %w", err)
	}
	if err := windows.SetNamedSecurityInfo(path, windows.SE_FILE_OBJECT,
		windows.DACL_SECURITY_INFORMATION|windows.PROTECTED_DACL_SECURITY_INFORMATION, nil, nil, dacl, nil); err != nil {
		return fmt.Errorf("set AGY owner DACL for %q: %w", path, err)
	}
	actual, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		return fmt.Errorf("verify AGY owner DACL for %q: %w", path, err)
	}
	if !agySlotDACLMatches(actual, ownerSID, isDir) {
		return fmt.Errorf("verify AGY owner DACL for %q: owner-only protected DACL required", path)
	}
	return nil
}

func agySlotDACLMatches(sd *windows.SECURITY_DESCRIPTOR, ownerSID *windows.SID, isRoot bool) bool {
	if sd == nil {
		return false
	}
	control, _, err := sd.Control()
	if err != nil || control&windows.SE_DACL_PROTECTED == 0 {
		return false
	}
	dacl, _, err := sd.DACL()
	if err != nil || dacl == nil || dacl.AceCount != 1 {
		return false
	}
	var ace *windows.ACCESS_ALLOWED_ACE
	if err := windows.GetAce(dacl, 0, &ace); err != nil ||
		ace.Header.AceType != windows.ACCESS_ALLOWED_ACE_TYPE || uint32(ace.Mask) != 0x001f01ff {
		return false
	}
	if isRoot && ace.Header.AceFlags&(windows.OBJECT_INHERIT_ACE|windows.CONTAINER_INHERIT_ACE) != windows.OBJECT_INHERIT_ACE|windows.CONTAINER_INHERIT_ACE {
		return false
	}
	aceSID := (*windows.SID)(unsafe.Pointer(&ace.SidStart))
	return aceSID.IsValid() && aceSID.Equals(ownerSID)
}
