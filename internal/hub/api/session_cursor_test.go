package api_test

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type sessionDirectoryCursorResponse struct {
	Sessions []struct {
		ID string `json:"id"`
	} `json:"sessions"`
	HasMore    bool   `json:"has_more"`
	NextCursor string `json:"next_cursor"`
}

type sessionCursorResponse struct {
	Events          []protocol.TranscriptEvent `json:"events"`
	HasMore         bool                       `json:"has_more"`
	BeforeCursor    string                     `json:"before_cursor"`
	NextAfterCursor string                     `json:"next_after_cursor"`
	LiveCursor      string                     `json:"live_cursor"`
	EarliestCursor  string                     `json:"earliest_cursor"`
	HistoryGap      bool                       `json:"history_gap"`
}

func TestSessionCursorHTTPTailBeforeAndRealtimeContract(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "http-cursor-session", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, NativeID: "http-cursor-native", Title: "Cursor", Status: protocol.StatusIdle})
	if err != nil {
		t.Fatal(err)
	}
	appendCursorTestEvents(t, env, sess.ID, 1, 5)
	url := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/events?limit=2"
	resp, body := doJSONReq(t, env.client, http.MethodGet, url, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("tail status=%d body=%s", resp.StatusCode, body)
	}
	var tail sessionCursorResponse
	if err := json.Unmarshal(body, &tail); err != nil {
		t.Fatal(err)
	}
	assertAPICursorSeqs(t, tail.Events, 4, 5)
	if !tail.HasMore || tail.BeforeCursor == "" || tail.LiveCursor == "" || tail.LiveCursor != tail.NextAfterCursor {
		t.Fatalf("tail cursor contract incomplete: %+v", tail)
	}

	appendCursorTestEvents(t, env, sess.ID, 6, 1)
	beforeURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/events?limit=2&before_cursor=" + tail.BeforeCursor
	resp, body = doJSONReq(t, env.client, http.MethodGet, beforeURL, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("before page status=%d body=%s", resp.StatusCode, body)
	}
	var older sessionCursorResponse
	if err := json.Unmarshal(body, &older); err != nil {
		t.Fatal(err)
	}
	assertAPICursorSeqs(t, older.Events, 2, 3)
	if older.LiveCursor != tail.LiveCursor || older.NextAfterCursor != tail.LiveCursor {
		t.Fatalf("loading history moved the original live anchor: tail=%q older=%+v", tail.LiveCursor, older)
	}

	afterURL := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/events?limit=2&after_cursor=" + tail.LiveCursor
	resp, body = doJSONReq(t, env.client, http.MethodGet, afterURL, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("after page status=%d body=%s", resp.StatusCode, body)
	}
	var live sessionCursorResponse
	if err := json.Unmarshal(body, &live); err != nil {
		t.Fatal(err)
	}
	assertAPICursorSeqs(t, live.Events, 6)
	if live.NextAfterCursor == tail.LiveCursor {
		t.Fatalf("after cursor did not advance: %+v", live)
	}
}

func TestSessionCursorHTTPRejectsMalformedMixedAndExpiredCursors(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	sess, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "http-cursor-errors", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, NativeID: "http-cursor-errors-native", Title: "Cursor errors", Status: protocol.StatusIdle})
	if err != nil {
		t.Fatal(err)
	}
	appendCursorTestEvents(t, env, sess.ID, 1, 4)
	base := env.srv.URL + "/api/v1/sessions/" + sess.ID + "/events"
	for _, tc := range []struct {
		query string
		code  string
	}{
		{"?limit=0", "invalid_limit"},
		{"?limit=201", "invalid_limit"},
		{"?limit=1&limit=2", "invalid_limit"},
		{"?before_cursor=x&after_cursor=y", "invalid_cursor"},
		{"?before_cursor=x&before_seq=2", "invalid_cursor"},
		{"?before_cursor=not-a-signed-cursor", "invalid_cursor"},
	} {
		resp, body := doJSONReq(t, env.client, http.MethodGet, base+tc.query, nil, nil)
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("query %q status=%d body=%s", tc.query, resp.StatusCode, body)
		}
		var errorBody map[string]any
		if err := json.Unmarshal(body, &errorBody); err != nil || errorBody["error"] != tc.code {
			t.Fatalf("query %q error response=%s err=%v", tc.query, body, err)
		}
	}

	resp, body := doJSONReq(t, env.client, http.MethodGet, base+"?limit=2", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("tail status=%d body=%s", resp.StatusCode, body)
	}
	var tail sessionCursorResponse
	if err := json.Unmarshal(body, &tail); err != nil {
		t.Fatal(err)
	}
	if _, err := env.app.Store().EvictCache(context.Background(), 72*time.Hour, 1, 256*1024*1024); err != nil {
		t.Fatal(err)
	}
	resp, body = doJSONReq(t, env.client, http.MethodGet, base+"?limit=2&before_cursor="+tail.BeforeCursor, nil, nil)
	if resp.StatusCode != http.StatusGone {
		t.Fatalf("evicted before cursor status=%d body=%s", resp.StatusCode, body)
	}
	var expired map[string]any
	if err := json.Unmarshal(body, &expired); err != nil || expired["error"] != "cursor_expired" || expired["history_gap"] != true || expired["earliest_cursor"] == "" {
		t.Fatalf("expired cursor lacks deterministic recovery metadata: body=%s err=%v", body, err)
	}
}

func TestSessionDirectoryCursorHTTPUsesSnapshotAcrossUpdatesAndInserts(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	fixed := time.Date(2026, 12, 10, 0, 0, 0, 0, time.UTC)
	for _, id := range []string{"directory-a", "directory-b", "directory-c", "directory-d"} {
		if _, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: id, NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, Title: id, Status: protocol.StatusIdle, CreatedAt: fixed, UpdatedAt: fixed}); err != nil {
			t.Fatal(err)
		}
	}
	base := env.srv.URL + "/api/v1/sessions?pagination=cursor&limit=2"
	resp, body := doJSONReq(t, env.client, http.MethodGet, base, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("directory first page status=%d body=%s", resp.StatusCode, body)
	}
	var first sessionDirectoryCursorResponse
	if err := json.Unmarshal(body, &first); err != nil {
		t.Fatal(err)
	}
	if !first.HasMore || first.NextCursor == "" || len(first.Sessions) != 2 || first.Sessions[0].ID != "directory-d" || first.Sessions[1].ID != "directory-c" {
		t.Fatalf("first directory page=%+v", first)
	}
	if err := env.app.Store().UpdateSessionStatus(context.Background(), "directory-a", protocol.StatusRunning, 0); err != nil {
		t.Fatal(err)
	}
	if _, err := env.app.Store().UpsertSession(context.Background(), store.SessionRecord{ID: "000-new-directory-session", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode, Title: "new", Status: protocol.StatusIdle, CreatedAt: fixed, UpdatedAt: fixed}); err != nil {
		t.Fatal(err)
	}
	continuedURL := env.srv.URL + "/api/v1/sessions?pagination=cursor&limit=2&cursor=" + first.NextCursor
	resp, body = doJSONReq(t, env.client, http.MethodGet, continuedURL, nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("directory continuation status=%d body=%s", resp.StatusCode, body)
	}
	var second sessionDirectoryCursorResponse
	if err := json.Unmarshal(body, &second); err != nil {
		t.Fatal(err)
	}
	if len(second.Sessions) != 2 || second.Sessions[0].ID != "directory-b" || second.Sessions[1].ID != "directory-a" {
		t.Fatalf("continuation changed membership/order: %+v", second)
	}
	for _, page := range [][]struct {
		ID string `json:"id"`
	}{first.Sessions, second.Sessions} {
		for _, session := range page {
			if session.ID == "000-new-directory-session" {
				t.Fatal("session inserted during paging entered the existing snapshot")
			}
		}
	}

	for _, query := range []string{"?pagination=cursor&engine=claude_code", "?pagination=cursor&limit=2&limit=3", "?pagination=cursor&cursor=" + first.NextCursor + "&cursor=" + first.NextCursor} {
		resp, body := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions"+query, nil, nil)
		if resp.StatusCode != http.StatusBadRequest {
			t.Fatalf("directory malformed query %q status=%d body=%s", query, resp.StatusCode, body)
		}
	}
}

func appendCursorTestEvents(t *testing.T, env *testEnv, sessionID string, start, count int) {
	t.Helper()
	for index := start; index < start+count; index++ {
		event := protocol.TranscriptEvent{EventID: fmt.Sprintf("source-%d", index), SessionID: sessionID, Seq: int64(index), Kind: "assistant_message", Payload: json.RawMessage(fmt.Sprintf(`{"text":"event-%d"}`, index)), EmittedAt: time.Now().UTC()}
		if err := env.app.Store().AppendCachedEvents(context.Background(), []protocol.TranscriptEvent{event}); err != nil {
			t.Fatal(err)
		}
	}
}

func assertAPICursorSeqs(t *testing.T, events []protocol.TranscriptEvent, want ...int64) {
	t.Helper()
	if len(events) != len(want) {
		t.Fatalf("event sequence list has %d items, want %d: %+v", len(events), len(want), events)
	}
	for i := range want {
		if events[i].Seq != want[i] || events[i].Cursor == "" {
			t.Fatalf("event %d=%+v, want sequence %d and opaque cursor", i, events[i], want[i])
		}
	}
}
