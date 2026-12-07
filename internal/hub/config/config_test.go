package config

import (
	"os"
	"path/filepath"
	"testing"
)

func TestReleasesAndArtifactsDirDefaultsAndOverrides(t *testing.T) {
	t.Setenv("FLEET_DATA_DIR", "")
	t.Setenv("FLEET_RELEASES_DIR", "")
	t.Setenv("FLEET_ARTIFACTS_DIR", "")

	// Defaults derived from DataDir
	cfg := Default()
	cfg.ApplyDefaults()
	wantReleases := filepath.Join(DefaultDataDir, "releases")
	wantArtifacts := filepath.Join(DefaultDataDir, "artifacts")
	if cfg.ReleasesDir != wantReleases {
		t.Fatalf("expected default ReleasesDir %q, got %q", wantReleases, cfg.ReleasesDir)
	}
	if cfg.ArtifactsDir != wantArtifacts {
		t.Fatalf("expected default ArtifactsDir %q, got %q", wantArtifacts, cfg.ArtifactsDir)
	}

	// Derived from overridden DataDir in YAML
	tmpDir := t.TempDir()
	customData := filepath.Join(tmpDir, "fleet-data")
	yamlPath := filepath.Join(tmpDir, "config.yaml")
	if err := os.WriteFile(yamlPath, []byte("data_dir: "+customData+"\n"), 0o600); err != nil {
		t.Fatalf("write config yaml: %v", err)
	}

	loaded, err := Load(yamlPath)
	if err != nil {
		t.Fatalf("Load config: %v", err)
	}
	if loaded.ReleasesDir != filepath.Join(customData, "releases") {
		t.Fatalf("expected ReleasesDir under custom DataDir, got %q", loaded.ReleasesDir)
	}
	if loaded.ArtifactsDir != filepath.Join(customData, "artifacts") {
		t.Fatalf("expected ArtifactsDir under custom DataDir, got %q", loaded.ArtifactsDir)
	}

	// Env overrides take precedence
	envReleases := filepath.Join(tmpDir, "env-releases")
	envArtifacts := filepath.Join(tmpDir, "env-artifacts")
	t.Setenv("FLEET_RELEASES_DIR", envReleases)
	t.Setenv("FLEET_ARTIFACTS_DIR", envArtifacts)

	loadedEnv, err := Load(yamlPath)
	if err != nil {
		t.Fatalf("Load config with env: %v", err)
	}
	if loadedEnv.ReleasesDir != envReleases {
		t.Fatalf("expected env ReleasesDir %q, got %q", envReleases, loadedEnv.ReleasesDir)
	}
	if loadedEnv.ArtifactsDir != envArtifacts {
		t.Fatalf("expected env ArtifactsDir %q, got %q", envArtifacts, loadedEnv.ArtifactsDir)
	}
}
