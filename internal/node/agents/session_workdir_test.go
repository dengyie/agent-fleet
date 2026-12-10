package agents

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSelectedSessionWorkDirUsesNodeProjectAllowlist(t *testing.T) {
	root := t.TempDir()
	selected := filepath.Join(root, "selected")
	if err := os.Mkdir(selected, 0o700); err != nil {
		t.Fatal(err)
	}
	outside := t.TempDir()
	mgr := NewManager(&config.NodeConfig{Projects: []config.ProjectConfig{{Name: "project", Path: root}}})
	for _, engine := range []protocol.Engine{protocol.EngineClaudeCode, protocol.EngineCodex, protocol.EngineAGY} {
		t.Run(string(engine), func(t *testing.T) {
			for _, project := range []string{"project", ""} {
				opts, err := mgr.resolveRunWorkDir(context.Background(), RunOptions{
					SessionID: "new-session", Engine: engine, Project: project, WorkDir: selected,
				})
				if err != nil || opts.WorkDir != selected || opts.ProjectDir != root || opts.Project != "project" {
					t.Fatalf("selected directory not resolved against project: %+v %v", opts, err)
				}
				_, err = mgr.resolveRunWorkDir(context.Background(), RunOptions{
					SessionID: "new-session", Engine: engine, Project: project, WorkDir: outside,
				})
				if !errors.Is(err, config.ErrProjectNotAllowed) {
					t.Fatalf("outside directory accepted for new session (project=%q): %v", project, err)
				}
			}
		})
	}
}
