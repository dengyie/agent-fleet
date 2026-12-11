//go:build windows

package agents

import (
	"errors"
	"io/fs"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"unsafe"

	"golang.org/x/sys/windows"
)

func TestAGYSlotHardeningFastPathAndRootDriftRecovery(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	if _, _, err := BuildAGYSlotEnv(1); err != nil {
		t.Fatalf("initial BuildAGYSlotEnv: %v", err)
	}

	slotRoot := filepath.Join(slotsRoot, "slot-1")
	markerPath := filepath.Join(slotRoot, aclOwnerMarkerFileName)
	ownerSID := currentWindowsUserSID(t)
	if data, err := os.ReadFile(markerPath); err != nil || strings.TrimSpace(string(data)) != ownerSID {
		t.Fatalf("expected initial v2 owner marker %q, data=%q err=%v", markerPath, data, err)
	}

	cliDir, err := AGYSlotCLIDir(1)
	if err != nil {
		t.Fatal(err)
	}
	nested := filepath.Join(cliDir, "cache", "deep", "profile")
	if err := os.MkdirAll(nested, 0o700); err != nil {
		t.Fatalf("create nested AGY config: %v", err)
	}
	childFile := filepath.Join(nested, "settings.json")
	if err := os.WriteFile(childFile, []byte("{}"), 0o600); err != nil {
		t.Fatalf("create nested config file: %v", err)
	}

	// A valid root and marker must take a bounded fast path: don't walk history
	// files, invoke ACL updates, or rewrite the marker on every turn startup.
	markerInfo, err := os.Stat(markerPath)
	if err != nil {
		t.Fatal(err)
	}
	beforeMarkerTime := markerInfo.ModTime()
	failWalk := func(string, fs.WalkDirFunc) error {
		return errors.New("unexpected full-tree walk on validated fast path")
	}
	failACLUpdate := func(string, *windows.SID, bool) error {
		return errors.New("unexpected ACL update on validated fast path")
	}
	if err := hardenAGYSlotDirPermissionsWith(slotRoot, failACLUpdate, failWalk); err != nil {
		t.Fatalf("validated fast path unexpectedly did migration work: %v", err)
	}
	markerInfo, err = os.Stat(markerPath)
	if err != nil || !markerInfo.ModTime().Equal(beforeMarkerTime) {
		t.Fatalf("validated fast path rewrote owner marker: before=%v after=%v err=%v", beforeMarkerTime, markerInfo, err)
	}
	if !hasOnlyAGYOwnerACE(t, childFile, ownerSID) {
		t.Fatalf("new AGY content %q must inherit the slot owner's only access ACE", childFile)
	}

	// A drifted root is authoritative evidence that the tree must be migrated
	// again even if a stale marker remains. Simulate an interrupted repair after
	// the root has been secured; the failure must not reopen the root ACL.
	cmd := exec.Command("icacls", slotRoot, "/reset", "/Q")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("simulate root ACL drift: %v (%s)", err, strings.TrimSpace(string(out)))
	}
	if daclIsProtected(t, slotRoot) {
		t.Fatal("test setup must remove root DACL protection")
	}
	injectChildFailure := func(path string, sid *windows.SID, isDir bool) error {
		if path == slotRoot || path == markerPath {
			return setAGYOwnerDACL(path, sid, isDir)
		}
		return errors.New("injected descendant ACL failure")
	}
	if err := hardenAGYSlotDirPermissionsWith(slotRoot, injectChildFailure, filepath.WalkDir); err == nil {
		t.Fatal("expected injected descendant ACL failure")
	}
	if !hasOnlyAGYOwnerACE(t, slotRoot, ownerSID) || !daclIsProtected(t, slotRoot) {
		t.Fatal("failed migration left the slot root with a permissive or inheriting DACL")
	}
	if data, err := os.ReadFile(markerPath); err != nil || strings.TrimSpace(string(data)) != "migration-pending" {
		t.Fatalf("failed migration must retain pending marker, data=%q err=%v", data, err)
	}

	if _, _, err := BuildAGYSlotEnv(1); err != nil {
		t.Fatalf("BuildAGYSlotEnv after root drift: %v", err)
	}
	for _, path := range []string{slotRoot, nested, childFile, markerPath} {
		if !hasOnlyAGYOwnerACE(t, path, ownerSID) || !daclIsProtected(t, path) {
			t.Errorf("%q was not hardened during root-drift recovery", path)
		}
	}
}

func currentWindowsUserSID(t *testing.T) string {
	t.Helper()
	token, err := windows.OpenCurrentProcessToken()
	if err != nil {
		t.Fatalf("open process token: %v", err)
	}
	defer token.Close()
	user, err := token.GetTokenUser()
	if err != nil {
		t.Fatalf("read token user: %v", err)
	}
	return user.User.Sid.String()
}

func daclContainsSID(t *testing.T, path, sidText string) bool {
	t.Helper()
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatalf("read DACL for %q: %v", path, err)
	}
	dacl, _, err := sd.DACL()
	if err != nil {
		t.Fatalf("read ACL for %q: %v", path, err)
	}
	want, err := windows.StringToSid(sidText)
	if err != nil {
		t.Fatalf("parse SID %q: %v", sidText, err)
	}
	for i := uint32(0); i < uint32(dacl.AceCount); i++ {
		var ace *windows.ACCESS_ALLOWED_ACE
		if err := windows.GetAce(dacl, i, &ace); err != nil {
			t.Fatalf("read ACE %d for %q: %v", i, path, err)
		}
		if ace.SidStart == 0 {
			continue
		}
		// GetAce returns a pointer to the variable-length SID immediately after
		// the fixed ACCESS_ALLOWED_ACE header.
		sid := (*windows.SID)(unsafe.Pointer(&ace.SidStart))
		if sid.IsValid() && sid.Equals(want) {
			return true
		}
	}
	return false
}

func hasOnlyAGYOwnerACE(t *testing.T, path, ownerSIDText string) bool {
	t.Helper()
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatalf("read DACL for %q: %v", path, err)
	}
	dacl, _, err := sd.DACL()
	if err != nil || dacl == nil || dacl.AceCount != 1 {
		return false
	}
	var ace *windows.ACCESS_ALLOWED_ACE
	if err := windows.GetAce(dacl, 0, &ace); err != nil || ace.Header.AceType != windows.ACCESS_ALLOWED_ACE_TYPE || uint32(ace.Mask) != 0x001f01ff {
		return false
	}
	ownerSID, err := windows.StringToSid(ownerSIDText)
	if err != nil {
		t.Fatalf("parse owner SID: %v", err)
	}
	sid := (*windows.SID)(unsafe.Pointer(&ace.SidStart))
	return sid.IsValid() && sid.Equals(ownerSID)
}

func daclIsProtected(t *testing.T, path string) bool {
	t.Helper()
	sd, err := windows.GetNamedSecurityInfo(path, windows.SE_FILE_OBJECT, windows.DACL_SECURITY_INFORMATION)
	if err != nil {
		t.Fatalf("read security descriptor for %q: %v", path, err)
	}
	control, _, err := sd.Control()
	if err != nil {
		t.Fatalf("read DACL control flags for %q: %v", path, err)
	}
	return control&windows.SE_DACL_PROTECTED != 0
}
