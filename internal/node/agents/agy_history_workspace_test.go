package agents

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func TestAGYNativeHistoryDoesNotFallBackAcrossAccountSlots(t *testing.T) {
	for _, tc := range []struct {
		name        string
		requestSlot int
		storageSlot int
	}{
		{name: "numbered_to_native", requestSlot: 2, storageSlot: 0},
		{name: "numbered_to_numbered", requestSlot: 2, storageSlot: 3},
		{name: "native_to_numbered", requestSlot: 0, storageSlot: 3},
	} {
		t.Run(tc.name, func(t *testing.T) {
			nativeHome := t.TempDir()
			slotsRoot := t.TempDir()
			t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
			t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
			t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
			conversationID := uuid.NewString()
			storageHome := nativeHome
			if tc.storageSlot != 0 {
				storageHome = filepath.Join(slotsRoot, fmt.Sprintf("slot-%d", tc.storageSlot), "native-home")
				if err := os.MkdirAll(storageHome, 0o700); err != nil {
					t.Fatal(err)
				}
			}
			if err := os.WriteFile(filepath.Join(storageHome, conversationID+".jsonl"), []byte("{\"type\":\"user_message\",\"text\":\"wrong account\"}\n"), 0o600); err != nil {
				t.Fatal(err)
			}

			mgr := NewManager(&config.NodeConfig{Projects: []config.ProjectConfig{{Name: "allowed", Path: t.TempDir()}}})
			defer mgr.Close()
			_, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
				Engine: protocol.EngineAGY, NativeID: conversationID, AccountSlot: tc.requestSlot,
				Project: "agy-native", Limit: 10,
			})
			if err == nil || !strings.Contains(err.Error(), "not found") {
				t.Fatalf("slot-bound native history must fail closed when only another account has the ID: err=%v", err)
			}
		})
	}
}

func TestAGYNativeHistoryReadsOnlySelectedAccountSlot(t *testing.T) {
	nativeHome := t.TempDir()
	slotsRoot := t.TempDir()
	t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	conversationID := uuid.NewString()
	for _, slot := range []int{0, 2, 3} {
		storageHome := nativeHome
		if slot != 0 {
			storageHome = filepath.Join(slotsRoot, fmt.Sprintf("slot-%d", slot), "native-home")
			if err := os.MkdirAll(storageHome, 0o700); err != nil {
				t.Fatal(err)
			}
		}
		payload := fmt.Sprintf("{\"type\":\"user_message\",\"text\":\"account-slot-%d\"}\n", slot)
		if err := os.WriteFile(filepath.Join(storageHome, conversationID+".jsonl"), []byte(payload), 0o600); err != nil {
			t.Fatal(err)
		}
	}
	mgr := NewManager(&config.NodeConfig{Projects: []config.ProjectConfig{{Name: "allowed", Path: t.TempDir()}}})
	defer mgr.Close()
	for _, slot := range []int{0, 2, 3} {
		history, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
			Engine: protocol.EngineAGY, NativeID: conversationID, AccountSlot: slot,
			Project: "agy-native", Limit: 10,
		})
		if err != nil || len(history.Events) != 1 || !strings.Contains(string(history.Events[0].Payload), fmt.Sprintf("account-slot-%d", slot)) {
			t.Fatalf("native history must read its own bound account: slot=%d history=%+v err=%v", slot, history, err)
		}
	}
}

func TestAGYNativeHistoryRequiresExactJSONLNativeID(t *testing.T) {
	nativeHome := t.TempDir()
	t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	conversationID := uuid.NewString()
	path := filepath.Join(nativeHome, "prefix-"+conversationID+"-suffix.jsonl")
	if err := os.WriteFile(path, []byte("{\"type\":\"user_message\",\"text\":\"near match\"}\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{Projects: []config.ProjectConfig{{Name: "allowed", Path: t.TempDir()}}})
	defer mgr.Close()
	if _, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		Engine: protocol.EngineAGY, NativeID: conversationID, Project: "agy-native", Limit: 10,
	}); err == nil {
		t.Fatal("native history must require an exact JSONL filename stem")
	}
}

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
