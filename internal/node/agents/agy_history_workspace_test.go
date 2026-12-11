package agents

import (
	"context"
	"errors"
	"os"
	"path/filepath"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func TestManagerReadsAGYNativeHistoryWithoutProjectWorkspace(t *testing.T) {
	nativeHome := t.TempDir()
	t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	conversationID := uuid.NewString()
	createAGYSQLiteFixture(t, filepath.Join(nativeHome, conversationID+".db"), filepath.Join(nativeHome, "conversation_summaries.db"), conversationID)
	projects := []config.ProjectConfig{{Name: "allowed", Path: t.TempDir()}}
	mgr := NewManager(&config.NodeConfig{Projects: projects})
	defer mgr.Close()
	entry, ok := projectAGYSQLiteSummary(filepath.Join(nativeHome, conversationID+".db"), 0, projects)
	if !ok || entry.Project != "agy-native" {
		t.Fatalf("expected native discovery marker, got %+v (ok=%v)", entry, ok)
	}

	for _, project := range []string{entry.Project, ""} {
		for _, workDir := range []string{"", t.TempDir(), filepath.Join(t.TempDir(), "removed-workspace")} {
			history, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
				SessionID: "hub-native-session", NativeID: entry.NativeID, Engine: protocol.EngineAGY,
				Project: project, WorkDir: workDir, Limit: 100,
			})
			if err != nil || len(history.Events) < 4 || history.HistoryQuality != protocol.HistoryQualityComplete {
				t.Fatalf("native history must use its storage identity, independent of workspace (project=%q workDir=%q): events=%d quality=%q err=%v", project, workDir, len(history.Events), history.HistoryQuality, err)
			}
		}
	}
}

func TestAGYNativeHistoryDoesNotAuthorizeWorkspaceAccess(t *testing.T) {
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	outside := t.TempDir()
	conversationID := uuid.NewString()
	if err := os.WriteFile(filepath.Join(outside, conversationID+".jsonl"), []byte("{\"type\":\"user_message\",\"text\":\"outside native storage\"}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	cfg := &config.NodeConfig{Projects: []config.ProjectConfig{{Name: "allowed", Path: t.TempDir()}}}
	mgr := NewManager(cfg)
	defer mgr.Close()
	if _, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		Engine: protocol.EngineAGY, NativeID: conversationID, Project: "agy-native", WorkDir: outside,
	}); err == nil {
		t.Fatal("native history must not read a transcript supplied through work_dir")
	}
	for _, request := range []protocol.ReadHistoryRequest{
		{Engine: protocol.EngineAGY, NativeID: conversationID, Project: "unknown-project", WorkDir: outside},
		{Engine: protocol.EngineAGY, Project: "agy-native", WorkDir: outside},
		{Engine: protocol.EngineClaudeCode, NativeID: conversationID, Project: "agy-native", WorkDir: outside},
	} {
		if _, err := mgr.ReadHistory(context.Background(), request); !errors.Is(err, config.ErrProjectNotAllowed) {
			t.Fatalf("history exception escaped native AGY identity: request=%+v err=%v", request, err)
		}
	}
	if _, err := SearchFiles(cfg, protocol.FSSearchFilesRequest{WorkDir: outside}); !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("file search escaped project allowlist: %v", err)
	}
	if _, err := mgr.resolveRunWorkDir(context.Background(), RunOptions{Engine: protocol.EngineAGY, Project: "agy-native", WorkDir: outside}); !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("new AGY execution escaped project allowlist: %v", err)
	}
}
