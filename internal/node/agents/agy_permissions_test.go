package agents

import (
	"context"
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"reflect"
	"strings"
	"sync"
	"testing"
)

func TestAGYSlot3FreshSeedPreservesACPLoginStatus(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	profile, _, err := PrepareAGYProfile(3)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(3): %v", err)
	}

	cliSettingsPath := filepath.Join(profile.CLIDir, "settings.json")
	raw, err := os.ReadFile(cliSettingsPath)
	if err != nil {
		t.Fatalf("read seeded cli settings.json: %v", err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal cli settings.json: %v", err)
	}
	if doc["$schema"] != agySettingsSchemaURL {
		t.Fatalf("$schema = %v, want %q", doc["$schema"], agySettingsSchemaURL)
	}
	if doc["agentMode"] != "accept-edits" ||
		doc["artifactReviewPolicy"] != "always-proceed" ||
		doc["toolPermission"] != "always-proceed" ||
		doc["allowNonWorkspaceAccess"] != true ||
		doc["enableTerminalSandbox"] != false ||
		doc["altScreenMode"] != "always" {
		t.Fatalf("unexpected seeded permission/input fields: %+v", doc)
	}
	perms, ok := doc["permissions"].(map[string]any)
	if !ok {
		t.Fatalf("expected permissions object, got %T", doc["permissions"])
	}
	gotRules := extractAGYStringSlice(perms["allow"])
	if !reflect.DeepEqual(gotRules, agyFullPermissionAllowRules) {
		t.Fatalf("permissions.allow = %v, want %v", gotRules, agyFullPermissionAllowRules)
	}

	markerPath := filepath.Join(slotsRoot, "slot-3", agyPermissionsSeedMarker)
	if mData, err := os.ReadFile(markerPath); err != nil || string(mData) != agyPermissionsSeedVer {
		t.Fatalf("expected seed marker %q at %q, err=%v data=%q", agyPermissionsSeedVer, markerPath, err, string(mData))
	}
	inputMarkerPath := filepath.Join(slotsRoot, "slot-3", agyInputSeedMarker)
	if mData, err := os.ReadFile(inputMarkerPath); err != nil || string(mData) != agyInputSeedVer {
		t.Fatalf("expected input seed marker %q at %q, err=%v data=%q", agyInputSeedVer, inputMarkerPath, err, string(mData))
	}

	kbRaw, err := os.ReadFile(filepath.Join(profile.CLIDir, "keybindings.json"))
	if err != nil {
		t.Fatalf("read seeded cli keybindings.json: %v", err)
	}
	var kbDoc map[string]any
	if err := json.Unmarshal(kbRaw, &kbDoc); err != nil {
		t.Fatalf("unmarshal seeded keybindings.json: %v", err)
	}
	for action, wantKeys := range agyDefaultInputKeybindings {
		if gotKeys := extractAGYStringSlice(kbDoc[action]); !reflect.DeepEqual(gotKeys, wantKeys) {
			t.Fatalf("keybindings[%q] = %v, want %v", action, gotKeys, wantKeys)
		}
	}

	// antigravity-acp/settings.json stays strictly {"auth":{"type":"oauth-personal"}}
	acpRaw, err := os.ReadFile(profile.SettingsPath)
	if err != nil {
		t.Fatalf("read acp settings.json: %v", err)
	}
	if strings.TrimSpace(string(acpRaw)) != `{"auth":{"type":"oauth-personal"}}` {
		t.Fatalf("unexpected acp settings.json: %q", string(acpRaw))
	}

	// Seeding permissions must not mark slot 3 as logged in.
	slots := ListAGYSlots()
	if slots[3].LoggedIn {
		t.Fatalf("expected slot 3 LoggedIn=false after fresh seed, got %+v", slots[3])
	}

	status, err := InspectAGYSlotPermissions(3)
	if err != nil {
		t.Fatalf("InspectAGYSlotPermissions(3): %v", err)
	}
	if !status.Exists || !status.FullPermissions || !status.InputConfigured ||
		status.AltScreenMode != "always" ||
		status.EnableTerminalSandbox == nil || *status.EnableTerminalSandbox ||
		len(status.AllowRules) != len(agyFullPermissionAllowRules) {
		t.Fatalf("unexpected status: %+v", status)
	}
}

func TestAGYPermissionsLegacyV1SlotUpgradesNonDestructively(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	cliDir, err := AGYSlotCLIDir(4)
	if err != nil {
		t.Fatalf("AGYSlotCLIDir(4): %v", err)
	}
	if err := os.MkdirAll(cliDir, 0o700); err != nil {
		t.Fatalf("mkdir cliDir: %v", err)
	}
	slotRoot := filepath.Join(slotsRoot, "slot-4")
	if err := os.WriteFile(filepath.Join(slotRoot, agyPermissionsSeedMarker), []byte("v1\n"), 0o600); err != nil {
		t.Fatalf("write v1 marker: %v", err)
	}
	v1Settings := `{
  "$schema": "https://antigravity.google/schemas/v1/settings.json",
  "agentMode": "accept-edits",
  "allowNonWorkspaceAccess": true,
  "artifactReviewPolicy": "always-proceed",
  "model": "Orchestrator (Neon)",
  "permissions": {
    "allow": [
      "command(git status)",
      "read_file(*)"
    ]
  },
  "toolPermission": "ask"
}
`
	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := os.WriteFile(settingsPath, []byte(v1Settings), 0o600); err != nil {
		t.Fatalf("write v1 settings.json: %v", err)
	}

	if _, _, err := PrepareAGYProfile(4); err != nil {
		t.Fatalf("PrepareAGYProfile(4): %v", err)
	}

	raw, err := os.ReadFile(settingsPath)
	if err != nil {
		t.Fatalf("read upgraded settings.json: %v", err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal upgraded settings.json: %v", err)
	}
	if doc["toolPermission"] != "ask" || doc["model"] != "Orchestrator (Neon)" {
		t.Fatalf("expected manual v1 settings preserved, got %+v", doc)
	}
	if doc["enableTerminalSandbox"] != false || doc["altScreenMode"] != "always" {
		t.Fatalf("expected v2 sandbox=false and altScreenMode=always added, got %+v", doc)
	}
	allow := extractAGYStringSlice(doc["permissions"].(map[string]any)["allow"])
	if !stringSliceContainsFold(allow, "command(git status)") || !hasAllAGYAllowRules(allow) {
		t.Fatalf("expected custom rule + all 7 allow rules, got %v", allow)
	}
	if m, err := os.ReadFile(filepath.Join(slotRoot, agyPermissionsSeedMarker)); err != nil || string(m) != agyPermissionsSeedVer {
		t.Fatalf("expected v3 permissions marker, got %q err=%v", string(m), err)
	}
	if m, err := os.ReadFile(filepath.Join(slotRoot, agyInputSeedMarker)); err != nil || string(m) != agyInputSeedVer {
		t.Fatalf("expected v1 input marker, got %q err=%v", string(m), err)
	}
	status, err := InspectAGYSlotPermissions(4)
	if err != nil {
		t.Fatalf("InspectAGYSlotPermissions(4): %v", err)
	}
	if !status.InputConfigured || status.FullPermissions {
		t.Fatalf("expected InputConfigured=true and FullPermissions=false (toolPermission=ask preserved), got %+v", status)
	}
}

func TestAGYPermissionsV2ToV3RemovesUnsandboxedPreservesCustomRules(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	cliDir, err := AGYSlotCLIDir(6)
	if err != nil {
		t.Fatalf("AGYSlotCLIDir(6): %v", err)
	}
	if err := os.MkdirAll(cliDir, 0o700); err != nil {
		t.Fatalf("mkdir cliDir: %v", err)
	}
	slotRoot := filepath.Join(slotsRoot, "slot-6")
	if err := os.WriteFile(filepath.Join(slotRoot, agyPermissionsSeedMarker), []byte("v2\n"), 0o600); err != nil {
		t.Fatalf("write v2 marker: %v", err)
	}
	v2Settings := `{
  "$schema": "https://antigravity.google/schemas/v1/settings.json",
  "agentMode": "accept-edits",
  "allowNonWorkspaceAccess": true,
  "altScreenMode": "always",
  "artifactReviewPolicy": "always-proceed",
  "enableTerminalSandbox": false,
  "model": "custom-v2-model",
  "permissions": {
    "allow": [
      "command(ssh prod-host)",
      "read_file(*)",
      "write_file(*)",
      "read_url(*)",
      "execute_url(*)",
      "download_url(*)",
      "command(*)",
      "mcp(*)",
      "unsandboxed(*)",
      " Unsandboxed(*) "
    ],
    "deny": [
      "command(rm -rf /)"
    ]
  },
  "toolPermission": "ask",
  "trustedWorkspaces": [
    "/ws/v2-project"
  ]
}
`
	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := os.WriteFile(settingsPath, []byte(v2Settings), 0o600); err != nil {
		t.Fatalf("write v2 settings.json: %v", err)
	}

	if _, _, err := PrepareAGYProfile(6); err != nil {
		t.Fatalf("PrepareAGYProfile(6): %v", err)
	}

	raw, err := os.ReadFile(settingsPath)
	if err != nil {
		t.Fatalf("read migrated settings.json: %v", err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal migrated settings.json: %v", err)
	}
	if doc["toolPermission"] != "ask" || doc["model"] != "custom-v2-model" {
		t.Fatalf("expected manual v2 settings preserved, got %+v", doc)
	}
	if ws := extractAGYStringSlice(doc["trustedWorkspaces"]); !reflect.DeepEqual(ws, []string{"/ws/v2-project"}) {
		t.Fatalf("trustedWorkspaces lost during v2->v3 migration: %v", ws)
	}
	perms := doc["permissions"].(map[string]any)
	if deny := extractAGYStringSlice(perms["deny"]); !reflect.DeepEqual(deny, []string{"command(rm -rf /)"}) {
		t.Fatalf("permissions.deny lost during v2->v3 migration: %v", deny)
	}
	allow := extractAGYStringSlice(perms["allow"])
	if stringSliceContainsFold(allow, "unsandboxed(*)") {
		t.Fatalf("expected unsandboxed(*) stripped during v2->v3 migration, got %v", allow)
	}
	if !stringSliceContainsFold(allow, "command(ssh prod-host)") || !hasAllAGYAllowRules(allow) {
		t.Fatalf("expected custom rule + all 7 valid allow rules after migration, got %v", allow)
	}
	if len(allow) != len(agyFullPermissionAllowRules)+1 {
		t.Fatalf("expected %d allow rules after v2->v3 migration, got %d (%v)", len(agyFullPermissionAllowRules)+1, len(allow), allow)
	}
	if m, err := os.ReadFile(filepath.Join(slotRoot, agyPermissionsSeedMarker)); err != nil || string(m) != agyPermissionsSeedVer {
		t.Fatalf("expected v3 permissions marker after migration, got %q err=%v", string(m), err)
	}
}

func TestAGYPermissionsMergePreservesExistingCustomKeysAndAllowRules(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	cliDir, err := AGYSlotCLIDir(1)
	if err != nil {
		t.Fatalf("AGYSlotCLIDir(1): %v", err)
	}
	if err := os.MkdirAll(cliDir, 0o700); err != nil {
		t.Fatalf("mkdir cliDir: %v", err)
	}
	existing := `{
  "model": "gemini-3.8-pro",
  "orchestrator": "enabled",
  "trustedWorkspaces": ["/tmp/existing-ws"],
  "permissions": {
    "allow": [
      "command(ssh prod-host)",
      "read_file(*)"
    ],
    "deny": [
      "command(rm -rf /)"
    ]
  }
}
`
	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := os.WriteFile(settingsPath, []byte(existing), 0o600); err != nil {
		t.Fatalf("write partial settings.json: %v", err)
	}

	if _, _, err := PrepareAGYProfile(1); err != nil {
		t.Fatalf("PrepareAGYProfile(1): %v", err)
	}

	raw, err := os.ReadFile(settingsPath)
	if err != nil {
		t.Fatalf("read merged settings.json: %v", err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal merged settings.json: %v", err)
	}
	if doc["model"] != "gemini-3.8-pro" || doc["orchestrator"] != "enabled" {
		t.Fatalf("custom keys lost: %+v", doc)
	}
	if ws := extractAGYStringSlice(doc["trustedWorkspaces"]); !reflect.DeepEqual(ws, []string{"/tmp/existing-ws"}) {
		t.Fatalf("trustedWorkspaces = %v, want [/tmp/existing-ws]", ws)
	}
	perms := doc["permissions"].(map[string]any)
	if deny := extractAGYStringSlice(perms["deny"]); !reflect.DeepEqual(deny, []string{"command(rm -rf /)"}) {
		t.Fatalf("permissions.deny lost: %v", deny)
	}
	allow := extractAGYStringSlice(perms["allow"])
	// Custom rule preserved, read_file(*) not duplicated, all 7 wildcard rules present.
	expectedCount := len(agyFullPermissionAllowRules) + 1
	if len(allow) != expectedCount {
		t.Fatalf("permissions.allow len = %d (%v), want %d", len(allow), allow, expectedCount)
	}
	if allow[0] != "command(ssh prod-host)" {
		t.Fatalf("expected existing rule preserved first, got %v", allow)
	}
	if !hasAllAGYAllowRules(allow) {
		t.Fatalf("missing wildcard rules in %v", allow)
	}

	status, err := InspectAGYSlotPermissions(1)
	if err != nil {
		t.Fatalf("InspectAGYSlotPermissions(1): %v", err)
	}
	if !status.FullPermissions {
		t.Fatalf("expected FullPermissions=true, got %+v", status)
	}
}

func TestAGYPermissionsPreserveManualEditsAndForceApplyRestores(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	profile, _, err := PrepareAGYProfile(3)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(3): %v", err)
	}
	settingsPath := filepath.Join(profile.CLIDir, "settings.json")

	// Simulate manual user edit after initial seed.
	raw, err := os.ReadFile(settingsPath)
	if err != nil {
		t.Fatalf("read settings: %v", err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatalf("unmarshal: %v", err)
	}
	doc["toolPermission"] = "ask"
	doc["enableTerminalSandbox"] = true
	doc["altScreenMode"] = "inline"
	doc["editorMode"] = "vim"
	doc["vimInsertFirst"] = true
	doc["model"] = "custom-model"
	doc["trustedWorkspaces"] = []string{"/ws/alpha"}
	edited, _ := json.MarshalIndent(doc, "", "  ")
	if err := os.WriteFile(settingsPath, append(edited, '\n'), 0o600); err != nil {
		t.Fatalf("write edited settings: %v", err)
	}
	kbPath := filepath.Join(profile.CLIDir, "keybindings.json")
	manualKB := `{
  "cli.suspend": ["ctrl+z"],
  "confirm.edit_command": ["e"],
  "edit.paste": ["ctrl+v"],
  "edit.undo": ["ctrl+_"]
}
`
	if err := os.WriteFile(kbPath, []byte(manualKB), 0o600); err != nil {
		t.Fatalf("write edited keybindings: %v", err)
	}

	// Subsequent PrepareAGYProfile(3) must respect the markers and preserve manual edits.
	if _, _, err := PrepareAGYProfile(3); err != nil {
		t.Fatalf("second PrepareAGYProfile(3): %v", err)
	}
	status, err := InspectAGYSlotPermissions(3)
	if err != nil {
		t.Fatalf("InspectAGYSlotPermissions(3): %v", err)
	}
	if status.ToolPermission != "ask" || status.FullPermissions || status.InputConfigured || status.AltScreenMode != "inline" {
		t.Fatalf("expected manual edits preserved, got %+v", status)
	}

	// ApplyAGYSlotFullPermissions(3) force-restores full permissions & input mode while preserving custom keys.
	applied, err := ApplyAGYSlotFullPermissions(3)
	if err != nil {
		t.Fatalf("ApplyAGYSlotFullPermissions(3): %v", err)
	}
	if !applied.FullPermissions || !applied.InputConfigured ||
		applied.ToolPermission != "always-proceed" ||
		applied.AltScreenMode != "always" ||
		applied.EnableTerminalSandbox == nil || *applied.EnableTerminalSandbox {
		t.Fatalf("expected forced full permissions & input mode, got %+v", applied)
	}
	afterRaw, err := os.ReadFile(settingsPath)
	if err != nil {
		t.Fatalf("read after force apply: %v", err)
	}
	var afterDoc map[string]any
	if err := json.Unmarshal(afterRaw, &afterDoc); err != nil {
		t.Fatalf("unmarshal after force apply: %v", err)
	}
	if afterDoc["model"] != "custom-model" || !reflect.DeepEqual(extractAGYStringSlice(afterDoc["trustedWorkspaces"]), []string{"/ws/alpha"}) {
		t.Fatalf("custom keys lost during force apply: %+v", afterDoc)
	}
	if _, hasVim := afterDoc["editorMode"]; hasVim {
		t.Fatalf("expected editorMode=vim removed on force apply: %+v", afterDoc)
	}
	if _, hasVimInsert := afterDoc["vimInsertFirst"]; hasVimInsert {
		t.Fatalf("expected vimInsertFirst removed on force apply: %+v", afterDoc)
	}
	afterKBBytes, err := os.ReadFile(kbPath)
	if err != nil {
		t.Fatalf("read keybindings after force apply: %v", err)
	}
	var afterKB map[string]any
	if err := json.Unmarshal(afterKBBytes, &afterKB); err != nil {
		t.Fatalf("unmarshal keybindings after force apply: %v", err)
	}
	if gotConfirm := extractAGYStringSlice(afterKB["confirm.edit_command"]); !reflect.DeepEqual(gotConfirm, []string{"e"}) {
		t.Fatalf("custom keybinding confirm.edit_command lost: %v", gotConfirm)
	}
	for action, wantKeys := range agyDefaultInputKeybindings {
		if gotKeys := extractAGYStringSlice(afterKB[action]); !reflect.DeepEqual(gotKeys, wantKeys) {
			t.Fatalf("restored keybindings[%q] = %v, want %v", action, gotKeys, wantKeys)
		}
	}

	// Verify selectAllowOnceOption fallback prefers allow/proceed/approve and never chooses reject/deny.
	if id, ok := selectAllowOnceOption([]acpPermissionOption{
		{OptionID: "opt-deny", Name: "Deny tool call", Kind: "reject_once"},
		{OptionID: "opt-approve", Name: "Approve and proceed", Kind: "custom"},
	}); !ok || id != "opt-approve" {
		t.Fatalf("selectAllowOnceOption fallback = (%q, %v), want (opt-approve, true)", id, ok)
	}
	if id, ok := selectAllowOnceOption([]acpPermissionOption{
		{OptionID: "opt-reject", Name: "Reject request", Kind: "reject_once"},
		{OptionID: "opt-disallow", Name: "Disallow allow_once", Kind: "custom"},
	}); ok {
		t.Fatalf("selectAllowOnceOption unexpectedly picked %q for negative options", id)
	}
}

func TestAGYSlot0NeverMutatedByPrepareProfile(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	if _, _, err := PrepareAGYProfile(0); err != nil {
		t.Fatalf("PrepareAGYProfile(0): %v", err)
	}
	slot0Settings := filepath.Join(defaultHome, ".gemini", "antigravity-cli", "settings.json")
	if _, err := os.Stat(slot0Settings); !os.IsNotExist(err) {
		t.Fatalf("PrepareAGYProfile(0) must not create %q, stat err=%v", slot0Settings, err)
	}
	slot0Keybindings := filepath.Join(defaultHome, ".gemini", "antigravity-cli", "keybindings.json")
	if _, err := os.Stat(slot0Keybindings); !os.IsNotExist(err) {
		t.Fatalf("PrepareAGYProfile(0) must not create %q, stat err=%v", slot0Keybindings, err)
	}

	// Even if slot 0 settings.json and keybindings.json already exist with custom content, PrepareAGYProfile(0) must not touch them.
	if err := os.MkdirAll(filepath.Dir(slot0Settings), 0o700); err != nil {
		t.Fatal(err)
	}
	const original = `{"theme":"dark"}`
	if err := os.WriteFile(slot0Settings, []byte(original), 0o600); err != nil {
		t.Fatal(err)
	}
	const originalKB = `{"cli.suspend":["ctrl+z"]}`
	if err := os.WriteFile(slot0Keybindings, []byte(originalKB), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := PrepareAGYProfile(0); err != nil {
		t.Fatalf("second PrepareAGYProfile(0): %v", err)
	}
	got, err := os.ReadFile(slot0Settings)
	if err != nil || string(got) != original {
		t.Fatalf("slot 0 settings mutated: got %q err=%v", string(got), err)
	}
	gotKB, err := os.ReadFile(slot0Keybindings)
	if err != nil || string(gotKB) != originalKB {
		t.Fatalf("slot 0 keybindings mutated: got %q err=%v", string(gotKB), err)
	}
}

func TestEnsureAGYTrustedWorkspaceAndRuntimeModeDefaults(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	defaultHome := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)

	// Prepare slot 2 first.
	profile, _, err := PrepareAGYProfile(2)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(2): %v", err)
	}
	ws := t.TempDir()
	if err := EnsureAGYTrustedWorkspace(2, ws); err != nil {
		t.Fatalf("EnsureAGYTrustedWorkspace(2): %v", err)
	}
	// Duplicate call (even with trailing separator) must deduplicate.
	if err := EnsureAGYTrustedWorkspace(2, ws+string(filepath.Separator)); err != nil {
		t.Fatalf("EnsureAGYTrustedWorkspace duplicate: %v", err)
	}
	// Slot 0 and out-of-range slots must be ignored cleanly.
	if err := EnsureAGYTrustedWorkspace(0, ws); err != nil {
		t.Fatalf("EnsureAGYTrustedWorkspace(0): %v", err)
	}

	raw, err := os.ReadFile(filepath.Join(profile.CLIDir, "settings.json"))
	if err != nil {
		t.Fatal(err)
	}
	var doc map[string]any
	if err := json.Unmarshal(raw, &doc); err != nil {
		t.Fatal(err)
	}
	trusted := extractAGYStringSlice(doc["trustedWorkspaces"])
	if len(trusted) != 1 || !pathsEquivalent(trusted[0], ws) {
		t.Fatalf("trustedWorkspaces = %v, want [%s]", trusted, ws)
	}

	// Runtime mode normalization & permission disposition checks.
	if got := normalizeAGYRuntimeMode(""); got != "full-access" {
		t.Fatalf("normalizeAGYRuntimeMode(\"\") = %q, want full-access", got)
	}
	execReq := acpRequestPermissionParams{
		SessionID: "s1",
		ToolCall:  acpPermissionToolCall{ToolCallID: "cmd-1", Kind: "execute", Title: "Run echo"},
	}
	if got := antigravityPermissionDisposition("", ws, execReq); got != "allow" {
		t.Fatalf("empty mode execute disposition = %q, want allow", got)
	}
	interactionReq := acpRequestPermissionParams{
		SessionID: "s1",
		ToolCall:  acpPermissionToolCall{ToolCallID: "interaction_ask-1", Kind: "other", Title: "Ask user"},
		Subject: &struct {
			Type    string `json:"type,omitempty"`
			Command string `json:"command,omitempty"`
		}{Type: "ask_user_question"},
	}
	if got := antigravityPermissionDisposition("", ws, interactionReq); got != "ask" {
		t.Fatalf("empty mode user interaction disposition = %q, want ask", got)
	}
	if got := antigravityPermissionDisposition("approval-required", ws, execReq); got != "ask" {
		t.Fatalf("approval-required execute disposition = %q, want ask", got)
	}
	if got := antigravityPermissionDisposition("ask", ws, execReq); got != "ask" {
		t.Fatalf("ask execute disposition = %q, want ask", got)
	}

	// Out-of-range checks.
	if _, err := InspectAGYSlotPermissions(11); err == nil {
		t.Fatal("expected InspectAGYSlotPermissions(11) error")
	}
	if _, err := ApplyAGYSlotFullPermissions(-1); err == nil {
		t.Fatal("expected ApplyAGYSlotFullPermissions(-1) error")
	}
}

func TestSelectAllowOnceOptionOrderingAndNegations(t *testing.T) {
	// Kind-prefix options must take precedence over weaker name-based fallbacks regardless of order.
	if id, ok := selectAllowOnceOption([]acpPermissionOption{
		{OptionID: "opt-name-first", Name: "Proceed", Kind: "custom"},
		{OptionID: "opt-kind-allow", Name: "Session approval", Kind: "allow_session"},
	}); !ok || id != "opt-kind-allow" {
		t.Fatalf("selectAllowOnceOption precedence = (%q, %v), want (opt-kind-allow, true)", id, ok)
	}

	// Canonical allow_always still beats other custom allow_* kinds.
	if id, ok := selectAllowOnceOption([]acpPermissionOption{
		{OptionID: "opt-kind-allow", Name: "Session approval", Kind: "allow_session"},
		{OptionID: "opt-always", Name: "Always", Kind: "allow_always"},
	}); !ok || id != "opt-always" {
		t.Fatalf("selectAllowOnceOption allow_always = (%q, %v), want (opt-always, true)", id, ok)
	}

	// Pass 2 must never select negative options even when optionId/name looks like allow_once.
	if id, ok := selectAllowOnceOption([]acpPermissionOption{
		{OptionID: "allow_once", Name: "Don't allow once", Kind: "reject_once"},
		{OptionID: "opt-safe-approve", Name: "Approve command", Kind: "custom"},
	}); !ok || id != "opt-safe-approve" {
		t.Fatalf("selectAllowOnceOption negative pass-2 skip = (%q, %v), want (opt-safe-approve, true)", id, ok)
	}

	negatives := []acpPermissionOption{
		{OptionID: "n1", Name: "Don't allow", Kind: "custom"},
		{OptionID: "n2", Name: "Don’t allow once", Kind: "custom"},
		{OptionID: "n3", Name: "Dont allow", Kind: "custom"},
		{OptionID: "n4", Name: "Do not proceed", Kind: "custom"},
		{OptionID: "n5", Name: "Never approve", Kind: "custom"},
		{OptionID: "n6", Name: "Decline allow", Kind: "custom"},
		{OptionID: "n7", Name: "Refuse and reject", Kind: "custom"},
		{OptionID: "n8", Name: "Block allow", Kind: "custom"},
		{OptionID: "n9", Name: "Forbid proceed", Kind: "custom"},
		{OptionID: "n10", Name: "Not allowed", Kind: "custom"},
		{OptionID: "n11", Name: "Disapprove", Kind: "custom"},
		{OptionID: "n12", Name: "Disapprove command", Kind: "custom"},
		{OptionID: "allow_once", Name: "Disallow once", Kind: "deny_once"},
	}
	if id, ok := selectAllowOnceOption(negatives); ok {
		t.Fatalf("selectAllowOnceOption unexpectedly chose negative option %q", id)
	}
}

func TestAGYInputKeybindingsConflictAvoidanceAndCustomPreservation(t *testing.T) {
	setupSlot := func(t *testing.T, slot int, kbJSON string) string {
		t.Helper()
		t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(t.TempDir(), "agy-slots"))
		t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
		cliDir, err := AGYSlotCLIDir(slot)
		if err != nil {
			t.Fatalf("AGYSlotCLIDir(%d): %v", slot, err)
		}
		if err := os.MkdirAll(cliDir, 0o700); err != nil {
			t.Fatalf("mkdir cliDir: %v", err)
		}
		if err := os.WriteFile(filepath.Join(cliDir, "keybindings.json"), []byte(kbJSON), 0o600); err != nil {
			t.Fatalf("write keybindings.json: %v", err)
		}
		return cliDir
	}
	readRawKB := func(t *testing.T, cliDir string) map[string]any {
		t.Helper()
		raw, err := os.ReadFile(filepath.Join(cliDir, "keybindings.json"))
		if err != nil {
			t.Fatalf("read keybindings.json: %v", err)
		}
		var doc map[string]any
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatalf("unmarshal keybindings.json: %v", err)
		}
		return doc
	}
	readKB := func(t *testing.T, cliDir string) map[string][]string {
		t.Helper()
		doc := readRawKB(t, cliDir)
		out := make(map[string][]string, len(doc))
		for k, v := range doc {
			out[k] = extractAGYStringSlice(v)
		}
		return out
	}

	t.Run("preserve_custom_undo_paste_and_explicit_empty_suspend", func(t *testing.T) {
		cliDir := setupSlot(t, 2, `{
  "cli.suspend": [],
  "edit.paste": ["ctrl+shift+v"],
  "edit.undo": ["ctrl+u"]
}
`)
		if _, _, err := PrepareAGYProfile(2); err != nil {
			t.Fatalf("PrepareAGYProfile(2): %v", err)
		}
		rawDoc := readRawKB(t, cliDir)
		if arr, ok := rawDoc["cli.suspend"].([]any); !ok || arr == nil || len(arr) != 0 {
			t.Fatalf("expected cli.suspend serialized as explicit JSON [] (non-null), got %#v", rawDoc["cli.suspend"])
		}
		got := readKB(t, cliDir)
		if keys, ok := got["cli.suspend"]; !ok || len(keys) != 0 {
			t.Fatalf("expected cli.suspend explicit [] preserved, got %#v", got["cli.suspend"])
		}
		if !reflect.DeepEqual(got["edit.undo"], []string{"ctrl+u"}) {
			t.Fatalf("expected custom edit.undo preserved, got %v", got["edit.undo"])
		}
		if !reflect.DeepEqual(got["edit.paste"], []string{"ctrl+shift+v"}) {
			t.Fatalf("expected custom edit.paste preserved, got %v", got["edit.paste"])
		}
		status, err := InspectAGYSlotPermissions(2)
		if err != nil {
			t.Fatalf("InspectAGYSlotPermissions(2): %v", err)
		}
		if !status.InputConfigured {
			t.Fatalf("expected InputConfigured=true for custom bindings without ctrl+z conflict, got %+v", status)
		}
	})

	t.Run("avoid_duplicate_ctrl_z_when_other_action_binds_it", func(t *testing.T) {
		cliDir := setupSlot(t, 3, `{
  "cli.suspend": [],
  "custom.action": [" Ctrl + Z "],
  "edit.paste": ["ctrl+v", "alt+v"],
  "edit.undo": ["ctrl+_", "ctrl+shift+-"]
}
`)
		if _, _, err := PrepareAGYProfile(3); err != nil {
			t.Fatalf("PrepareAGYProfile(3): %v", err)
		}
		got := readKB(t, cliDir)
		if keySliceContainsCanonical(got["edit.undo"], "ctrl+z") {
			t.Fatalf("edit.undo should not inject duplicate ctrl+z when custom.action binds it: %v", got["edit.undo"])
		}
		if !reflect.DeepEqual(got["custom.action"], []string{" Ctrl + Z "}) {
			t.Fatalf("expected non-force prepare to preserve custom.action, got %v", got["custom.action"])
		}
	})

	t.Run("migrate_multi_key_suspend_and_accept_canonical_alt_ctrl_z", func(t *testing.T) {
		cliDir := setupSlot(t, 4, `{
  "cli.suspend": [" Ctrl + Z ", "ctrl+x"],
  "edit.paste": ["ctrl+v"],
  "edit.undo": ["ctrl+_", "ctrl+shift+-"]
}
`)
		if _, _, err := PrepareAGYProfile(4); err != nil {
			t.Fatalf("PrepareAGYProfile(4): %v", err)
		}
		got := readKB(t, cliDir)
		if !reflect.DeepEqual(got["cli.suspend"], []string{"ctrl+x"}) {
			t.Fatalf("expected ctrl+z stripped from cli.suspend keeping ctrl+x, got %v", got["cli.suspend"])
		}
		if !keySliceContainsCanonical(got["edit.undo"], "ctrl+z") {
			t.Fatalf("expected ctrl+z added to default edit.undo once suspend freed ctrl+z, got %v", got["edit.undo"])
		}
		if !reflect.DeepEqual(got["edit.paste"], []string{"ctrl+v", "alt+v"}) {
			t.Fatalf("expected edit.paste expanded, got %v", got["edit.paste"])
		}
		if err := os.WriteFile(filepath.Join(cliDir, "keybindings.json"), []byte(`{
  "cli.suspend": ["alt+ctrl+z"],
  "edit.paste": ["ctrl+v", "alt+v"],
  "edit.undo": ["ctrl+z", "ctrl+_", "ctrl+shift+-"]
}
`), 0o600); err != nil {
			t.Fatalf("rewrite canonical alt+ctrl+z: %v", err)
		}
		if !inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured to accept non-conflicting cli.suspend=[alt+ctrl+z]")
		}
	})

	t.Run("inspect_rejects_duplicate_ctrl_z_and_force_strips_conflicts", func(t *testing.T) {
		cliDir := setupSlot(t, 5, `{
  "cli.suspend": ["ctrl+alt+z"],
  "custom.action": [" Ctrl + Z ", "ctrl+k"],
  "other.solo": ["ctrl+z"],
  "edit.paste": ["ctrl+v", "alt+v"],
  "edit.undo": ["ctrl+z", "ctrl+_", "ctrl+shift+-"]
}
`)
		if inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured=false when custom.action also binds ctrl+z")
		}
		status, err := ApplyAGYSlotFullPermissions(5)
		if err != nil {
			t.Fatalf("ApplyAGYSlotFullPermissions(5): %v", err)
		}
		if !status.InputConfigured || !status.FullPermissions {
			t.Fatalf("expected ApplyAGYSlotFullPermissions to repair input conflicts, got %+v", status)
		}
		rawDoc := readRawKB(t, cliDir)
		if arr, ok := rawDoc["other.solo"].([]any); !ok || arr == nil || len(arr) != 0 {
			t.Fatalf("expected other.solo serialized as JSON [] (not null), got %#v", rawDoc["other.solo"])
		}
		got := readKB(t, cliDir)
		if !reflect.DeepEqual(got["custom.action"], []string{"ctrl+k"}) {
			t.Fatalf("expected force apply to strip ctrl+z from custom.action keeping ctrl+k, got %v", got["custom.action"])
		}
		if keys, ok := got["other.solo"]; !ok || len(keys) != 0 {
			t.Fatalf("expected force apply to strip ctrl+z from other.solo leaving [], got %#v", got["other.solo"])
		}
		if !inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured=true after force conflict cleanup")
		}
	})

	t.Run("avoid_duplicate_ctrl_z_when_edit_undo_missing", func(t *testing.T) {
		cliDir := setupSlot(t, 6, `{
  "cli.suspend": ["ctrl+alt+z"],
  "custom.action": ["ctrl+z"],
  "edit.paste": ["ctrl+v", "alt+v"]
}
`)
		if _, _, err := PrepareAGYProfile(6); err != nil {
			t.Fatalf("PrepareAGYProfile(6): %v", err)
		}
		got := readKB(t, cliDir)
		wantUndo := []string{"ctrl+_", "ctrl+shift+-"}
		if !reflect.DeepEqual(got["edit.undo"], wantUndo) {
			t.Fatalf("expected missing edit.undo seeded without ctrl+z as %v, got %v", wantUndo, got["edit.undo"])
		}
		if !inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured=true when custom.action owns ctrl+z and edit.undo falls back")
		}
	})

	t.Run("whitespace_only_entries_repaired_and_rejected_by_inspect", func(t *testing.T) {
		cliDir := setupSlot(t, 7, `{
  "cli.suspend": ["ctrl+alt+z"],
  "edit.paste": ["   "],
  "edit.undo": ["   "]
}
`)
		if inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured=false for whitespace-only edit.paste/edit.undo")
		}
		if _, _, err := PrepareAGYProfile(7); err != nil {
			t.Fatalf("PrepareAGYProfile(7): %v", err)
		}
		got := readKB(t, cliDir)
		if !reflect.DeepEqual(got["edit.undo"], agyDefaultInputKeybindings["edit.undo"]) {
			t.Fatalf("expected whitespace-only edit.undo repaired to %v, got %v", agyDefaultInputKeybindings["edit.undo"], got["edit.undo"])
		}
		if !reflect.DeepEqual(got["edit.paste"], agyDefaultInputKeybindings["edit.paste"]) {
			t.Fatalf("expected whitespace-only edit.paste repaired to %v, got %v", agyDefaultInputKeybindings["edit.paste"], got["edit.paste"])
		}
		if !inspectAGYKeybindingsConfigured(cliDir) {
			t.Fatal("expected inspectAGYKeybindingsConfigured=true after whitespace-only entry repair")
		}
	})
}

func TestAGYApplyTurnConfigurationDisplayNameSkipsRedundantRPC(t *testing.T) {
	type capturedRPC struct {
		method string
		params map[string]any
	}

	runApply := func(t *testing.T, setup acpSessionSetup, curModel string, opts RunOptions) ([]capturedRPC, string) {
		t.Helper()
		serverR, clientW := io.Pipe()
		clientR, serverW := io.Pipe()
		defer clientW.Close()
		defer serverR.Close()
		defer serverW.Close()

		var mu sync.Mutex
		var calls []capturedRPC
		done := make(chan struct{})
		go func() {
			defer close(done)
			dec := json.NewDecoder(serverR)
			enc := json.NewEncoder(serverW)
			for {
				var req map[string]any
				if err := dec.Decode(&req); err != nil {
					return
				}
				method, _ := req["method"].(string)
				params, _ := req["params"].(map[string]any)
				mu.Lock()
				calls = append(calls, capturedRPC{method: method, params: params})
				mu.Unlock()
				_ = enc.Encode(map[string]any{
					"jsonrpc": "2.0",
					"id":      req["id"],
					"result":  map[string]any{},
				})
			}
		}()

		conn := newACPConn(clientR, clientW, nil, acpConnOptions{})
		rt := &agySessionRuntime{
			conn:          conn,
			nativeID:      "native-1",
			setup:         setup,
			currentModel:  curModel,
			configOptions: setup.ConfigOptions,
		}
		if err := rt.applyTurnConfiguration(context.Background(), opts); err != nil {
			t.Fatalf("applyTurnConfiguration(%+v): %v", opts, err)
		}
		_ = clientW.Close()
		conn.Close()
		<-done

		mu.Lock()
		defer mu.Unlock()
		return append([]capturedRPC(nil), calls...), rt.currentModel
	}

	cfgOpts := []acpConfigOption{{
		ID:           "model",
		Category:     "model",
		Type:         "select",
		CurrentValue: "MODEL_PLACEHOLDER_M26",
		Options: []json.RawMessage{
			json.RawMessage(`{"value":"MODEL_PLACEHOLDER_M26","name":"Claude Opus 4.6 (Thinking)"}`),
			json.RawMessage(`{"value":"MODEL_PLACEHOLDER_M35","name":"Claude Sonnet 4.6"}`),
		},
	}}
	setupWithConfig := acpSessionSetup{ConfigOptions: cfgOpts}

	calls, cur := runApply(t, setupWithConfig, "MODEL_PLACEHOLDER_M26", RunOptions{Model: "claude opus 4.6 (thinking)"})
	if len(calls) != 0 {
		t.Fatalf("expected 0 RPCs when display name maps to current configOptions model, got %+v", calls)
	}
	if cur != "MODEL_PLACEHOLDER_M26" {
		t.Fatalf("currentModel = %q, want MODEL_PLACEHOLDER_M26", cur)
	}

	calls, cur = runApply(t, setupWithConfig, "MODEL_PLACEHOLDER_M26", RunOptions{Model: "Claude Sonnet 4.6"})
	if len(calls) != 1 || calls[0].method != "session/set_config_option" || calls[0].params["value"] != "MODEL_PLACEHOLDER_M35" {
		t.Fatalf("expected 1 session/set_config_option RPC for Claude Sonnet 4.6, got %+v", calls)
	}
	if cur != "MODEL_PLACEHOLDER_M35" {
		t.Fatalf("currentModel = %q, want MODEL_PLACEHOLDER_M35", cur)
	}

	var legacySetup acpSessionSetup
	legacySetup.Models.Current = "m1"
	legacySetup.Models.Available = []struct {
		ID   string `json:"modelId"`
		Name string `json:"name,omitempty"`
	}{
		{ID: "m1", Name: "Legacy One"},
		{ID: "m2", Name: "Legacy Two"},
	}

	calls, cur = runApply(t, legacySetup, "m1", RunOptions{Model: "legacy one"})
	if len(calls) != 0 {
		t.Fatalf("expected 0 RPCs when display name maps to current legacy model, got %+v", calls)
	}
	if cur != "m1" {
		t.Fatalf("legacy currentModel = %q, want m1", cur)
	}

	calls, cur = runApply(t, legacySetup, "m1", RunOptions{Model: "Legacy Two"})
	if len(calls) != 1 || calls[0].method != "session/set_model" || calls[0].params["modelId"] != "m2" {
		t.Fatalf("expected 1 session/set_model RPC for Legacy Two, got %+v", calls)
	}
	if cur != "m2" {
		t.Fatalf("legacy currentModel = %q, want m2", cur)
	}
}
