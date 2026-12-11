package daemon

import (
	"errors"
	"os"
	"path/filepath"
	"testing"

	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
)

func TestResolveWorkflowProjectDirRejectsProjectSymlinkEscape(t *testing.T) {
	root := t.TempDir()
	outside := t.TempDir()
	link := filepath.Join(root, "link")
	if err := os.Symlink(outside, link); err != nil {
		t.Skipf("symlink unavailable: %v", err)
	}
	d := &Daemon{cfg: &nodecfg.NodeConfig{Projects: []nodecfg.ProjectConfig{{Name: "project", Path: root}}}}
	_, err := d.resolveWorkflowProjectDir("", link)
	if !errors.Is(err, nodecfg.ErrProjectNotAllowed) {
		t.Fatalf("expected workflow symlink escape to be rejected, got %v", err)
	}
}
