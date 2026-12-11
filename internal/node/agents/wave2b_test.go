package agents

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
	_ "modernc.org/sqlite"
)

func TestMultiTurnStartSeqAndNormalizedIdleStatus(t *testing.T) {
	repoDir := t.TempDir()
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CODEX_BIN", os.Args[0])
	t.Setenv("AGF_ZCODE_BIN", os.Args[0])
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))
	t.Setenv("AGF_HERMES_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	if acpDir1, err := AGYSlotACPDir(1); err == nil {
		_ = os.MkdirAll(acpDir1, 0o700)
		_ = os.WriteFile(filepath.Join(acpDir1, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot1@example.com"}`), 0o600)
	}

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	})
	defer mgr.Close()

	cases := []struct {
		name   string
		engine protocol.Engine
		mode   string
		slot   int
	}{
		{"claude", protocol.EngineClaudeCode, "claude", 0},
		{"codex", protocol.EngineCodex, "codex", 0},
		{"zcode", protocol.EngineZCode, "zcode", 0},
		{"hermes", protocol.EngineHermes, "hermes", 0},
		{"agy", protocol.EngineAGY, "agy_env_check", 1},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			t.Setenv("AGF_TEST_MODE", tc.mode)
			const startSeq = int64(42)
			var events []protocol.TranscriptEvent
			_, err := mgr.RunTurn(context.Background(), RunOptions{
				SessionID:   "sess-" + tc.name,
				Engine:      tc.engine,
				Project:     "proj",
				Prompt:      "turn 2",
				AccountSlot: tc.slot,
				StartSeq:    startSeq,
			}, func(ev protocol.TranscriptEvent) {
				events = append(events, ev)
			}, nil)
			if err != nil {
				t.Fatalf("RunTurn %s failed: %v", tc.name, err)
			}
			if len(events) == 0 {
				t.Fatalf("expected events for %s", tc.name)
			}

			prevSeq := startSeq
			sawIdle := false
			for _, ev := range events {
				if ev.Seq <= prevSeq {
					t.Fatalf("%s event seq %d did not advance past %d (StartSeq=%d)", tc.name, ev.Seq, prevSeq, startSeq)
				}
				prevSeq = ev.Seq
				if ev.Kind == "status" {
					var p map[string]any
					if json.Unmarshal(ev.Payload, &p) == nil {
						st, _ := p["status"].(string)
						if st == "completed" || st == "rotating" || st == "queued" {
							t.Fatalf("%s emitted forbidden status %q in kind=status: %s", tc.name, st, string(ev.Payload))
						}
						if st == string(protocol.StatusIdle) {
							sawIdle = true
						}
					}
				}
			}
			if !sawIdle {
				t.Fatalf("%s did not emit normalized status=%q on completion; events=%+v", tc.name, protocol.StatusIdle, events)
			}
		})
	}
}

func TestCLIDashPromptInjectionSafetyAndIncludePartial(t *testing.T) {
	repoDir := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CODEX_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	if acpDir1, err := AGYSlotACPDir(1); err == nil {
		_ = os.MkdirAll(acpDir1, 0o700)
		_ = os.WriteFile(filepath.Join(acpDir1, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot1@example.com"}`), 0o600)
	}

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	})
	defer mgr.Close()

	for _, tc := range []struct {
		engine protocol.Engine
		mode   string
		slot   int
	}{
		{protocol.EngineClaudeCode, "flag_check_claude", 0},
		{protocol.EngineCodex, "flag_check_codex", 0},
		{protocol.EngineAGY, "flag_check_agy", 1},
	} {
		for _, prompt := range []string{"-help", "--version"} {
			t.Run(string(tc.engine)+"/"+prompt, func(t *testing.T) {
				t.Setenv("AGF_TEST_MODE", tc.mode)
				res, err := mgr.RunTurn(context.Background(), RunOptions{
					SessionID:   "sess-flag",
					Engine:      tc.engine,
					Project:     "proj",
					Prompt:      prompt,
					AccountSlot: tc.slot,
				}, nil, nil)
				if err != nil {
					t.Fatalf("RunTurn(%s, %q) failed: %v", tc.engine, prompt, err)
				}
				if !strings.Contains(res.Summary, "-- "+prompt) {
					t.Fatalf("expected prompt after --, got summary=%q", res.Summary)
				}
			})
		}
	}
}

func TestManagerSessionLockAndTurnCountEviction(t *testing.T) {
	repoDir := t.TempDir()
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude")

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}},
	})

	for i := 0; i < 3; i++ {
		_, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID: "sess-evict-1",
			Engine:    protocol.EngineClaudeCode,
			Project:   "proj",
			Prompt:    "hi",
		}, nil, nil)
		if err != nil {
			t.Fatalf("RunTurn %d: %v", i, err)
		}
	}

	mgr.mu.Lock()
	locksLen := len(mgr.sessionLocks)
	turns := mgr.turnCounts["sess-evict-1"].count
	mgr.mu.Unlock()
	if locksLen != 0 {
		t.Fatalf("expected idle sessionLocks evicted to 0, got %d", locksLen)
	}
	if turns != 3 {
		t.Fatalf("expected turnCounts[sess-evict-1]=3, got %d", turns)
	}

	// Verify bounded eviction of idle turnCounts when exceeding limit.
	mgr.mu.Lock()
	base := time.Now().Add(-time.Hour)
	for i := 0; i < maxTurnCountEntries+25; i++ {
		mgr.turnCounts[fmt.Sprintf("old-%d", i)] = turnCountEntry{
			count:    1,
			lastUsed: base.Add(time.Duration(i) * time.Second),
		}
	}
	mgr.evictIdleTurnCountsLocked(maxTurnCountEntries)
	afterLen := len(mgr.turnCounts)
	mgr.mu.Unlock()
	if afterLen > maxTurnCountEntries {
		t.Fatalf("expected turnCounts bounded <= %d, got %d", maxTurnCountEntries, afterLen)
	}
}

func TestBoundedDiscoveryPreservesMonotonicSequences(t *testing.T) {
	// 1. JSONL head+tail bounded reader preserves physical line numbers matching ReadHistory.
	path := filepath.Join(t.TempDir(), "claude-large.jsonl")
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = f.WriteString(mustJSONLine(map[string]any{
		"sessionId": "cl-large",
		"cwd":       "/repo/demo",
		"timestamp": "2026-12-07T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "first"},
	}) + "\n")
	pad := strings.Repeat("p", 4096)
	for i := 0; i < 160; i++ {
		_, _ = f.WriteString(mustJSONLine(map[string]any{
			"sessionId": "cl-large",
			"timestamp": "2026-12-07T08:01:00Z",
			"type":      "assistant",
			"message":   map[string]any{"role": "assistant", "content": fmt.Sprintf("mid-%d-%s", i, pad)},
		}) + "\n")
	}
	_, _ = f.WriteString(mustJSONLine(map[string]any{
		"sessionId": "cl-large",
		"timestamp": "2026-12-07T08:02:00Z",
		"type":      "assistant",
		"message":   map[string]any{"role": "assistant", "content": "last-tail-msg"},
	}) + "\n")
	_ = f.Close()

	_, _, _, boundedEvents := parseClaudeEventsBounded(path, "cl-large")
	_, _, _, fullEvents := parseClaudeEvents(path, "cl-large")
	if len(boundedEvents) == 0 || len(fullEvents) == 0 {
		t.Fatalf("expected events from bounded=%d full=%d", len(boundedEvents), len(fullEvents))
	}
	lastBounded := boundedEvents[len(boundedEvents)-1]
	lastFull := fullEvents[len(fullEvents)-1]
	if lastBounded.Seq != lastFull.Seq || lastBounded.EventID != lastFull.EventID {
		t.Fatalf("bounded tail seq/id mismatch: bounded=(%d,%s) full=(%d,%s)",
			lastBounded.Seq, lastBounded.EventID, lastFull.Seq, lastFull.EventID)
	}
	if lastBounded.Seq <= 100000 {
		t.Fatalf("expected preserved line-based seq > 100000 for line > 100, got %d", lastBounded.Seq)
	}

	// 2. AGY SQLite bounded summary preserves step idx-based monotonic Seq matching full readAGYSQLiteEvents.
	dbDir := t.TempDir()
	convID := uuid.NewString()
	dbPath := filepath.Join(dbDir, convID+".db")
	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	_, err = db.Exec(`
		CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
		CREATE TABLE steps (
			idx INTEGER PRIMARY KEY,
			step_type INTEGER NOT NULL,
			status INTEGER NOT NULL,
			step_payload BLOB NOT NULL,
			metadata BLOB NOT NULL,
			step_format INTEGER NOT NULL
		);
	`)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID)
	tsMeta := pbBytesField(1, pbJoin(pbVarintField(1, 1796630400), pbVarintField(2, 0)))

	for idx := 0; idx < 30; idx++ {
		payload := pbJoin(
			pbVarintField(1, 15),
			pbVarintField(4, 3),
			pbBytesField(20, pbBytesField(8, []byte(fmt.Sprintf("msg-%d", idx)))),
		)
		_, _ = db.Exec(
			`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (?, 15, 3, ?, ?, 0)`,
			idx, payload, tsMeta,
		)
	}
	_ = db.Close()

	_, _, _, sumEvents, err := readAGYSQLiteSummary(dbPath, convID, nil)
	if err != nil {
		t.Fatalf("readAGYSQLiteSummary: %v", err)
	}
	_, _, allEvents, err := readAGYSQLiteEvents(dbPath, convID)
	if err != nil {
		t.Fatalf("readAGYSQLiteEvents: %v", err)
	}
	if len(sumEvents) == 0 || len(allEvents) == 0 {
		t.Fatal("expected AGY SQLite events")
	}
	if sumEvents[0].Seq <= 1000 {
		t.Fatalf("expected bounded summary first event seq to preserve step idx (>1000), got %d", sumEvents[0].Seq)
	}
	if sumEvents[len(sumEvents)-1].Seq != allEvents[len(allEvents)-1].Seq {
		t.Fatalf("AGY summary tail seq=%d != full seq=%d",
			sumEvents[len(sumEvents)-1].Seq, allEvents[len(allEvents)-1].Seq)
	}
}

func TestAGYUnknownStepKindSkippedAndWorkspaceExtraction(t *testing.T) {
	workDir := t.TempDir()
	dbDir := t.TempDir()
	convID := uuid.NewString()
	dbPath := filepath.Join(dbDir, convID+".db")

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	_, err = db.Exec(`
		CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
		CREATE TABLE steps (
			idx INTEGER PRIMARY KEY,
			step_type INTEGER NOT NULL,
			status INTEGER NOT NULL,
			step_payload BLOB NOT NULL,
			metadata BLOB NOT NULL,
			step_format INTEGER NOT NULL
		);
	`)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID)
	tsMeta := pbBytesField(1, pbJoin(pbVarintField(1, 1796630400), pbVarintField(2, 0)))

	// Step 0: known user_message (kind 14)
	step0 := pbJoin(pbVarintField(1, 14), pbVarintField(4, 3), pbBytesField(19, pbBytesField(2, []byte("hello"))))
	// Step 1: unknown future protobuf step kind 999
	stepUnknown := pbJoin(pbVarintField(1, 999), pbVarintField(4, 3), pbBytesField(55, []byte("future-blob")))
	// Step 2: known tool_call (kind 21) with workspace path in tool arguments
	stepTool := pbJoin(pbVarintField(1, 21), pbVarintField(4, 3), pbBytesField(28, pbBytesField(26, pbBytesField(1, []byte("ok")))))
	metaTool := pbJoin(tsMeta, pbBytesField(4, pbJoin(
		pbBytesField(2, []byte("run_command")),
		pbBytesField(3, []byte(fmt.Sprintf(`{"cwd":%q}`, workDir))),
	)))
	// Step 3: known assistant_message (kind 15)
	step3 := pbJoin(pbVarintField(1, 15), pbVarintField(4, 3), pbBytesField(20, pbBytesField(8, []byte("all good"))))

	for _, r := range []struct {
		idx      int
		kind     int
		payload  []byte
		metadata []byte
	}{
		{0, 14, step0, tsMeta},
		{1, 999, stepUnknown, tsMeta},
		{2, 21, stepTool, metaTool},
		{3, 15, step3, tsMeta},
	} {
		if _, err := db.Exec(
			`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (?, ?, 3, ?, ?, 0)`,
			r.idx, r.kind, r.payload, r.metadata,
		); err != nil {
			t.Fatal(err)
		}
	}
	_ = db.Close()

	// Both readAGYSQLiteEvents and projectAGYSQLiteSummary must skip kind 999 without aborting.
	_, _, events, err := readAGYSQLiteEvents(dbPath, convID)
	if err != nil {
		t.Fatalf("readAGYSQLiteEvents with unknown step failed: %v", err)
	}
	if len(events) < 4 {
		t.Fatalf("expected known steps projected alongside unknown step, got %d events", len(events))
	}

	projects := []config.ProjectConfig{{Name: "real-proj", Path: workDir}}
	entry, ok := projectAGYSQLiteSummary(dbPath, 0, projects)
	if !ok {
		t.Fatal("expected projectAGYSQLiteSummary to succeed with unknown step")
	}
	if entry.WorkDir != workDir || entry.Project != "real-proj" {
		t.Fatalf("expected extracted WorkDir=%q Project=real-proj, got WorkDir=%q Project=%q", workDir, entry.WorkDir, entry.Project)
	}

	// Verify resolveRunWorkDir allows resuming an AGY native discovered session with valid WorkDir even outside allowlist.
	outsideDir := t.TempDir()
	mgr := NewManager(&config.NodeConfig{Projects: projects})
	resolved, err := mgr.resolveRunWorkDir(context.Background(), RunOptions{
		Engine:   protocol.EngineAGY,
		NativeID: convID,
		Project:  "agy-native",
		WorkDir:  outsideDir,
	})
	canonicalOutside, _ := filepath.EvalSymlinks(outsideDir)
	if err != nil || resolved.WorkDir != canonicalOutside {
		t.Fatalf("expected AGY native resume with valid WorkDir to succeed, got resolved=%+v err=%v", resolved, err)
	}
}

func TestAGYSlot0DetectionProbeRefreshAndResume(t *testing.T) {
	defaultHome := t.TempDir()
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_DEFAULT_HOME", defaultHome)
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_slot0_usage")

	// Create default ~/.gemini/antigravity-cli/settings.json (simulating OS keyring login with no token file).
	cliDir0 := filepath.Join(defaultHome, ".gemini", "antigravity-cli")
	if err := os.MkdirAll(cliDir0, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir0, "settings.json"), []byte(`{"theme":"dark"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	slots := ListAGYSlots()
	if len(slots) != 11 {
		t.Fatalf("expected 11 slots, got %d", len(slots))
	}
	if slots[0].Slot != 0 || !slots[0].LoggedIn || slots[0].RotationGroup != "" || slots[0].AccountHint != "默认本机 (~/.gemini)" {
		t.Fatalf("unexpected Slot 0 summary: %+v", slots[0])
	}

	// ProbeAGYSlotQuota(ctx, 0) must NOT set AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1.
	q0 := ProbeAGYSlotQuota(context.Background(), 0)
	if q0 == nil || q0.Status != "ok" || q0.Gemini5h == nil || q0.Gemini5h.Pct != 92 {
		t.Fatalf("unexpected Slot 0 quota probe: %+v", q0)
	}

	// RefreshAGYQuota(ctx, 0) refreshes Slot 0 alongside logged-in slots 1..10.
	refreshed, err := RefreshAGYQuota(context.Background(), 0)
	if err != nil {
		t.Fatalf("RefreshAGYQuota(0): %v", err)
	}
	if refreshed[0].Quota == nil || refreshed[0].Quota.Status != "ok" {
		t.Fatalf("expected RefreshAGYQuota(0) to refresh Slot 0, got %+v", refreshed[0].Quota)
	}

	// AGYAdapter.StartOrSend resuming a discovered Slot 0 session keeps slot=0 without AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1.
	t.Setenv("AGF_TEST_MODE", "agy_slot0_check")
	t.Setenv("AGY_CLI_FORCE_FILE_TOKEN_STORAGE", "1") // ensure buildAGYDefaultSlotEnv strips it
	slot0Adapter := NewAGYAdapter()
	defer slot0Adapter.Close()
	res, err := slot0Adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-slot0",
		NativeID:    "slot0-native",
		AccountSlot: 0,
		Prompt:      "resume default",
	}, nil)
	if err != nil {
		t.Fatalf("AGY Slot 0 StartOrSend failed: %v", err)
	}
	if res.AccountSlot != 0 {
		t.Fatalf("expected AccountSlot=0, got %d", res.AccountSlot)
	}
	if !strings.Contains(res.Summary, "force_file= args=acp --gemini-dir "+filepath.Join(defaultHome, ".gemini")+" --app-data-dir antigravity-acp") {
		t.Fatalf("expected Slot 0 env without AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1 and t3code default ACP args, got %q", res.Summary)
	}
	// A persisted explicit default profile takes priority over an earlier group
	// selection, including on resume. It must never consult the group's slots.
	for _, nativeID := range []string{"", "slot0-native"} {
		res, err := slot0Adapter.StartOrSend(context.Background(), RunOptions{
			SessionID: "sess-explicit-slot0-" + nativeID, NativeID: nativeID,
			AccountSlot: 0, AccountSlotExplicit: true, RotationGroup: "missing-group",
			Prompt: "keep default profile",
		}, nil)
		if err != nil || res.AccountSlot != 0 {
			t.Fatalf("explicit default profile was overridden by rotation group: result=%+v err=%v", res, err)
		}
	}
}

func TestAGYLoginManagerStartCompleteAndCancel(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_LOGIN_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_login_mock")

	mgr := NewAGYLoginManager()
	var mu sync.Mutex
	var events []protocol.AGYLoginEventPayload
	urlCh := make(chan string, 1)
	doneCh := make(chan protocol.AGYLoginEventPayload, 1)

	err := mgr.Start(context.Background(), 2, "tok-login-1", func(ev protocol.AGYLoginEventPayload) {
		mu.Lock()
		events = append(events, ev)
		mu.Unlock()
		switch ev.Event {
		case "url":
			select {
			case urlCh <- ev.URL:
			default:
			}
		case "completed", "cancelled", "error":
			select {
			case doneCh <- ev:
			default:
			}
		}
	})
	if err != nil {
		t.Fatalf("AGYLoginManager.Start failed: %v", err)
	}

	select {
	case u := <-urlCh:
		if u != "https://accounts.google.com/o/oauth2/v2/auth?client_id=test-client&state=abc123" {
			t.Fatalf("unexpected OAuth URL: %q", u)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for OAuth URL event")
	}

	// Switch AGF_TEST_MODE for RefreshAGYQuota after token write.
	t.Setenv("AGF_TEST_MODE", "agy_usage_hang")
	cliDir2, _ := AGYSlotCLIDir(2)
	if err := os.WriteFile(filepath.Join(cliDir2, "antigravity-oauth-token"), []byte(`{"id_token_email":"oauth2@example.com","access_token":"tok"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	select {
	case ev := <-doneCh:
		if ev.Event != "completed" || ev.Email != "oauth2@example.com" || len(ev.AGYSlots) != 11 {
			t.Fatalf("unexpected completed login event: %+v", ev)
		}
		if ev.AGYSlots[2].Quota == nil || ev.AGYSlots[2].Quota.Status != "ok" {
			t.Fatalf("expected refreshed quota on slot 2 in completed event, got %+v", ev.AGYSlots[2].Quota)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for completed login event")
	}

	// Cancel test on slot 3
	t.Setenv("AGF_TEST_MODE", "agy_login_mock")
	urlCh2 := make(chan string, 1)
	cancelDone := make(chan protocol.AGYLoginEventPayload, 1)
	if err := mgr.Start(context.Background(), 3, "tok-cancel-1", func(ev protocol.AGYLoginEventPayload) {
		switch ev.Event {
		case "url":
			select {
			case urlCh2 <- ev.URL:
			default:
			}
		case "cancelled", "completed", "error":
			select {
			case cancelDone <- ev:
			default:
			}
		}
	}); err != nil {
		t.Fatalf("AGYLoginManager.Start cancel test failed: %v", err)
	}
	<-urlCh2
	if !mgr.Cancel("tok-cancel-1") {
		t.Fatal("expected Cancel(tok-cancel-1) to return true")
	}
	select {
	case ev := <-cancelDone:
		if ev.Event != "cancelled" {
			t.Fatalf("expected cancelled event, got %+v", ev)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for cancelled event")
	}
}

func TestSyncerPeriodicAndPostTurnAGYQuotaRefresh(t *testing.T) {
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("AGF_CLAUDE_HOME", t.TempDir())
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing.json"))

	mgr := NewManager(&config.NodeConfig{})
	syncer := NewSyncer(mgr, "node-1", func(protocol.SessionSyncPayload) {})

	var calls atomic.Int32
	var avail atomic.Bool
	syncer.agyAvailableFn = func() bool { return avail.Load() }
	syncer.refreshAGYQuotaFn = func(_ context.Context, _ int) ([]protocol.AGYSlotSummary, error) {
		calls.Add(1)
		return ListAGYSlots(), nil
	}

	// 1. Skips when agy is unavailable.
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if calls.Load() != 0 {
		t.Fatalf("expected 0 refresh calls when agy unavailable, got %d", calls.Load())
	}

	// 2. Skips when agy is available but no slot is logged in.
	avail.Store(true)
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if calls.Load() != 0 {
		t.Fatalf("expected 0 refresh calls when no slot logged in, got %d", calls.Load())
	}

	// 3. Refreshes when a slot is logged in.
	cliDir1, _ := AGYSlotCLIDir(1)
	if err := os.MkdirAll(cliDir1, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(cliDir1, "antigravity-oauth-token"), []byte(`{"id_token_email":"a@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	syncer.refreshPeriodicAGYQuotas(context.Background())
	if calls.Load() != 1 {
		t.Fatalf("expected 1 periodic refresh call when logged in, got %d", calls.Load())
	}

	// 4. Post-turn refresh is debounced within 30s.
	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	deadline := time.Now().Add(2 * time.Second)
	for calls.Load() < 2 && time.Now().Before(deadline) {
		time.Sleep(10 * time.Millisecond)
	}
	if calls.Load() != 2 {
		t.Fatalf("expected post-turn refresh call, got %d", calls.Load())
	}
	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	time.Sleep(50 * time.Millisecond)
	if calls.Load() != 2 {
		t.Fatalf("expected second TriggerPostTurnAGYQuotaRefresh within 30s to be debounced, got %d", calls.Load())
	}
}

func TestSyncerWaitsForPostTurnQuotaRefreshOnShutdown(t *testing.T) {
	syncer := NewSyncer(nil, "node-sync-shutdown", nil)
	syncer.SetInterval(time.Hour)
	started := make(chan struct{})
	release := make(chan struct{})
	var refreshCalls atomic.Int32
	syncer.agyAvailableFn = func() bool { return true }
	syncer.refreshAGYQuotaFn = func(ctx context.Context, slot int) ([]protocol.AGYSlotSummary, error) {
		refreshCalls.Add(1)
		close(started)
		<-release
		return nil, nil
	}

	runCtx, cancel := context.WithCancel(context.Background())
	runDone := make(chan error, 1)
	go func() { runDone <- syncer.Run(runCtx) }()

	deadline := time.Now().Add(2 * time.Second)
	for {
		syncer.mu.Lock()
		running := syncer.runCtx == runCtx
		syncer.mu.Unlock()
		if running || time.Now().After(deadline) {
			break
		}
		time.Sleep(time.Millisecond)
	}
	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	select {
	case <-started:
	case <-time.After(2 * time.Second):
		cancel()
		t.Fatal("post-turn quota refresh did not start")
	}

	cancel()
	select {
	case err := <-runDone:
		t.Fatalf("Syncer.Run returned before post-turn refresh drained: %v", err)
	case <-time.After(50 * time.Millisecond):
	}
	close(release)
	select {
	case err := <-runDone:
		if err != nil {
			t.Fatalf("Syncer.Run returned error: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("Syncer.Run did not return after post-turn refresh was released")
	}
	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	time.Sleep(50 * time.Millisecond)
	if got := refreshCalls.Load(); got != 1 {
		t.Fatalf("post-turn trigger after Syncer shutdown started a new refresh: calls=%d", got)
	}
}

func TestSyncerRejectsConcurrentRunWithoutResettingLifecycle(t *testing.T) {
	syncer := NewSyncer(nil, "node-sync-concurrent-run", nil)
	syncer.SetInterval(time.Hour)

	firstCtx, cancelFirst := context.WithCancel(context.Background())
	defer cancelFirst()
	firstDone := make(chan error, 1)
	go func() { firstDone <- syncer.Run(firstCtx) }()

	deadline := time.Now().Add(2 * time.Second)
	for {
		syncer.mu.Lock()
		firstRunning := syncer.runCtx == firstCtx
		syncer.mu.Unlock()
		if firstRunning || time.Now().After(deadline) {
			break
		}
		time.Sleep(time.Millisecond)
	}
	syncer.mu.Lock()
	firstRunning := syncer.runCtx == firstCtx
	syncer.mu.Unlock()
	if !firstRunning {
		t.Fatal("first Syncer.Run did not become active")
	}

	secondCtx, cancelSecond := context.WithCancel(context.Background())
	defer cancelSecond()
	if err := syncer.Run(secondCtx); !errors.Is(err, ErrSyncerAlreadyRunning) {
		t.Fatalf("concurrent Syncer.Run error = %v, want %v", err, ErrSyncerAlreadyRunning)
	}

	// The rejected call must not replace the first run's context or close its
	// post-turn admission gate. A trigger remains accepted while the first run
	// is active and is drained when that run shuts down.
	var refreshCalls atomic.Int32
	syncer.agyAvailableFn = func() bool { return true }
	syncer.refreshAGYQuotaFn = func(context.Context, int) ([]protocol.AGYSlotSummary, error) {
		refreshCalls.Add(1)
		return nil, nil
	}
	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	deadline = time.Now().Add(2 * time.Second)
	for refreshCalls.Load() == 0 && time.Now().Before(deadline) {
		time.Sleep(time.Millisecond)
	}
	if refreshCalls.Load() != 1 {
		t.Fatalf("post-turn refresh calls = %d, want 1", refreshCalls.Load())
	}

	cancelFirst()
	select {
	case err := <-firstDone:
		if err != nil {
			t.Fatalf("first Syncer.Run returned error: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("first Syncer.Run did not stop")
	}

	syncer.TriggerPostTurnAGYQuotaRefresh(1)
	time.Sleep(25 * time.Millisecond)
	if got := refreshCalls.Load(); got != 1 {
		t.Fatalf("post-turn trigger after shutdown started a refresh: calls=%d", got)
	}
}
