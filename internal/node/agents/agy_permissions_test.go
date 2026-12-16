package agents

import (
	"encoding/json"
	"os"
	"path/filepath"
	"reflect"
	"strings"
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
		t.Fatalf("expected custom rule + all 8 allow rules, got %v", allow)
	}
	if m, err := os.ReadFile(filepath.Join(slotRoot, agyPermissionsSeedMarker)); err != nil || string(m) != agyPermissionsSeedVer {
		t.Fatalf("expected v2 permissions marker, got %q err=%v", string(m), err)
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
