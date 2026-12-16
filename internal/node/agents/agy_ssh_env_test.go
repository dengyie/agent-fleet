package agents

import (
	"os"
	"path/filepath"
	"testing"
	"time"
)

func agyEnvSliceToMap(env []string) map[string]string {
	m := make(map[string]string, len(env))
	for _, kv := range env {
		if k, v, ok := cutEnvKV(kv); ok {
			m[k] = v
		}
	}
	return m
}

func cutEnvKV(kv string) (string, string, bool) {
	for i := 0; i < len(kv); i++ {
		if kv[i] == '=' {
			return kv[:i], kv[i+1:], true
		}
	}
	return "", "", false
}

func assertKeyringUnavailableMarker(t *testing.T, slot int) {
	t.Helper()
	cliDir, err := AGYSlotCLIDir(slot)
	if err != nil {
		t.Fatalf("AGYSlotCLIDir(%d): %v", slot, err)
	}
	marker := filepath.Join(cliDir, "cache", "antigravity-keyring-unavailable")
	info, err := os.Stat(marker)
	if err != nil {
		t.Fatalf("stat keyring marker %q: %v", marker, err)
	}
	if !info.ModTime().After(time.Now().Add(365 * 24 * time.Hour)) {
		t.Fatalf("keyring marker %q mtime=%v, want >1y in future", marker, info.ModTime())
	}
}

func TestAGYNoFakeSSHConnectionLocalTerminal(t *testing.T) {
	for _, clearMode := range []string{"empty", "unset"} {
		t.Run(clearMode, func(t *testing.T) {
			slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
			t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
			t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
			t.Setenv("SSH_CONNECTION", "")
			if clearMode == "unset" {
				_ = os.Unsetenv("SSH_CONNECTION")
			}

			wantVars := map[string]string{
				"TERM":             "xterm-256color",
				"TERM_PROGRAM":     "iTerm.app",
				"LC_TERMINAL":      "iTerm2",
				"COLORTERM":        "truecolor",
				"ITERM_SESSION_ID": "w0t0p0:test",
				"WT_SESSION":       "wt-session-test",
				"TMUX":             "tmux-session-test,123,0",
				"AGY_CLI_GRAPHICS": "kitty",
				"DISPLAY":          ":0",
				"WAYLAND_DISPLAY":  "wayland-0",
				"BROWSER":          "open",
			}
			for k, v := range wantVars {
				t.Setenv(k, v)
			}

			_, profileEnv, err := PrepareAGYProfile(1)
			if err != nil {
				t.Fatalf("PrepareAGYProfile(1): %v", err)
			}
			profileMap := agyEnvSliceToMap(profileEnv)
			if v, ok := profileMap["SSH_CONNECTION"]; ok {
				t.Fatalf("PrepareAGYProfile(1) must not set SSH_CONNECTION in local terminal, got %q", v)
			}
			if profileMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
				t.Fatalf("PrepareAGYProfile(1) AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", profileMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
			}
			if profileMap["AGY_ACP_FORCE_FILE_STORAGE"] != "1" {
				t.Fatalf("PrepareAGYProfile(1) AGY_ACP_FORCE_FILE_STORAGE = %q, want 1", profileMap["AGY_ACP_FORCE_FILE_STORAGE"])
			}
			assertKeyringUnavailableMarker(t, 1)

			_, interactiveEnv, err := PrepareAGYInteractiveEnv(1)
			if err != nil {
				t.Fatalf("PrepareAGYInteractiveEnv(1): %v", err)
			}
			interactiveMap := agyEnvSliceToMap(interactiveEnv)
			if v, ok := interactiveMap["SSH_CONNECTION"]; ok {
				t.Fatalf("PrepareAGYInteractiveEnv(1) must not set SSH_CONNECTION in local terminal, got %q", v)
			}
			if interactiveMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
				t.Fatalf("PrepareAGYInteractiveEnv(1) AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", interactiveMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
			}
			for k, want := range wantVars {
				if got := interactiveMap[k]; got != want {
					t.Fatalf("PrepareAGYInteractiveEnv(1) %s = %q, want %q", k, got, want)
				}
			}
			assertKeyringUnavailableMarker(t, 1)

			slotEnv, _, err := BuildAGYSlotEnv(1)
			if err != nil {
				t.Fatalf("BuildAGYSlotEnv(1): %v", err)
			}
			slotMap := agyEnvSliceToMap(slotEnv)
			if v, ok := slotMap["SSH_CONNECTION"]; ok {
				t.Fatalf("BuildAGYSlotEnv(1) must not set SSH_CONNECTION in local terminal, got %q", v)
			}
			if slotMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
				t.Fatalf("BuildAGYSlotEnv(1) AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", slotMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
			}
			assertKeyringUnavailableMarker(t, 1)

			usageEnv := buildAGYUsageEnvironment(os.Environ(), t.TempDir(), true, "", "")
			usageMap := agyEnvSliceToMap(usageEnv)
			if v, ok := usageMap["SSH_CONNECTION"]; ok {
				t.Fatalf("buildAGYUsageEnvironment must not set SSH_CONNECTION in local terminal, got %q", v)
			}
			if usageMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
				t.Fatalf("buildAGYUsageEnvironment AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", usageMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
			}
			if usageMap["AGY_ACP_FORCE_FILE_STORAGE"] != "1" {
				t.Fatalf("buildAGYUsageEnvironment AGY_ACP_FORCE_FILE_STORAGE = %q, want 1", usageMap["AGY_ACP_FORCE_FILE_STORAGE"])
			}
		})
	}
}

func TestAGYPreservesRealParentSSHConnection(t *testing.T) {
	const realSSH = "10.0.0.2 51234 10.0.0.1 22"
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("SSH_CONNECTION", realSSH)
	t.Setenv("SSH_CLIENT", "10.0.0.2 51234 22")
	t.Setenv("SSH_TTY", "/dev/pts/0")

	_, profileEnv, err := PrepareAGYProfile(1)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(1): %v", err)
	}
	profileMap := agyEnvSliceToMap(profileEnv)
	if profileMap["SSH_CONNECTION"] != realSSH {
		t.Fatalf("PrepareAGYProfile(1) SSH_CONNECTION = %q, want %q", profileMap["SSH_CONNECTION"], realSSH)
	}
	if profileMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
		t.Fatalf("PrepareAGYProfile(1) AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", profileMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
	}

	_, interactiveEnv, err := PrepareAGYInteractiveEnv(1)
	if err != nil {
		t.Fatalf("PrepareAGYInteractiveEnv(1): %v", err)
	}
	interactiveMap := agyEnvSliceToMap(interactiveEnv)
	if interactiveMap["SSH_CONNECTION"] != realSSH {
		t.Fatalf("PrepareAGYInteractiveEnv(1) SSH_CONNECTION = %q, want %q", interactiveMap["SSH_CONNECTION"], realSSH)
	}
	if interactiveMap["SSH_CLIENT"] != "10.0.0.2 51234 22" || interactiveMap["SSH_TTY"] != "/dev/pts/0" {
		t.Fatalf("PrepareAGYInteractiveEnv(1) altered SSH_CLIENT/SSH_TTY: client=%q tty=%q", interactiveMap["SSH_CLIENT"], interactiveMap["SSH_TTY"])
	}
	if interactiveMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
		t.Fatalf("PrepareAGYInteractiveEnv(1) AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", interactiveMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
	}

	usageEnv := buildAGYUsageEnvironment(os.Environ(), t.TempDir(), true, "", "")
	usageMap := agyEnvSliceToMap(usageEnv)
	if usageMap["SSH_CONNECTION"] != realSSH {
		t.Fatalf("buildAGYUsageEnvironment SSH_CONNECTION = %q, want %q", usageMap["SSH_CONNECTION"], realSSH)
	}
	if usageMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"] != "1" {
		t.Fatalf("buildAGYUsageEnvironment AGY_CLI_FORCE_FILE_TOKEN_STORAGE = %q, want 1", usageMap["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"])
	}
}

func TestAGYSlot0EnvForceStorageStrippedAndSSHPreserved(t *testing.T) {
	const realSSH = "10.0.0.2 51234 10.0.0.1 22"

	for _, defaultHomeMode := range []string{"override", "native"} {
		for _, sshVal := range []string{"", realSSH} {
			name := defaultHomeMode + "/ssh=" + sshVal
			if sshVal == "" {
				name = defaultHomeMode + "/ssh=unset"
			}
			t.Run(name, func(t *testing.T) {
				if defaultHomeMode == "override" {
					t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
				} else {
					if _, err := os.UserHomeDir(); err != nil {
						t.Skipf("os.UserHomeDir unavailable: %v", err)
					}
					t.Setenv("AGF_AGY_DEFAULT_HOME", "")
				}
				t.Setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1")
				t.Setenv("AGY_ACP_FORCE_FILE_STORAGE", "1")
				t.Setenv("SSH_CONNECTION", sshVal)
				if sshVal == "" {
					_ = os.Unsetenv("SSH_CONNECTION")
				}

				_, profileEnv, err := PrepareAGYProfile(0)
				if err != nil {
					t.Fatalf("PrepareAGYProfile(0): %v", err)
				}
				_, interactiveEnv, err := PrepareAGYInteractiveEnv(0)
				if err != nil {
					t.Fatalf("PrepareAGYInteractiveEnv(0): %v", err)
				}
				usageEnv := buildAGYUsageEnvironment(os.Environ(), "", false, "", "")

				for label, envSlice := range map[string][]string{
					"PrepareAGYProfile(0)":        profileEnv,
					"PrepareAGYInteractiveEnv(0)": interactiveEnv,
					"buildAGYUsageEnvironment":    usageEnv,
				} {
					m := agyEnvSliceToMap(envSlice)
					if v, ok := m["AGY_CLI_FORCE_FILE_TOKEN_STORAGE"]; ok {
						t.Fatalf("%s must strip AGY_CLI_FORCE_FILE_TOKEN_STORAGE for slot 0, got %q", label, v)
					}
					if v, ok := m["AGY_ACP_FORCE_FILE_STORAGE"]; ok {
						t.Fatalf("%s must strip AGY_ACP_FORCE_FILE_STORAGE for slot 0, got %q", label, v)
					}
					gotSSH, hasSSH := m["SSH_CONNECTION"]
					if sshVal == "" {
						if hasSSH {
							t.Fatalf("%s must not set SSH_CONNECTION when unset, got %q", label, gotSSH)
						}
					} else if !hasSSH || gotSSH != realSSH {
						t.Fatalf("%s SSH_CONNECTION = (%q, %v), want (%q, true)", label, gotSSH, hasSSH, realSSH)
					}
				}
			})
		}
	}
}
