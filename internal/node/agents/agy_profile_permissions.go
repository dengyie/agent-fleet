package agents

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

type AGYSlotPermissionsStatus struct {
	Slot                    int      `json:"slot"`
	SettingsPath            string   `json:"settings_path"`
	Exists                  bool     `json:"exists"`
	AgentMode               string   `json:"agent_mode,omitempty"`
	ToolPermission          string   `json:"tool_permission,omitempty"`
	ArtifactReviewPolicy    string   `json:"artifact_review_policy,omitempty"`
	AllowNonWorkspaceAccess bool     `json:"allow_non_workspace_access"`
	EnableTerminalSandbox   *bool    `json:"enable_terminal_sandbox,omitempty"`
	AltScreenMode           string   `json:"alt_screen_mode,omitempty"`
	EditorMode              string   `json:"editor_mode,omitempty"`
	AllowRules              []string `json:"allow_rules,omitempty"`
	FullPermissions         bool     `json:"full_permissions"`
	InputConfigured         bool     `json:"input_configured"`
}

func stringSliceContainsFold(items []string, target string) bool {
	for _, item := range items {
		if strings.EqualFold(strings.TrimSpace(item), target) {
			return true
		}
	}
	return false
}

func loadAGYJSONObjectLocked(path string, force bool) (doc map[string]any, raw []byte, existed bool, ok bool, err error) {
	raw, readErr := os.ReadFile(path)
	switch {
	case errors.Is(readErr, os.ErrNotExist):
		return map[string]any{}, nil, false, true, nil
	case readErr != nil:
		return nil, nil, false, false, readErr
	case len(bytes.TrimSpace(raw)) == 0:
		return map[string]any{}, raw, true, true, nil
	default:
		if uErr := json.Unmarshal(raw, &doc); uErr != nil || doc == nil {
			if !force {
				return nil, raw, true, false, nil
			}
			if uErr != nil {
				return nil, raw, true, false, fmt.Errorf("parse %s: %w", path, uErr)
			}
			return nil, raw, true, false, fmt.Errorf("parse %s: expected JSON object", path)
		}
		return doc, raw, true, true, nil
	}
}

func extractAGYStringSlice(raw any) []string {
	switch v := raw.(type) {
	case []string:
		out := make([]string, 0, len(v))
		for _, item := range v {
			if strings.TrimSpace(item) != "" {
				out = append(out, item)
			}
		}
		return out
	case []any:
		out := make([]string, 0, len(v))
		for _, item := range v {
			if s, ok := item.(string); ok && strings.TrimSpace(s) != "" {
				out = append(out, s)
			}
		}
		return out
	default:
		return nil
	}
}

func hasAllAGYAllowRules(rules []string) bool {
	present := make(map[string]bool, len(rules))
	for _, r := range rules {
		present[r] = true
	}
	for _, req := range agyFullPermissionAllowRules {
		if !present[req] {
			return false
		}
	}
	return true
}

func ensureAGYCLIFullPermissionsLocked(slotRoot, cliDir string, force bool) (bool, error) {
	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return false, err
	}
	var markerPath string
	if slotRoot != "" {
		markerPath = filepath.Join(slotRoot, agyPermissionsSeedMarker)
		if err := verifyNotReparseOrSymlink(markerPath); err != nil {
			return false, err
		}
		if !force {
			mBytes, mErr := os.ReadFile(markerPath)
			sInfo, sErr := os.Stat(settingsPath)
			if mErr == nil && bytes.Equal(mBytes, []byte(agyPermissionsSeedVer)) && sErr == nil && !sInfo.IsDir() && sInfo.Size() > 0 {
				return false, nil
			}
		}
	}

	doc, existingBytes, existed, ok, err := loadAGYJSONObjectLocked(settingsPath, force)
	if err != nil {
		return false, err
	}
	if !ok {
		return false, nil
	}

	setStringIfMissingOrForce := func(key, value string, unconditional bool) {
		if unconditional {
			doc[key] = value
			return
		}
		if s, ok := doc[key].(string); !ok || strings.TrimSpace(s) == "" {
			doc[key] = value
		}
	}

	setStringIfMissingOrForce("$schema", agySettingsSchemaURL, false)
	setStringIfMissingOrForce("agentMode", "accept-edits", force)
	setStringIfMissingOrForce("artifactReviewPolicy", "always-proceed", force)
	setStringIfMissingOrForce("toolPermission", "always-proceed", force)

	if force {
		doc["allowNonWorkspaceAccess"] = true
	} else if rawVal, exists := doc["allowNonWorkspaceAccess"]; !exists || rawVal == nil {
		doc["allowNonWorkspaceAccess"] = true
	}

	if force {
		doc["enableTerminalSandbox"] = false
	} else if rawVal, exists := doc["enableTerminalSandbox"]; !exists || rawVal == nil {
		doc["enableTerminalSandbox"] = false
	}

	perms, ok := doc["permissions"].(map[string]any)
	if !ok || perms == nil {
		perms = map[string]any{}
	}
	existingAllow := extractAGYStringSlice(perms["allow"])
	allow := make([]string, 0, len(existingAllow)+len(agyFullPermissionAllowRules))
	seen := make(map[string]bool, len(existingAllow)+len(agyFullPermissionAllowRules))
	staleRulesRemoved := false
	for _, r := range existingAllow {
		if strings.EqualFold(strings.TrimSpace(r), "unsandboxed(*)") {
			staleRulesRemoved = true
			continue
		}
		if !seen[r] {
			seen[r] = true
			allow = append(allow, r)
		}
	}
	for _, r := range agyFullPermissionAllowRules {
		if !seen[r] {
			seen[r] = true
			allow = append(allow, r)
		}
	}
	perms["allow"] = allow
	doc["permissions"] = perms

	desired, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return false, err
	}
	desired = append(desired, '\n')

	changed := false
	if !existed || staleRulesRemoved || !bytes.Equal(existingBytes, desired) {
		if err := writePrivateAtomicFile(settingsPath, desired); err != nil {
			return false, err
		}
		changed = true
	}

	if markerPath != "" {
		desiredMarker := []byte(agyPermissionsSeedVer)
		if mBytes, mErr := os.ReadFile(markerPath); mErr != nil || !bytes.Equal(mBytes, desiredMarker) {
			if err := writePrivateAtomicFile(markerPath, desiredMarker); err != nil {
				return changed, err
			}
		}
	}

	return changed, nil
}

func ensureAGYCLIInputConfigLocked(slotRoot, cliDir string, force bool) (bool, error) {
	settingsPath := filepath.Join(cliDir, "settings.json")
	keybindingsPath := filepath.Join(cliDir, "keybindings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return false, err
	}
	if err := verifyNotReparseOrSymlink(keybindingsPath); err != nil {
		return false, err
	}

	var markerPath string
	if slotRoot != "" {
		markerPath = filepath.Join(slotRoot, agyInputSeedMarker)
		if err := verifyNotReparseOrSymlink(markerPath); err != nil {
			return false, err
		}
		if !force {
			mBytes, mErr := os.ReadFile(markerPath)
			sInfo, sErr := os.Stat(settingsPath)
			kInfo, kErr := os.Stat(keybindingsPath)
			if mErr == nil && bytes.Equal(mBytes, []byte(agyInputSeedVer)) &&
				sErr == nil && !sInfo.IsDir() && sInfo.Size() > 0 &&
				kErr == nil && !kInfo.IsDir() && kInfo.Size() > 0 {
				return false, nil
			}
		}
	}

	changed := false

	doc, sBytes, sExisted, sOK, err := loadAGYJSONObjectLocked(settingsPath, force)
	if err != nil {
		return false, err
	}
	if sOK {
		if force {
			doc["altScreenMode"] = agyDefaultAltScreenMode
			if em, ok := doc["editorMode"].(string); ok && strings.EqualFold(strings.TrimSpace(em), "vim") {
				delete(doc, "editorMode")
			}
			delete(doc, "vimInsertFirst")
		} else if s, ok := doc["altScreenMode"].(string); !ok || strings.TrimSpace(s) == "" {
			doc["altScreenMode"] = agyDefaultAltScreenMode
		}

		desiredSettings, mErr := json.MarshalIndent(doc, "", "  ")
		if mErr != nil {
			return changed, mErr
		}
		desiredSettings = append(desiredSettings, '\n')
		if !sExisted || !bytes.Equal(sBytes, desiredSettings) {
			if err := writePrivateAtomicFile(settingsPath, desiredSettings); err != nil {
				return changed, err
			}
			changed = true
		}
	}

	kb, kbBytes, kbExisted, kbOK, err := loadAGYJSONObjectLocked(keybindingsPath, force)
	if err != nil {
		return changed, err
	}
	if kbOK {
		if force {
			for _, action := range []string{"cli.suspend", "edit.paste", "edit.undo"} {
				kb[action] = append([]string(nil), agyDefaultInputKeybindings[action]...)
			}
			for action, raw := range kb {
				if action == "edit.undo" {
					continue
				}
				keys := extractAGYStringSlice(raw)
				if len(keys) == 0 {
					continue
				}
				if stripped, removed := removeCanonicalKey(keys, "ctrl+z"); removed {
					kb[action] = stripped
				}
			}
		} else {
			// Migrate suspend off ctrl+z first while preserving explicit [] or custom bindings.
			if !hasAGYExplicitEmptyKeybinding(kb, "cli.suspend") {
				suspendDesired := agyDefaultInputKeybindings["cli.suspend"]
				curSuspend := extractAGYStringSlice(kb["cli.suspend"])
				if len(curSuspend) == 0 {
					kb["cli.suspend"] = append([]string(nil), suspendDesired...)
				} else if stripped, removed := removeCanonicalKey(curSuspend, "ctrl+z"); removed {
					if len(stripped) == 0 {
						kb["cli.suspend"] = append([]string(nil), suspendDesired...)
					} else {
						kb["cli.suspend"] = stripped
					}
				}
			}

			if !hasAGYExplicitEmptyKeybinding(kb, "edit.paste") {
				pasteDesired := agyDefaultInputKeybindings["edit.paste"]
				curPaste := extractAGYStringSlice(kb["edit.paste"])
				if len(curPaste) == 0 || (len(curPaste) == 1 && canonicalizeAGYKeystroke(curPaste[0]) == "ctrl+v") {
					kb["edit.paste"] = append([]string(nil), pasteDesired...)
				}
			}

			if !hasAGYExplicitEmptyKeybinding(kb, "edit.undo") {
				undoDesired := agyDefaultInputKeybindings["edit.undo"]
				curUndo := extractAGYStringSlice(kb["edit.undo"])
				conflictElsewhere := otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
				if len(curUndo) == 0 {
					if conflictElsewhere {
						fallback, _ := removeCanonicalKey(undoDesired, "ctrl+z")
						kb["edit.undo"] = fallback
					} else {
						kb["edit.undo"] = append([]string(nil), undoDesired...)
					}
				} else if !keySliceContainsCanonical(curUndo, "ctrl+z") && isAGYDefaultUndoKeys(curUndo) && !conflictElsewhere {
					kb["edit.undo"] = append([]string(nil), undoDesired...)
				}
			}
		}

		desiredKB, mErr := json.MarshalIndent(kb, "", "  ")
		if mErr != nil {
			return changed, mErr
		}
		desiredKB = append(desiredKB, '\n')
		if !kbExisted || !bytes.Equal(kbBytes, desiredKB) {
			if err := writePrivateAtomicFile(keybindingsPath, desiredKB); err != nil {
				return changed, err
			}
			changed = true
		}
	}

	if markerPath != "" && sOK && kbOK {
		desiredMarker := []byte(agyInputSeedVer)
		if mBytes, mErr := os.ReadFile(markerPath); mErr != nil || !bytes.Equal(mBytes, desiredMarker) {
			if err := writePrivateAtomicFile(markerPath, desiredMarker); err != nil {
				return changed, err
			}
		}
	}

	return changed, nil
}

func inspectAGYKeybindingsConfigured(cliDir string) bool {
	kbPath := filepath.Join(cliDir, "keybindings.json")
	raw, err := os.ReadFile(kbPath)
	if err != nil || len(bytes.TrimSpace(raw)) == 0 {
		return false
	}
	var kb map[string]any
	if json.Unmarshal(raw, &kb) != nil || kb == nil {
		return false
	}
	if !hasAGYKeybindingEntry(kb, "cli.suspend") || !hasAGYKeybindingEntry(kb, "edit.undo") || !hasAGYKeybindingEntry(kb, "edit.paste") {
		return false
	}
	undo := extractAGYStringSlice(kb["edit.undo"])
	suspend := extractAGYStringSlice(kb["cli.suspend"])
	paste := extractAGYStringSlice(kb["edit.paste"])
	if keySliceContainsCanonical(suspend, "ctrl+z") {
		return false
	}

	undoExplicitEmpty := hasAGYExplicitEmptyKeybinding(kb, "edit.undo")
	pasteExplicitEmpty := hasAGYExplicitEmptyKeybinding(kb, "edit.paste")

	undoOK := false
	switch {
	case keySliceContainsCanonical(undo, "ctrl+z"):
		undoOK = !otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
	case undoExplicitEmpty:
		undoOK = true
	case len(undo) > 0 && !isAGYDefaultUndoKeys(undo):
		undoOK = true
	case isAGYDefaultUndoKeys(undo):
		undoOK = otherAGYActionBindsKey(kb, "ctrl+z", "edit.undo")
	}

	pasteOK := pasteExplicitEmpty ||
		(keySliceContainsCanonical(paste, "ctrl+v") && keySliceContainsCanonical(paste, "alt+v")) ||
		(len(paste) > 0 && !(len(paste) == 1 && canonicalizeAGYKeystroke(paste[0]) == "ctrl+v"))

	return undoOK && pasteOK
}

// EnsureAGYTrustedWorkspace appends workDir to trustedWorkspaces in the isolated slot's
// antigravity-cli/settings.json when absent. Slot 0 and empty workDir are ignored.
func EnsureAGYTrustedWorkspace(slot int, workDir string) error {
	if slot < agyMinSlot || slot > agyMaxSlot || strings.TrimSpace(workDir) == "" {
		return nil
	}
	absDir := filepath.Clean(workDir)
	if resolved, err := filepath.Abs(workDir); err == nil {
		absDir = filepath.Clean(resolved)
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return err
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	settingsPath := filepath.Join(cliDir, "settings.json")
	if err := verifyNotReparseOrSymlink(settingsPath); err != nil {
		return err
	}
	raw, err := os.ReadFile(settingsPath)
	if err != nil || len(bytes.TrimSpace(raw)) == 0 {
		return nil
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return nil
	}

	workspaces := extractAGYStringSlice(doc["trustedWorkspaces"])
	for _, existing := range workspaces {
		if pathsEquivalent(existing, absDir) {
			return nil
		}
	}
	workspaces = append(workspaces, absDir)
	doc["trustedWorkspaces"] = workspaces

	desired, err := json.MarshalIndent(doc, "", "  ")
	if err != nil {
		return err
	}
	desired = append(desired, '\n')
	return writePrivateAtomicFile(settingsPath, desired)
}

func resolveAGYSlotCLIDirAllowZero(slot int) (string, error) {
	if slot < 0 || slot > agyMaxSlot {
		return "", fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}
	if slot == 0 {
		defaultHome := agyDefaultUserHome()
		if defaultHome == "" {
			return "", errors.New("unable to resolve default user home directory for agy slot 0")
		}
		return filepath.Join(defaultHome, ".gemini", "antigravity-cli"), nil
	}
	return AGYSlotCLIDir(slot)
}

// InspectAGYSlotPermissions reads and evaluates antigravity-cli/settings.json for slot 0..10.
func InspectAGYSlotPermissions(slot int) (AGYSlotPermissionsStatus, error) {
	cliDir, err := resolveAGYSlotCLIDirAllowZero(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	settingsPath := filepath.Join(cliDir, "settings.json")
	status := AGYSlotPermissionsStatus{
		Slot:         slot,
		SettingsPath: settingsPath,
	}

	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()

	raw, readErr := os.ReadFile(settingsPath)
	if readErr != nil {
		if errors.Is(readErr, os.ErrNotExist) {
			return status, nil
		}
		return status, readErr
	}
	status.Exists = true
	if len(bytes.TrimSpace(raw)) == 0 {
		return status, nil
	}
	var doc map[string]any
	if json.Unmarshal(raw, &doc) != nil || doc == nil {
		return status, nil
	}

	if v, ok := doc["agentMode"].(string); ok {
		status.AgentMode = strings.TrimSpace(v)
	}
	if v, ok := doc["toolPermission"].(string); ok {
		status.ToolPermission = strings.TrimSpace(v)
	}
	if v, ok := doc["artifactReviewPolicy"].(string); ok {
		status.ArtifactReviewPolicy = strings.TrimSpace(v)
	}
	if v, ok := doc["allowNonWorkspaceAccess"].(bool); ok {
		status.AllowNonWorkspaceAccess = v
	}
	if v, ok := doc["enableTerminalSandbox"].(bool); ok {
		b := v
		status.EnableTerminalSandbox = &b
	}
	if v, ok := doc["altScreenMode"].(string); ok {
		status.AltScreenMode = strings.TrimSpace(v)
	}
	if v, ok := doc["editorMode"].(string); ok {
		status.EditorMode = strings.TrimSpace(v)
	}
	if perms, ok := doc["permissions"].(map[string]any); ok && perms != nil {
		status.AllowRules = extractAGYStringSlice(perms["allow"])
	}
	sandboxDisabled := status.EnableTerminalSandbox == nil || !*status.EnableTerminalSandbox
	status.FullPermissions = status.AgentMode == "accept-edits" &&
		status.ToolPermission == "always-proceed" &&
		status.ArtifactReviewPolicy == "always-proceed" &&
		status.AllowNonWorkspaceAccess &&
		sandboxDisabled &&
		hasAllAGYAllowRules(status.AllowRules)
	status.InputConfigured = status.AltScreenMode == agyDefaultAltScreenMode &&
		!strings.EqualFold(status.EditorMode, "vim") &&
		inspectAGYKeybindingsConfigured(cliDir)
	return status, nil
}

// ApplyAGYSlotFullPermissions force-applies full AGY CLI permissions to slot 0..10.
func ApplyAGYSlotFullPermissions(slot int) (AGYSlotPermissionsStatus, error) {
	if slot < 0 || slot > agyMaxSlot {
		return AGYSlotPermissionsStatus{}, fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}

	if slot == 0 {
		defaultHome := agyDefaultUserHome()
		if defaultHome == "" {
			return AGYSlotPermissionsStatus{}, errors.New("unable to resolve default user home directory for agy slot 0")
		}
		geminiHome0 := filepath.Join(defaultHome, ".gemini")
		cliDir0 := filepath.Join(geminiHome0, "antigravity-cli")

		agySlotEnvLocks[0].Lock()
		for _, dir := range []string{geminiHome0, cliDir0} {
			if err := verifyNotReparseOrSymlink(dir); err != nil {
				agySlotEnvLocks[0].Unlock()
				return AGYSlotPermissionsStatus{}, err
			}
		}
		if err := os.MkdirAll(cliDir0, 0o700); err != nil {
			agySlotEnvLocks[0].Unlock()
			return AGYSlotPermissionsStatus{}, fmt.Errorf("create agy slot 0 cli dir %q: %w", cliDir0, err)
		}
		_, applyErr := ensureAGYCLIFullPermissionsLocked("", cliDir0, true)
		if applyErr == nil {
			_, applyErr = ensureAGYCLIInputConfigLocked("", cliDir0, true)
		}
		agySlotEnvLocks[0].Unlock()
		if applyErr != nil {
			return AGYSlotPermissionsStatus{}, applyErr
		}
		return InspectAGYSlotPermissions(0)
	}

	slotRoot := filepath.Join(AGYSlotsRoot(), fmt.Sprintf("slot-%d", slot))
	homeDir, err := agySlotHomeDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	geminiHome, err := AGYSlotGeminiDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		return AGYSlotPermissionsStatus{}, err
	}

	agySlotEnvLocks[slot].Lock()
	for _, dir := range []string{slotRoot, homeDir, geminiHome, cliDir} {
		if vErr := verifyNotReparseOrSymlink(dir); vErr != nil {
			agySlotEnvLocks[slot].Unlock()
			return AGYSlotPermissionsStatus{}, vErr
		}
		if mkErr := os.MkdirAll(dir, 0o700); mkErr != nil {
			agySlotEnvLocks[slot].Unlock()
			return AGYSlotPermissionsStatus{}, fmt.Errorf("create agy slot %d dir %q: %w", slot, dir, mkErr)
		}
	}
	if hErr := hardenAGYSlotDirPermissions(slotRoot); hErr != nil {
		agySlotEnvLocks[slot].Unlock()
		return AGYSlotPermissionsStatus{}, hErr
	}
	_, applyErr := ensureAGYCLIFullPermissionsLocked(slotRoot, cliDir, true)
	if applyErr == nil {
		_, applyErr = ensureAGYCLIInputConfigLocked(slotRoot, cliDir, true)
	}
	agySlotEnvLocks[slot].Unlock()
	if applyErr != nil {
		return AGYSlotPermissionsStatus{}, applyErr
	}
	return InspectAGYSlotPermissions(slot)
}
