package agents

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestAGYGoTestBinaryDetection(t *testing.T) {
	for _, tc := range []struct {
		path string
		want bool
	}{
		{path: "", want: false},
		{path: "agf", want: false},
		{path: "/usr/local/bin/agf", want: false},
		{path: `C:\Users\mango\.local\bin\agf.exe`, want: false},
		{path: "/usr/local/bin/fleet-hub", want: false},
		{path: "/tmp/go-build123/b001/agents.test", want: true},
		{path: `C:\Temp\agents.test.exe`, want: true},
		{path: `C:\Temp\AGENTS.TEST.EXE`, want: true},
	} {
		if got := isGoTestBinaryPath(tc.path); got != tc.want {
			t.Errorf("isGoTestBinaryPath(%q) = %v, want %v", tc.path, got, tc.want)
		}
	}

	if !isRunningInGoTest() {
		t.Fatal("expected isRunningInGoTest() to return true inside `go test`")
	}
	if !isSelfTestBinary(os.Args[0]) {
		t.Fatalf("expected isSelfTestBinary(%q) to remain true for ProbeEngineVersion self-guard", os.Args[0])
	}
}

func TestBuildAGYBrowserSuppressCommandFor(t *testing.T) {
	if got := buildAGYBrowserSuppressCommand(); got != "" {
		t.Fatalf("expected buildAGYBrowserSuppressCommand() to return empty in go test, got %q", got)
	}

	prodBin := "/usr/local/bin/agf"
	expectedExe := "/usr/local/bin/agf"
	sepBadBin := "/opt/bad:dir/agf"
	spacedBin := "/opt/my apps/o'neil/agf"
	expectedSpaced := "/opt/my apps/o'neil/agf"
	if runtime.GOOS == "windows" {
		prodBin = `C:\Users\mango\.local\bin\agf.exe`
		expectedExe = "C:/Users/mango/.local/bin/agf.exe"
		sepBadBin = `C:\bad;dir\agf.exe`
		spacedBin = `C:\Program Files\o'neil\agf.exe`
		expectedSpaced = "C:/Program Files/o'neil/agf.exe"
	}

	got := buildAGYBrowserSuppressCommandFor(prodBin)
	if got == "" {
		t.Fatalf("expected non-empty browser suppress command for %q", prodBin)
	}
	if !strings.Contains(got, expectedExe) || !strings.Contains(got, "__agy-browser-helper") || !strings.Contains(got, "%s") {
		t.Fatalf("unexpected browser suppress command for %q: %q", prodBin, got)
	}

	gotSpaced := buildAGYBrowserSuppressCommandFor(spacedBin)
	if !strings.Contains(gotSpaced, quoteBrowserArg(expectedSpaced)) {
		t.Fatalf("expected safely quoted executable in %q, got %q", spacedBin, gotSpaced)
	}

	for _, invalid := range []string{
		"",
		"   ",
		"/tmp/agents.test",
		`C:\Temp\agents.test.exe`,
		"/tmp/bin/%s/agf",
		"/tmp/bad\nline/agf",
		"/tmp/bad\rline/agf",
		"/tmp/bad\x00nul/agf",
		sepBadBin,
	} {
		if cmd := buildAGYBrowserSuppressCommandFor(invalid); cmd != "" {
			t.Errorf("expected empty command for %q, got %q", invalid, cmd)
		}
	}
}

func TestResolveRealAGYUserHomeWith(t *testing.T) {
	t.Setenv("AGF_AGY_USER_HOME", "")
	if got := resolveRealAGYUserHome(); got != "" {
		t.Fatalf("expected resolveRealAGYUserHome() to skip host home in go test, got %q", got)
	}

	fakeHome := filepath.Join(t.TempDir(), "real-home")
	homeErrFn := func() (string, error) { return "", errors.New("boom") }
	homeOkFn := func() (string, error) { return fakeHome + string(filepath.Separator), nil }

	if got := resolveRealAGYUserHomeWith("", false, homeOkFn); got != filepath.Clean(fakeHome) {
		t.Fatalf("production path got %q, want %q", got, filepath.Clean(fakeHome))
	}
	if got := resolveRealAGYUserHomeWith("", false, homeErrFn); got != "" {
		t.Fatalf("expected empty on UserHomeDir error, got %q", got)
	}
	if got := resolveRealAGYUserHomeWith("", true, homeOkFn); got != "" {
		t.Fatalf("expected empty when skipHostHome=true, got %q", got)
	}
	override := filepath.Join(t.TempDir(), "override-home")
	if got := resolveRealAGYUserHomeWith(" "+override+" ", true, homeOkFn); got != filepath.Clean(override) {
		t.Fatalf("override path got %q, want %q", got, filepath.Clean(override))
	}
}

func TestAGYUserConfigSyncSkillsMCPGitConfigAndProfileOwnedProtection(t *testing.T) {
	userHome := filepath.Join(t.TempDir(), "User With Space")
	userGemini := filepath.Join(userHome, ".gemini")
	userGeminiSkills := filepath.Join(userGemini, "config", "skills")
	userCLISkills := filepath.Join(userGemini, "antigravity-cli", "skills")
	userAgentsSkills := filepath.Join(userHome, ".agents", "skills")

	for _, d := range []string{
		filepath.Join(userGemini, "config"),
		filepath.Join(userGeminiSkills, "s1"),
		filepath.Join(userCLISkills, "s3"),
		filepath.Join(userAgentsSkills, "s2"),
	} {
		if err := os.MkdirAll(d, 0o700); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(userGemini, "GEMINI.md"), []byte("global rules v1\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	mcpJSON := `{"mcpServers":{"colab-mcp":{"command":"uvx","args":["git+https://github.com/googlecolab/colab-mcp"]}}}`
	if err := os.WriteFile(filepath.Join(userGemini, "config", "mcp_config.json"), []byte(mcpJSON), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(userGeminiSkills, "s1", "SKILL.md"), []byte("---\nname: s1\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(userAgentsSkills, "s2", "SKILL.md"), []byte("---\nname: s2\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(userCLISkills, "s3", "SKILL.md"), []byte("---\nname: s3\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	gitCfgPath := filepath.Join(userHome, ".gitconfig")
	if err := os.WriteFile(gitCfgPath, []byte("[user]\n\tname = mango\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_USER_HOME", userHome)

	// Pre-populate 0-byte mcp_config.json (simulates agy placeholder) and untracked 0-byte AGENTS.md
	// (no source AGENTS.md exists, so untracked placeholder must not be deleted).
	slot2Gemini, err := AGYSlotGeminiDir(2)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(filepath.Join(slot2Gemini, "config"), 0o700); err != nil {
		t.Fatal(err)
	}
	slot2MCP := filepath.Join(slot2Gemini, "config", "mcp_config.json")
	if err := os.WriteFile(slot2MCP, []byte{}, 0o600); err != nil {
		t.Fatal(err)
	}
	slot2Agents := filepath.Join(slot2Gemini, "AGENTS.md")
	if err := os.WriteFile(slot2Agents, []byte{}, 0o600); err != nil {
		t.Fatal(err)
	}

	profile2, _, err := PrepareAGYProfile(2)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(2): %v", err)
	}

	// Verify GEMINI.md and mcp_config.json synced cleanly.
	if raw, err := os.ReadFile(filepath.Join(profile2.GeminiHome, "GEMINI.md")); err != nil || string(raw) != "global rules v1\n" {
		t.Fatalf("GEMINI.md = %q err=%v", string(raw), err)
	}
	if raw, err := os.ReadFile(slot2MCP); err != nil || string(raw) != mcpJSON {
		t.Fatalf("mcp_config.json = %q err=%v", string(raw), err)
	}
	if _, err := os.Stat(slot2Agents); err != nil {
		t.Fatalf("expected untracked 0-byte AGENTS.md to remain untouched, stat err=%v", err)
	}

	// Verify .gitconfig include regular file (quoted due to spaces in User With Space).
	slot2Git := filepath.Join(profile2.HomeDir, ".gitconfig")
	if err := verifyNotReparseOrSymlink(slot2Git); err != nil {
		t.Fatalf("expected slot2 .gitconfig to be regular file, got err=%v", err)
	}
	gitRaw, err := os.ReadFile(slot2Git)
	if err != nil {
		t.Fatalf("read slot2 .gitconfig: %v", err)
	}
	wantGitPath := formatGitConfigPathValue(filepath.ToSlash(filepath.Clean(gitCfgPath)))
	if !strings.HasPrefix(wantGitPath, `"`) || !strings.Contains(string(gitRaw), "path = "+wantGitPath) {
		t.Fatalf("slot2 .gitconfig = %q, want quoted include path %s", string(gitRaw), wantGitPath)
	}
	if quoted := formatGitConfigPathValue("C:/Users/John Doe/.gitconfig"); quoted != `"C:/Users/John Doe/.gitconfig"` {
		t.Fatalf("formatGitConfigPathValue with spaces = %q", quoted)
	}

	// Verify skills sync (platform-specific).
	if runtime.GOOS == "windows" {
		skillsPath := filepath.Join(profile2.GeminiHome, "config", "skills.json")
		if err := verifyNotReparseOrSymlink(skillsPath); err != nil {
			t.Fatalf("skills.json failed reparse check: %v", err)
		}
		var doc agySkillsManifestDoc
		raw, err := os.ReadFile(skillsPath)
		if err != nil {
			t.Fatalf("read skills.json: %v", err)
		}
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatalf("unmarshal skills.json: %v", err)
		}
		if len(doc.Inherits) != 0 {
			t.Fatalf("expected no inherits before user skills.json exists, got %+v", doc.Inherits)
		}
		if len(doc.Entries) != 3 ||
			doc.Entries[0].Path != filepath.Clean(userGeminiSkills) ||
			doc.Entries[1].Path != filepath.Clean(userCLISkills) ||
			doc.Entries[2].Path != filepath.Clean(userAgentsSkills) {
			t.Fatalf("unexpected Windows skills.json entries: %+v", doc.Entries)
		}

		// Add user ~/.gemini/config/skills.json -> manifest adds inherits on re-sync.
		userSkillsJSON := filepath.Join(userGemini, "config", "skills.json")
		if err := os.WriteFile(userSkillsJSON, []byte(`{"entries":[{"path":"C:\\extra\\skills"}]}`+"\n"), 0o600); err != nil {
			t.Fatal(err)
		}
		if _, _, err := PrepareAGYProfile(2); err != nil {
			t.Fatalf("PrepareAGYProfile(2) after adding skills.json: %v", err)
		}
		raw, err = os.ReadFile(skillsPath)
		if err != nil {
			t.Fatal(err)
		}
		doc = agySkillsManifestDoc{}
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatal(err)
		}
		if len(doc.Inherits) != 1 || doc.Inherits[0].Path != filepath.Clean(userSkillsJSON) {
			t.Fatalf("expected inherits=[%s], got %+v", filepath.Clean(userSkillsJSON), doc.Inherits)
		}
	} else {
		for _, pair := range [][2]string{
			{filepath.Join(profile2.GeminiHome, "config", "skills"), userGeminiSkills},
			{filepath.Join(profile2.GeminiHome, "antigravity-cli", "skills"), userCLISkills},
			{filepath.Join(profile2.HomeDir, ".agents", "skills"), userAgentsSkills},
		} {
			target, err := os.Readlink(pair[0])
			if err != nil || filepath.Clean(target) != filepath.Clean(pair[1]) {
				t.Fatalf("symlink %q -> %q (err=%v), want %q", pair[0], target, err, pair[1])
			}
		}
	}

	// Verify source updates propagate to tracked unmodified files (GEMINI.md on Windows).
	if err := os.WriteFile(filepath.Join(userGemini, "GEMINI.md"), []byte("global rules v2\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, _, err := PrepareAGYProfile(2); err != nil {
		t.Fatalf("PrepareAGYProfile(2) v2 update: %v", err)
	}
	if raw, err := os.ReadFile(filepath.Join(profile2.GeminiHome, "GEMINI.md")); err != nil || string(raw) != "global rules v2\n" {
		t.Fatalf("expected GEMINI.md updated to v2, got %q err=%v", string(raw), err)
	}

	// Prepare slot 4 with unmodified tracked .gitconfig for later cleanup check.
	profile4, _, err := PrepareAGYProfile(4)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(4): %v", err)
	}
	slot4Git := filepath.Join(profile4.HomeDir, ".gitconfig")
	if _, err := os.Stat(slot4Git); err != nil {
		t.Fatalf("expected slot4 .gitconfig synced, err=%v", err)
	}

	// Simulate manual profile-owned edits on slot 2 (.gitconfig + Windows GEMINI.md).
	customGit := string(gitRaw) + "# slot2 custom\n"
	if err := os.WriteFile(slot2Git, []byte(customGit), 0o600); err != nil {
		t.Fatal(err)
	}
	if runtime.GOOS == "windows" {
		if err := os.WriteFile(filepath.Join(profile2.GeminiHome, "GEMINI.md"), []byte("slot2 owned rules\n"), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	// Remove source ~/.gitconfig: slot 2 edited .gitconfig MUST remain intact, while slot 4 tracked unmodified .gitconfig MUST be removed.
	if err := os.Remove(gitCfgPath); err != nil {
		t.Fatal(err)
	}
	if _, _, err := PrepareAGYProfile(2); err != nil {
		t.Fatalf("PrepareAGYProfile(2) after removing source .gitconfig: %v", err)
	}
	if _, _, err := PrepareAGYProfile(4); err != nil {
		t.Fatalf("PrepareAGYProfile(4) after removing source .gitconfig: %v", err)
	}
	if raw, err := os.ReadFile(slot2Git); err != nil || string(raw) != customGit {
		t.Fatalf("expected profile-edited slot2 .gitconfig preserved, got %q err=%v", string(raw), err)
	}
	if _, err := os.Stat(slot4Git); !os.IsNotExist(err) {
		t.Fatalf("expected unmodified tracked slot4 .gitconfig removed when source deleted, stat err=%v", err)
	}
	if runtime.GOOS == "windows" {
		if raw, err := os.ReadFile(filepath.Join(profile2.GeminiHome, "GEMINI.md")); err != nil || string(raw) != "slot2 owned rules\n" {
			t.Fatalf("expected profile-edited GEMINI.md preserved, got %q err=%v", string(raw), err)
		}
	}
}

func TestAGYUserConfigSyncWithoutDotGemini(t *testing.T) {
	userHome := t.TempDir()
	userAgentsSkills := filepath.Join(userHome, ".agents", "skills")
	if err := os.MkdirAll(filepath.Join(userAgentsSkills, "only-agents"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(userAgentsSkills, "only-agents", "SKILL.md"), []byte("---\nname: only-agents\n---\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	gitCfgPath := filepath.Join(userHome, ".gitconfig")
	if err := os.WriteFile(gitCfgPath, []byte("[user]\n\temail = mango@example.com\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_USER_HOME", userHome)

	profile, _, err := PrepareAGYProfile(3)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(3): %v", err)
	}

	gitRaw, err := os.ReadFile(filepath.Join(profile.HomeDir, ".gitconfig"))
	if err != nil {
		t.Fatalf("read slot3 .gitconfig: %v", err)
	}
	if !strings.Contains(string(gitRaw), filepath.ToSlash(filepath.Clean(gitCfgPath))) {
		t.Fatalf("expected .gitconfig include even without ~/.gemini, got %q", string(gitRaw))
	}

	if runtime.GOOS == "windows" {
		raw, err := os.ReadFile(filepath.Join(profile.GeminiHome, "config", "skills.json"))
		if err != nil {
			t.Fatalf("read slot3 skills.json: %v", err)
		}
		var doc agySkillsManifestDoc
		if err := json.Unmarshal(raw, &doc); err != nil {
			t.Fatal(err)
		}
		if len(doc.Entries) != 1 || doc.Entries[0].Path != filepath.Clean(userAgentsSkills) {
			t.Fatalf("expected single ~/.agents/skills entry, got %+v", doc.Entries)
		}
	} else {
		link := filepath.Join(profile.HomeDir, ".agents", "skills")
		target, err := os.Readlink(link)
		if err != nil || filepath.Clean(target) != filepath.Clean(userAgentsSkills) {
			t.Fatalf("expected .agents/skills symlink to %q, got %q err=%v", userAgentsSkills, target, err)
		}
	}
}
