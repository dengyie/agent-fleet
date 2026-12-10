package agents

import (
	"database/sql"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestJSONLHistoryPagesUseExactBoundedSourceContinuation(t *testing.T) {
	path := filepath.Join(t.TempDir(), "native-session.jsonl")
	var fixture strings.Builder
	for i := 0; i < 5; i++ {
		fixture.WriteString(fmt.Sprintf("{\"type\":\"user_message\",\"text\":\"line-%d\"}\n", i))
	}
	if err := os.WriteFile(path, []byte(fixture.String()), 0o600); err != nil {
		t.Fatal(err)
	}
	parse := func(p, sessionID string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseGenericJSONLEventsWithReader(p, sessionID, readFn)
	}
	first, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2}, parse)
	if err != nil {
		t.Fatal(err)
	}
	if !first.HasMore || first.HistoryQuality != "exact" || first.NextSourceCursor == "" || len(first.Events) != 2 {
		t.Fatalf("first page metadata/events = %+v", first)
	}
	if got := historyPageText(t, first.Events); got != "line-3,line-4" {
		t.Fatalf("first page text = %s", got)
	}
	volume := filepath.VolumeName(path)
	if strings.Contains(first.NextSourceCursor, "/") || volume != "" && strings.Contains(first.NextSourceCursor, volume) || strings.Contains(first.NextSourceCursor, "native-session") {
		t.Fatalf("continuation leaks source identity: %q", first.NextSourceCursor)
	}
	second, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2, SourceBeforeCursor: first.NextSourceCursor}, parse)
	if err != nil {
		t.Fatal(err)
	}
	if !second.HasMore || second.HistoryQuality != "exact" || len(second.Events) != 2 {
		t.Fatalf("second page metadata/events = %+v", second)
	}
	if got := historyPageText(t, second.Events); got != "line-1,line-2" {
		t.Fatalf("second page text = %s", got)
	}
	if first.Events[0].EventID == second.Events[0].EventID || first.Events[0].Seq == second.Events[0].Seq {
		t.Fatalf("source event identities/offsets collided across pages: first=%+v second=%+v", first.Events[0], second.Events[0])
	}
	third, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2, SourceBeforeCursor: second.NextSourceCursor}, parse)
	if err != nil {
		t.Fatal(err)
	}
	if third.HasMore || third.HistoryQuality != "complete" || historyPageText(t, third.Events) != "line-0" {
		t.Fatalf("third page metadata/events = %+v / %s", third, historyPageText(t, third.Events))
	}
}

func TestJSONLHistoryContinuationSurvivesAppendAndRejectsWrongSource(t *testing.T) {
	path := filepath.Join(t.TempDir(), "native-session.jsonl")
	if err := os.WriteFile(path, []byte("{\"type\":\"user_message\",\"text\":\"old-1\"}\n{\"type\":\"user_message\",\"text\":\"old-2\"}\n{\"type\":\"user_message\",\"text\":\"new\"}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	parse := func(p, sessionID string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseGenericJSONLEventsWithReader(p, sessionID, readFn)
	}
	first, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 1}, parse)
	if err != nil {
		t.Fatal(err)
	}
	if !first.HasMore {
		t.Fatalf("expected continuation, got %+v", first)
	}
	file, err := os.OpenFile(path, os.O_APPEND|os.O_WRONLY, 0)
	if err != nil {
		t.Fatal(err)
	}
	_, _ = file.WriteString("{\"type\":\"user_message\",\"text\":\"later\"}\n")
	_ = file.Close()
	page, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2, SourceBeforeCursor: first.NextSourceCursor}, parse)
	if err != nil {
		t.Fatalf("append invalidated an earlier page boundary: %v", err)
	}
	if got := historyPageText(t, page.Events); got != "old-1,old-2" {
		t.Fatalf("continuation after append = %s", got)
	}
	if _, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2, SourceBeforeCursor: "j1.deadbeefdeadbeef.1.1.1"}, parse); err == nil {
		t.Fatal("wrong source fingerprint accepted")
	}
	if _, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 2, SourceBeforeCursor: "/private/session.jsonl"}, parse); err == nil {
		t.Fatal("path-shaped continuation accepted")
	}
}

func TestJSONLHistoryContinuationPagesSameLineEventsAndCapsSourceRows(t *testing.T) {
	t.Run("same-line event ordinals", func(t *testing.T) {
		path := filepath.Join(t.TempDir(), "native-session.jsonl")
		data := "{\"type\":\"user\",\"message\":{\"content\":\"older\"}}\n" +
			"{\"type\":\"assistant\",\"message\":{\"content\":[{\"type\":\"text\",\"text\":\"answer\"},{\"type\":\"thinking\",\"thinking\":\"reason\"}]}}\n"
		if err := os.WriteFile(path, []byte(data), 0o600); err != nil {
			t.Fatal(err)
		}
		parse := func(p, sessionID string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
			return parseClaudeEventsWithReader(p, sessionID, readFn)
		}
		page, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 1}, parse)
		if err != nil || len(page.Events) != 1 || page.Events[0].Kind != "thinking" || !page.HasMore {
			t.Fatalf("same-line first page=%+v err=%v", page, err)
		}
		cursor := page.NextSourceCursor
		var got []string
		for n := 0; cursor != "" && n < 4; n++ {
			page, err = readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 1, SourceBeforeCursor: cursor}, parse)
			if err != nil {
				t.Fatal(err)
			}
			for _, event := range page.Events {
				got = append(got, event.Kind)
			}
			if page.HasMore {
				cursor = page.NextSourceCursor
			} else {
				cursor = ""
			}
		}
		if strings.Join(got, ",") != "assistant_message,user_message" {
			t.Fatalf("same-line continuation kinds = %v", got)
		}
	})

	t.Run("source row bound", func(t *testing.T) {
		path := filepath.Join(t.TempDir(), "native-session.jsonl")
		var data strings.Builder
		for i := 0; i < 250; i++ {
			data.WriteString(fmt.Sprintf("{\"type\":\"user_message\",\"text\":\"line-%d\"}\n", i))
		}
		if err := os.WriteFile(path, []byte(data.String()), 0o600); err != nil {
			t.Fatal(err)
		}
		parse := func(p, sessionID string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
			return parseGenericJSONLEventsWithReader(p, sessionID, readFn)
		}
		cursor := ""
		seen := map[string]bool{}
		pageCount := 0
		for pages := 0; pages < 10; pages++ {
			page, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 200, SourceBeforeCursor: cursor}, parse)
			if err != nil {
				t.Fatal(err)
			}
			pageCount++
			if len(page.Events) > maxHistorySourceLines {
				t.Fatalf("one bounded source page returned %d events", len(page.Events))
			}
			for _, event := range page.Events {
				var payload map[string]any
				if err := json.Unmarshal(event.Payload, &payload); err != nil {
					t.Fatal(err)
				}
				text := payload["text"].(string)
				if seen[text] {
					t.Fatalf("source row repeated across pages: %q", text)
				}
				seen[text] = true
			}
			if !page.HasMore {
				break
			}
			if page.NextSourceCursor == "" || page.HistoryQuality != "exact" {
				t.Fatalf("page with more rows lacks exact continuation: %+v", page)
			}
			cursor = page.NextSourceCursor
		}
		if len(seen) != 250 {
			t.Fatalf("bounded page sequence recovered %d/250 rows in %d pages", len(seen), pageCount)
		}
	})
}

func TestCursorModeDoesNotAskForLegacyUnboundedHistoryWithoutSourceCursor(t *testing.T) {
	path := filepath.Join(t.TempDir(), "native-session.jsonl")
	if err := os.WriteFile(path, []byte("{\"type\":\"user_message\",\"text\":\"a\"}\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	parse := func(p, sessionID string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseGenericJSONLEventsWithReader(p, sessionID, readFn)
	}
	page, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 10, BeforeSeq: 20}, parse)
	if err != nil {
		t.Fatal(err)
	}
	if page.HistoryQuality != "partial" || page.HasMore || len(page.Events) != 0 {
		t.Fatalf("legacy sequence hint was incorrectly treated as exact: %+v", page)
	}
}

func TestAGYSQLiteHistoryPagesUseStepAndEventOrdinalContinuation(t *testing.T) {
	conversationID := "123e4567-e89b-12d3-a456-426614174000"
	path := filepath.Join(t.TempDir(), conversationID+".db")
	db, err := sql.Open("sqlite", path)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`
		CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
		CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER NOT NULL, status INTEGER NOT NULL, step_payload BLOB NOT NULL, metadata BLOB NOT NULL, step_format INTEGER NOT NULL);
	`); err != nil {
		db.Close()
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, conversationID); err != nil {
		db.Close()
		t.Fatal(err)
	}
	metadata := pbBytesField(1, pbJoin(pbVarintField(1, 1796630400), pbVarintField(2, 0)))
	for idx := 0; idx < 5; idx++ {
		kind, bodyField, text := 15, 20, fmt.Sprintf("turn-%d", idx)
		if idx%2 == 0 {
			kind, bodyField = 14, 19
		}
		payload := pbJoin(pbVarintField(1, uint64(kind)), pbVarintField(4, 3), pbBytesField(uint64(bodyField), pbBytesField(2, []byte(text))))
		if kind == 15 {
			payload = pbJoin(pbVarintField(1, uint64(kind)), pbVarintField(4, 3), pbBytesField(uint64(bodyField), pbBytesField(8, []byte(text))))
		}
		if _, err := db.Exec(`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (?, ?, 3, ?, ?, 0)`, idx, kind, payload, metadata); err != nil {
			db.Close()
			t.Fatal(err)
		}
	}
	if err := db.Close(); err != nil {
		t.Fatal(err)
	}
	request := protocol.ReadHistoryRequest{SessionID: "hub-session", NativeID: conversationID, Limit: 2}
	first, err := readAGYSQLiteHistoryPage(path, request.SessionID, request)
	if err != nil {
		t.Fatal(err)
	}
	if !first.HasMore || first.HistoryQuality != "exact" || len(first.Events) != 2 {
		t.Fatalf("first AGY page = %+v", first)
	}
	if got := historyPageText(t, first.Events); got != "turn-3,turn-4" {
		t.Fatalf("first AGY page text = %s", got)
	}
	request.SourceBeforeCursor = first.NextSourceCursor
	second, err := readAGYSQLiteHistoryPage(path, request.SessionID, request)
	if err != nil {
		t.Fatal(err)
	}
	if !second.HasMore || second.HistoryQuality != "exact" || historyPageText(t, second.Events) != "turn-1,turn-2" {
		t.Fatalf("second AGY page = %+v / %s", second, historyPageText(t, second.Events))
	}
	request.SourceBeforeCursor = second.NextSourceCursor
	third, err := readAGYSQLiteHistoryPage(path, request.SessionID, request)
	if err != nil {
		t.Fatal(err)
	}
	if third.HasMore || third.HistoryQuality != "complete" || historyPageText(t, third.Events) != "turn-0" {
		t.Fatalf("third AGY page = %+v / %s", third, historyPageText(t, third.Events))
	}
}

func historyPageText(t *testing.T, events []protocol.TranscriptEvent) string {
	t.Helper()
	texts := make([]string, 0, len(events))
	for _, event := range events {
		var payload map[string]any
		if err := json.Unmarshal(event.Payload, &payload); err != nil {
			t.Fatal(err)
		}
		texts = append(texts, payload["text"].(string))
	}
	return strings.Join(texts, ",")
}

func TestJSONLHistoryLegacySequenceStillReadsBoundedSmallFile(t *testing.T) {
	path := filepath.Join(t.TempDir(), "legacy.jsonl")
	data := "{\"type\":\"user_message\",\"text\":\"older\"}\n{\"type\":\"user_message\",\"text\":\"newer\"}\n"
	if err := os.WriteFile(path, []byte(data), 0600); err != nil {
		t.Fatal(err)
	}
	page, err := readJSONLHistoryPage(path, "hub-session", protocol.ReadHistoryRequest{Limit: 1, BeforeSeq: 2001}, parseGenericJSONLEventsWithReader)
	if err != nil || len(page.Events) != 1 || historyPageText(t, page.Events) != "older" {
		t.Fatalf("legacy sequence regression: %+v err=%v", page, err)
	}
}
