package agents

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func TestAGYDiscoverSkipsNoiseDirs(t *testing.T) {
	nativeHome := t.TempDir()
	t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())

	convDir := filepath.Join(nativeHome, "conversations")
	if err := os.MkdirAll(convDir, 0o755); err != nil {
		t.Fatal(err)
	}
	convID := uuid.NewString()
	dbPath := filepath.Join(convDir, convID+".db")
	createAGYSQLiteFixture(t, dbPath, filepath.Join(nativeHome, "conversation_summaries.db"), convID)

	validJSONL := filepath.Join(convDir, "agy-valid.jsonl")
	if err := os.WriteFile(validJSONL, []byte(
		mustJSONLine(map[string]any{"session_id": "agy-valid", "kind": "user_message", "text": "valid conv"})+"\n",
	), 0o644); err != nil {
		t.Fatal(err)
	}

	// Noise directories that must be skipped during discovery.
	for _, dirName := range []string{"brain", "builtin", "implicit", "cache", "logs"} {
		noiseDir := filepath.Join(nativeHome, dirName)
		if err := os.MkdirAll(noiseDir, 0o755); err != nil {
			t.Fatal(err)
		}
		noiseID := uuid.NewString()
		createAGYSQLiteFixture(t, filepath.Join(noiseDir, noiseID+".db"), filepath.Join(noiseDir, "conversation_summaries.db"), noiseID)
		if err := os.WriteFile(filepath.Join(noiseDir, "noise-"+dirName+".jsonl"), []byte(
			mustJSONLine(map[string]any{"session_id": "noise-" + dirName, "kind": "user_message", "text": "should skip"})+"\n",
		), 0o644); err != nil {
			t.Fatal(err)
		}
	}

	adapter := NewAGYAdapter()
	entries, err := adapter.DiscoverSessions(context.Background(), nil)
	if err != nil {
		t.Fatalf("DiscoverSessions failed: %v", err)
	}

	gotIDs := make(map[string]bool, len(entries))
	for _, e := range entries {
		gotIDs[e.NativeID] = true
	}
	if len(gotIDs) != 2 || !gotIDs[convID] || !gotIDs["agy-valid"] {
		t.Fatalf("expected only {%s, agy-valid}, got %+v", convID, gotIDs)
	}

	hist, err := adapter.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID: "s-agy",
		NativeID:  convID,
		Engine:    protocol.EngineAGY,
		Limit:     10,
	}, "")
	if err != nil || len(hist.Events) == 0 {
		t.Fatalf("ReadHistory failed: %v (events=%d)", err, len(hist.Events))
	}
}

func TestClaudeDiscoverSkipsSubagents(t *testing.T) {
	claudeHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)

	projDir := filepath.Join(claudeHome, "projects", "demo")
	subDir := filepath.Join(projDir, "subagents")
	nestedSubDir := filepath.Join(projDir, "main-sess", "subagents")
	for _, dir := range []string{projDir, subDir, nestedSubDir} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}

	mainLine := mustJSONLine(map[string]any{
		"sessionId": "main-sess",
		"cwd":       projDir,
		"timestamp": "2026-12-07T08:00:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "main prompt"},
	}) + "\n"
	if err := os.WriteFile(filepath.Join(projDir, "main-sess.jsonl"), []byte(mainLine), 0o644); err != nil {
		t.Fatal(err)
	}

	subLine := mustJSONLine(map[string]any{
		"sessionId": "sub-sess-1",
		"cwd":       projDir,
		"timestamp": "2026-12-07T08:01:00Z",
		"type":      "user",
		"message":   map[string]any{"role": "user", "content": "subagent prompt"},
	}) + "\n"
	if err := os.WriteFile(filepath.Join(subDir, "sub-sess-1.jsonl"), []byte(subLine), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(nestedSubDir, "agent-2.jsonl"), []byte(subLine), 0o644); err != nil {
		t.Fatal(err)
	}

	entries, err := NewClaudeAdapter().DiscoverSessions(context.Background(), nil)
	if err != nil {
		t.Fatalf("DiscoverSessions failed: %v", err)
	}
	if len(entries) != 1 || entries[0].NativeID != "main-sess" {
		t.Fatalf("expected only main-sess, got %+v", entries)
	}
}

func TestReadJSONLHeadTailLargeFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "large.jsonl")
	f, err := os.Create(path)
	if err != nil {
		t.Fatal(err)
	}

	// Head lines (>64 KiB total comes from middle lines).
	headLines := []map[string]any{
		{"sessionId": "head-sess-1", "cwd": "/work/head-repo", "type": "user", "marker": "head-1"},
		{"type": "assistant", "marker": "head-2", "text": "early reply"},
	}
	for _, obj := range headLines {
		_, _ = f.WriteString(mustJSONLine(obj) + "\n")
	}

	// Middle padding (>512 KiB so head=64 KiB and tail=128 KiB skip the middle).
	pad := strings.Repeat("m", 4000)
	middleCount := 0
	for i := 0; i < 160; i++ {
		middleCount++
		_, _ = f.WriteString(mustJSONLine(map[string]any{
			"type":   "assistant",
			"marker": fmt.Sprintf("middle-%d", i),
			"text":   pad,
		}) + "\n")
	}

	// Tail lines, including a single >64 KiB line to verify bufio.Reader handles oversized lines.
	largeTailText := strings.Repeat("t", 72*1024)
	tailLines := []map[string]any{
		{"type": "assistant", "marker": "tail-large", "text": largeTailText},
		{"type": "assistant", "marker": "tail-final", "text": "done"},
	}
	for _, obj := range tailLines {
		_, _ = f.WriteString(mustJSONLine(obj) + "\n")
	}
	if err := f.Close(); err != nil {
		t.Fatal(err)
	}

	info, err := os.Stat(path)
	if err != nil {
		t.Fatal(err)
	}
	if info.Size() <= 512*1024 {
		t.Fatalf("expected fixture > 512 KiB, got %d", info.Size())
	}

	var gotSessionID, gotCWD string
	markers := make(map[string]bool)
	visited := 0
	err = readJSONLHeadTail(path, discoveryHeadBytes, discoveryTailBytes, func(_ int, obj map[string]any) {
		visited++
		if sid := extractString(obj, "sessionId"); sid != "" && gotSessionID == "" {
			gotSessionID = sid
		}
		if cwd := extractString(obj, "cwd"); cwd != "" && gotCWD == "" {
			gotCWD = cwd
		}
		if m := extractString(obj, "marker"); m != "" {
			markers[m] = true
		}
	})
	if err != nil {
		t.Fatalf("readJSONLHeadTail failed: %v", err)
	}

	if gotSessionID != "head-sess-1" || gotCWD != "/work/head-repo" {
		t.Fatalf("expected head sessionId/cwd, got sessionId=%q cwd=%q", gotSessionID, gotCWD)
	}
	if !markers["head-1"] || !markers["tail-large"] || !markers["tail-final"] {
		t.Fatalf("missing expected head/tail markers: head-1=%v tail-large=%v tail-final=%v",
			markers["head-1"], markers["tail-large"], markers["tail-final"])
	}
	if markers["middle-80"] {
		t.Fatal("expected middle-80 to be skipped by head+tail read")
	}
	if visited >= middleCount {
		t.Fatalf("expected visited lines (%d) < middle lines (%d)", visited, middleCount)
	}
}

func TestCollectRecentFilesEnforcesMaxFilesAndMaxAge(t *testing.T) {
	root := t.TempDir()
	now := time.Now()

	writeWithAge := func(rel string, age time.Duration) string {
		full := filepath.Join(root, rel)
		if err := os.MkdirAll(filepath.Dir(full), 0o755); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(full, []byte("{}\n"), 0o644); err != nil {
			t.Fatal(err)
		}
		ts := now.Add(-age)
		if err := os.Chtimes(full, ts, ts); err != nil {
			t.Fatal(err)
		}
		return full
	}

	fNewest := writeWithAge("s1.jsonl", 1*time.Minute)
	fSecond := writeWithAge("nested/s2.jsonl", 2*time.Minute)
	fThird := writeWithAge("nested/s3.jsonl", 3*time.Minute)
	_ = writeWithAge("s4.jsonl", 4*time.Minute)
	_ = writeWithAge("s5.jsonl", 5*time.Minute)
	_ = writeWithAge("stale.jsonl", 20*24*time.Hour)
	_ = writeWithAge("ignore.txt", 30*time.Second)
	_ = writeWithAge(".git/hidden.jsonl", 10*time.Second)
	_ = writeWithAge("node_modules/pkg.jsonl", 10*time.Second)
	_ = writeWithAge("skipme/sub.jsonl", 10*time.Second)

	got := collectRecentFiles(
		context.Background(),
		root,
		[]string{".jsonl"},
		map[string]bool{"skipme": true},
		3,
		14*24*time.Hour,
	)
	if len(got) != 3 {
		t.Fatalf("expected 3 files, got %d (%v)", len(got), got)
	}
	if got[0] != fNewest || got[1] != fSecond || got[2] != fThird {
		t.Fatalf("unexpected order or files:\ngot:  %v\nwant: [%s %s %s]", got, fNewest, fSecond, fThird)
	}

	t.Setenv("AGF_DISCOVERY_MAX_AGE_DAYS", "3")
	if d := discoveryMaxAge(); d != 3*24*time.Hour {
		t.Fatalf("expected 72h from env override, got %v", d)
	}
	t.Setenv("AGF_DISCOVERY_MAX_AGE_DAYS", "invalid")
	if d := discoveryMaxAge(); d != defaultDiscoveryMaxAge {
		t.Fatalf("expected default %v for invalid env, got %v", defaultDiscoveryMaxAge, d)
	}
}

func TestCachedSessionParsePartialEviction(t *testing.T) {
	sessionParseMu.Lock()
	origCache := sessionParseCache
	origSeq := sessionParseAccessSeq
	sessionParseCache = make(map[sessionParseCacheKey]sessionParseCacheValue)
	sessionParseAccessSeq = 0
	sessionParseMu.Unlock()

	t.Cleanup(func() {
		sessionParseMu.Lock()
		sessionParseCache = origCache
		sessionParseAccessSeq = origSeq
		sessionParseMu.Unlock()
	})

	dir := t.TempDir()
	hotPath := filepath.Join(dir, "hot.jsonl")
	triggerPath := filepath.Join(dir, "trigger.jsonl")
	if err := os.WriteFile(hotPath, []byte("{\"a\":1}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(triggerPath, []byte("{\"b\":2}\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	hotParses := 0
	hotParseFn := func() (protocol.SessionSyncEntry, bool) {
		hotParses++
		return protocol.SessionSyncEntry{NativeID: "hot-1", Engine: protocol.EngineClaudeCode}, true
	}

	if _, ok := cachedSessionParse(hotPath, 0, nil, hotParseFn); !ok || hotParses != 1 {
		t.Fatalf("expected initial parse of hot entry, ok=%v parses=%d", ok, hotParses)
	}

	// Pre-populate cache up to maxSessionParseEntries with older cold entries.
	sessionParseMu.Lock()
	for i := 0; i < maxSessionParseEntries-1; i++ {
		sessionParseAccessSeq++
		sessionParseCache[sessionParseCacheKey{path: fmt.Sprintf("cold-%d.jsonl", i), slot: 0}] = sessionParseCacheValue{
			size:       10,
			ok:         true,
			lastAccess: sessionParseAccessSeq,
		}
	}
	sessionParseMu.Unlock()

	// Access hot entry again so its lastAccess becomes newest (> all cold entries).
	if _, ok := cachedSessionParse(hotPath, 0, nil, hotParseFn); !ok || hotParses != 1 {
		t.Fatalf("expected cache hit for hot entry, ok=%v parses=%d", ok, hotParses)
	}

	// Inserting a new entry at capacity triggers 25% eviction, not full wipe.
	if _, ok := cachedSessionParse(triggerPath, 0, nil, func() (protocol.SessionSyncEntry, bool) {
		return protocol.SessionSyncEntry{NativeID: "trigger-1", Engine: protocol.EngineClaudeCode}, true
	}); !ok {
		t.Fatal("expected trigger entry to parse cleanly")
	}

	sessionParseMu.Lock()
	cacheLen := len(sessionParseCache)
	_, hotStillPresent := sessionParseCache[sessionParseCacheKey{path: hotPath, slot: 0}]
	sessionParseMu.Unlock()

	wantMinLen := maxSessionParseEntries - maxSessionParseEntries/4
	if cacheLen < wantMinLen {
		t.Fatalf("expected partial eviction leaving >= %d entries, got %d", wantMinLen, cacheLen)
	}
	if !hotStillPresent {
		t.Fatal("expected hot entry to survive 25% oldest eviction")
	}

	// Subsequent lookup on hot entry must still hit cache.
	if _, ok := cachedSessionParse(hotPath, 0, nil, hotParseFn); !ok || hotParses != 1 {
		t.Fatalf("expected hot entry cache hit after eviction, ok=%v parses=%d", ok, hotParses)
	}
}

func TestSyncOnceTruncatesOversizedPayload(t *testing.T) {
	claudeHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", t.TempDir())
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))

	projDir := filepath.Join(claudeHome, "projects", "demo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}
	hugeOutput := "sk-ant-api03-secretvalue1234567890 " + strings.Repeat("x", 16*1024)
	lines := strings.Join([]string{
		mustJSONLine(map[string]any{
			"sessionId": "cl-huge",
			"cwd":       projDir,
			"timestamp": "2026-12-07T08:00:00Z",
			"type":      "user",
			"message":   map[string]any{"role": "user", "content": "run tool"},
		}),
		mustJSONLine(map[string]any{
			"sessionId": "cl-huge",
			"cwd":       projDir,
			"timestamp": "2026-12-07T08:00:01Z",
			"type":      "user",
			"message": map[string]any{
				"role": "user",
				"content": []any{
					map[string]any{"type": "tool_result", "tool_use_id": "call-big", "content": hugeOutput},
				},
			},
		}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(projDir, "cl-huge.jsonl"), []byte(lines), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{})
	var emitted protocol.SessionSyncPayload
	syncer := NewSyncer(mgr, "node-1", func(p protocol.SessionSyncPayload) {
		emitted = p
	})
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected SyncOnce to emit payload")
	}
	if len(emitted.Sessions) != 1 || len(emitted.Sessions[0].RecentEvents) < 2 {
		t.Fatalf("expected session with recent events, got %+v", emitted.Sessions)
	}
	lastPayload := emitted.Sessions[0].RecentEvents[len(emitted.Sessions[0].RecentEvents)-1].Payload
	if len(lastPayload) > maxSyncEventPayloadBytes {
		t.Fatalf("expected truncated payload <= %d bytes, got %d", maxSyncEventPayloadBytes, len(lastPayload))
	}
	if strings.Contains(string(lastPayload), "sk-ant-api03-secretvalue1234567890") {
		t.Fatalf("secret leaked in truncated payload: %s", string(lastPayload))
	}
	var summary struct {
		Truncated bool   `json:"truncated"`
		Preview   string `json:"preview"`
	}
	if err := json.Unmarshal(lastPayload, &summary); err != nil {
		t.Fatalf("unmarshal truncated payload: %v (%s)", err, string(lastPayload))
	}
	if !summary.Truncated || !strings.Contains(summary.Preview, "[REDACTED]") {
		t.Fatalf("unexpected truncated payload summary: %+v", summary)
	}
}

func TestProjectAGYSQLiteSummaryBoundedTailAndOversizedBlob(t *testing.T) {
	dir := t.TempDir()
	convID := uuid.NewString()
	dbPath := filepath.Join(dir, convID+".db")

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()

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
	if _, err := db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID); err != nil {
		t.Fatal(err)
	}

	tsMeta := pbBytesField(1, pbJoin(pbVarintField(1, uint64(time.Now().Unix())), pbVarintField(2, 0)))
	oversizedMeta := pbJoin(tsMeta, pbBytesField(99, []byte(strings.Repeat("m", 70*1024))))

	for idx := 0; idx < 50; idx++ {
		stepType := 15
		var payload []byte
		meta := tsMeta

		switch idx {
		case 0:
			stepType = 14
			payload = pbJoin(
				pbVarintField(1, 14),
				pbVarintField(4, 3),
				pbBytesField(19, pbBytesField(2, []byte("early-user-0"))),
			)
		case 45:
			// >256 KiB payload must be skipped cleanly by readAGYSQLiteSummary without failing.
			payload = pbJoin(
				pbVarintField(1, 15),
				pbVarintField(4, 3),
				pbBytesField(20, pbBytesField(8, []byte(strings.Repeat("z", 300*1024)))),
			)
		case 46:
			// >64 KiB metadata becomes NULL in summary query; projecting with nil metadata must succeed.
			meta = oversizedMeta
			payload = pbJoin(
				pbVarintField(1, 15),
				pbVarintField(4, 3),
				pbBytesField(20, pbBytesField(8, []byte("step-msg-46"))),
			)
		case 48:
			stepType = 14
			payload = pbJoin(
				pbVarintField(1, 14),
				pbVarintField(4, 3),
				pbBytesField(19, pbBytesField(2, []byte("tail-user-48"))),
			)
		case 49:
			payload = pbJoin(
				pbVarintField(1, 15),
				pbVarintField(4, 3),
				pbBytesField(20, pbBytesField(8, []byte("tail-assistant-49"))),
			)
		default:
			payload = pbJoin(
				pbVarintField(1, 15),
				pbVarintField(4, 3),
				pbBytesField(20, pbBytesField(8, []byte(fmt.Sprintf("step-msg-%d", idx)))),
			)
		}

		if _, err := db.Exec(
			`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (?, ?, ?, ?, ?, 0)`,
			idx, stepType, 3, payload, meta,
		); err != nil {
			t.Fatal(err)
		}
	}

	entry, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
	if !ok {
		t.Fatal("expected projectAGYSQLiteSummary to succeed")
	}
	if entry.NativeID != convID {
		t.Fatalf("NativeID = %q, want %q", entry.NativeID, convID)
	}
	if entry.Status != protocol.StatusIdle {
		t.Fatalf("Status = %q, want idle", entry.Status)
	}
	if entry.Title != "tail-user-48" {
		t.Fatalf("Title = %q, want %q (from tail user_message)", entry.Title, "tail-user-48")
	}
	if len(entry.RecentEvents) == 0 || len(entry.RecentEvents) > 10 {
		t.Fatalf("expected 1..10 recent events, got %d", len(entry.RecentEvents))
	}

	var texts []string
	for _, ev := range entry.RecentEvents {
		var body map[string]any
		if json.Unmarshal(ev.Payload, &body) == nil {
			if txt := extractString(body, "text"); txt != "" {
				texts = append(texts, txt)
			}
		}
	}
	joined := strings.Join(texts, "\n")
	if strings.Contains(joined, "early-user-0") || strings.Contains(joined, "step-msg-10") {
		t.Fatalf("expected early steps outside 12-step tail to be excluded, got:\n%s", joined)
	}
	if strings.Contains(joined, strings.Repeat("z", 100)) {
		t.Fatal("expected oversized step 45 payload to be skipped")
	}
	if !strings.Contains(joined, "step-msg-46") {
		t.Fatalf("expected step-msg-46 (with nil oversized metadata) to project cleanly, got:\n%s", joined)
	}
	idx48 := strings.Index(joined, "tail-user-48")
	idx49 := strings.Index(joined, "tail-assistant-49")
	if idx48 < 0 || idx49 < 0 || idx48 >= idx49 {
		t.Fatalf("expected ascending tail events tail-user-48 before tail-assistant-49, got:\n%s", joined)
	}

	// Mark an earlier step (outside the 12-step tail, before completed step 49 planner_response)
	// as active (status=2) -> must remain StatusIdle (turn-scoped).
	if _, err := db.Exec(`UPDATE steps SET status = 2 WHERE idx = 2`); err != nil {
		t.Fatal(err)
	}
	orphanedEntry, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
	if !ok {
		t.Fatal("expected projectAGYSQLiteSummary to succeed with orphaned historical step")
	}
	if orphanedEntry.Status != protocol.StatusIdle {
		t.Fatalf("Status = %q, want %q when only pre-planner historical step is active", orphanedEntry.Status, protocol.StatusIdle)
	}

	// Add a post-planner active tool step (idx=50, step_type=132, status=2) -> must report StatusRunning.
	postPlannerPayload := pbJoin(pbVarintField(1, 132), pbVarintField(4, 2))
	if _, err := db.Exec(
		`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (50, 132, 2, ?, ?, 0)`,
		postPlannerPayload, tsMeta,
	); err != nil {
		t.Fatal(err)
	}
	runningEntry, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
	if !ok {
		t.Fatal("expected projectAGYSQLiteSummary to succeed with post-planner active step")
	}
	if runningEntry.Status != protocol.StatusRunning {
		t.Fatalf("Status = %q, want %q when post-planner step is active", runningEntry.Status, protocol.StatusRunning)
	}

	// Remove post-planner step and mark planner_response (idx=49) as generating (status=8) -> must report StatusRunning.
	if _, err := db.Exec(`DELETE FROM steps WHERE idx = 50`); err != nil {
		t.Fatal(err)
	}
	generatingPayload := pbJoin(
		pbVarintField(1, 15),
		pbVarintField(4, 8),
		pbBytesField(20, pbBytesField(8, []byte("tail-assistant-49"))),
	)
	if _, err := db.Exec(`UPDATE steps SET status = 8, step_payload = ? WHERE idx = 49`, generatingPayload); err != nil {
		t.Fatal(err)
	}
	generatingEntry, ok := projectAGYSQLiteSummary(dbPath, 0, nil)
	if !ok {
		t.Fatal("expected projectAGYSQLiteSummary to succeed with generating planner step")
	}
	if generatingEntry.Status != protocol.StatusRunning {
		t.Fatalf("Status = %q, want %q when planner step is generating", generatingEntry.Status, protocol.StatusRunning)
	}
}
