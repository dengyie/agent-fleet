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
		doc["allowNonWorkspaceAccess"] != true {
		t.Fatalf("unexpected seeded permission fields: %+v", doc)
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
	if mData, err := os.ReadFile(markerPath); err != nil || strings.TrimSpace(string(mData)) == "" {
		t.Fatalf("expected seed marker at %q, err=%v data=%q", markerPath, err, string(mData))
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
	if !status.Exists || !status.FullPermissions || len(status.AllowRules) != len(agyFullPermissionAllowRules) {
		t.Fatalf("unexpected status: %+v", status)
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
	doc["model"] = "custom-model"
	doc["trustedWorkspaces"] = []string{"/ws/alpha"}
	edited, _ := json.MarshalIndent(doc, "", "  ")
	if err := os.WriteFile(settingsPath, append(edited, '\n'), 0o600); err != nil {
		t.Fatalf("write edited settings: %v", err)
	}

	// Subsequent PrepareAGYProfile(3) must respect the marker and preserve manual edit.
	if _, _, err := PrepareAGYProfile(3); err != nil {
		t.Fatalf("second PrepareAGYProfile(3): %v", err)
	}
	status, err := InspectAGYSlotPermissions(3)
	if err != nil {
		t.Fatalf("InspectAGYSlotPermissions(3): %v", err)
	}
	if status.ToolPermission != "ask" || status.FullPermissions {
		t.Fatalf("expected manual edit preserved, got %+v", status)
	}

	// ApplyAGYSlotFullPermissions(3) force-restores full permissions while preserving custom keys.
	applied, err := ApplyAGYSlotFullPermissions(3)
	if err != nil {
		t.Fatalf("ApplyAGYSlotFullPermissions(3): %v", err)
	}
	if !applied.FullPermissions || applied.ToolPermission != "always-proceed" {
		t.Fatalf("expected forced full permissions, got %+v", applied)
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

	// Even if slot 0 settings.json already exists with custom content, PrepareAGYProfile(0) must not touch it.
	if err := os.MkdirAll(filepath.Dir(slot0Settings), 0o700); err != nil {
		t.Fatal(err)
	}
	const original = `{"theme":"dark"}`
	if err := os.WriteFile(slot0Settings, []byte(original), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := PrepareAGYProfile(0); err != nil {
		t.Fatalf("second PrepareAGYProfile(0): %v", err)
	}
	got, err := os.ReadFile(slot0Settings)
	if err != nil || string(got) != original {
		t.Fatalf("slot 0 settings mutated: got %q err=%v", string(got), err)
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
