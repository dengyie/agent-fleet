package main

import (
	"bytes"
	"path/filepath"
	"strings"
	"testing"
)

func TestFleetHubRootCmd(t *testing.T) {
	t.Run("version outputs build info", func(t *testing.T) {
		var buf bytes.Buffer
		cmd := newRootCmd()
		cmd.SetOut(&buf)
		cmd.SetErr(&buf)
		cmd.SetArgs([]string{"version"})
		if err := cmd.Execute(); err != nil {
			t.Fatalf("version Execute: %v", err)
		}
		if !strings.Contains(buf.String(), "fleet-hub ") || !strings.Contains(buf.String(), Version) {
			t.Fatalf("unexpected version output: %q", buf.String())
		}
	})

	t.Run("unknown command fails", func(t *testing.T) {
		var buf bytes.Buffer
		cmd := newRootCmd()
		cmd.SetOut(&buf)
		cmd.SetErr(&buf)
		cmd.SetArgs([]string{"unknown-subcommand-xyz"})
		if err := cmd.Execute(); err == nil {
			t.Fatal("expected error for unknown subcommand")
		}
	})

	t.Run("migrate-v5 rejects removed --source flag", func(t *testing.T) {
		var buf bytes.Buffer
		cmd := newRootCmd()
		cmd.SetOut(&buf)
		cmd.SetErr(&buf)
		cmd.SetArgs([]string{"migrate-v5", "--source", filepath.Join(t.TempDir(), "old.db")})
		err := cmd.Execute()
		if err == nil || !strings.Contains(err.Error(), "unknown flag: --source") {
			t.Fatalf("expected unknown flag error for --source, got %v", err)
		}
	})

	t.Run("loadHubConfig optional vs explicit missing", func(t *testing.T) {
		missing := filepath.Join(t.TempDir(), "missing-config.yaml")

		optCmd := newRootCmd()
		if _, err := loadHubConfig(optCmd, missing); err != nil {
			t.Fatalf("expected LoadOptional to succeed for missing default config, got %v", err)
		}

		explicitCmd := newRootCmd()
		if err := explicitCmd.ParseFlags([]string{"--config", missing}); err != nil {
			t.Fatalf("parse --config flag: %v", err)
		}
		if _, err := loadHubConfig(explicitCmd, missing); err == nil {
			t.Fatal("expected error when explicit --config file does not exist")
		}
	})
}
