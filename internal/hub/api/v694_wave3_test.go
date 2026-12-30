package api_test

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"net/http"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestSearchSessionsReturnsMatchedSessionDTOs(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	s1, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-w3-s1",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineCodex,
		Title:  "Alpha Search Hit",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession s1: %v", err)
	}
	s2, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-w3-s2",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineClaudeCode,
		Title:  "Beta Search Hit",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession s2: %v", err)
	}
	s3, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-w3-miss",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineCodex,
		Title:  "Unrelated Session",
		Status: protocol.StatusIdle,
	})
	if err != nil {
		t.Fatalf("UpsertSession s3: %v", err)
	}

	now := time.Now().UTC()
	if err := env.app.Store().AppendCachedEvents(ctx, []protocol.TranscriptEvent{
		{
			EventID:   "ev-w3-1",
			SessionID: s1.ID,
			Seq:       1,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"first w3uniquehit789 match"}`),
			EmittedAt: now,
		},
		{
			EventID:   "ev-w3-2",
			SessionID: s1.ID,
			Seq:       2,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"second w3uniquehit789 match in same session"}`),
			EmittedAt: now.Add(time.Second),
		},
		{
			EventID:   "ev-w3-3",
			SessionID: s2.ID,
			Seq:       1,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"beta w3uniquehit789 match"}`),
			EmittedAt: now.Add(2 * time.Second),
		},
		{
			EventID:   "ev-w3-4",
			SessionID: s3.ID,
			Seq:       1,
			Kind:      "assistant_message",
			Payload:   json.RawMessage(`{"text":"nothing relevant here"}`),
			EmittedAt: now.Add(3 * time.Second),
		},
	}); err != nil {
		t.Fatalf("AppendCachedEvents: %v", err)
	}

	resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/search?q=w3uniquehit789", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("search failed: %d %s", resp.StatusCode, data)
	}
	var out struct {
		Events   []protocol.TranscriptEvent `json:"events"`
		Sessions []struct {
			ID    string `json:"id"`
			Title string `json:"title"`
		} `json:"sessions"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal search output: %v", err)
	}
	if len(out.Events) != 3 {
		t.Fatalf("expected 3 matched events, got %d: %s", len(out.Events), data)
	}
	if len(out.Sessions) != 2 {
		t.Fatalf("expected 2 deduplicated matched sessions, got %d: %s", len(out.Sessions), data)
	}
	titles := map[string]string{}
	for _, s := range out.Sessions {
		titles[s.ID] = s.Title
	}
	if titles[s1.ID] != "Alpha Search Hit" || titles[s2.ID] != "Beta Search Hit" {
		t.Fatalf("unexpected matched session DTOs: %+v", out.Sessions)
	}

	// Empty search result must serialize "sessions":[] rather than null.
	resp, data = doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/search?q=no_such_w3_keyword_zzz", nil, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("empty search failed: %d %s", resp.StatusCode, data)
	}
	if !strings.Contains(string(data), `"sessions":[]`) {
		t.Fatalf("expected non-null empty sessions array, got %s", data)
	}
}

func TestUpdateSessionRuntimeExplicitlyClearsFields(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, _, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:            "sess-w3-rt1",
		NodeID:        nodeID,
		Source:        protocol.SourceNativeAgent,
		Engine:        protocol.EngineCodex,
		Title:         "Runtime Clear Session",
		Status:        protocol.StatusIdle,
		Model:         "gpt-4o",
		Effort:        "high",
		Mode:          "auto",
		RotationGroup: "grp-a",
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	// Empty patch must be rejected with 400.
	resp, data := doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{}, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for empty runtime patch, got %d: %s", resp.StatusCode, data)
	}

	// Explicitly clear model and rotation_group while preserving effort and mode.
	resp, data = doJSONReq(t, env.client, http.MethodPatch, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/runtime", map[string]any{
		"model":          "",
		"rotation_group": "",
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("runtime clear failed: %d %s", resp.StatusCode, data)
	}
	var patchOut struct {
		Session struct {
			Model         string `json:"model"`
			Effort        string `json:"effort"`
			Mode          string `json:"mode"`
			RotationGroup string `json:"rotation_group"`
		} `json:"session"`
	}
	if err := json.Unmarshal(data, &patchOut); err != nil {
		t.Fatalf("unmarshal patch response: %v", err)
	}
	if patchOut.Session.Model != "" || patchOut.Session.RotationGroup != "" {
		t.Fatalf("expected model and rotation_group cleared, got %+v", patchOut.Session)
	}
	if patchOut.Session.Effort != "high" || patchOut.Session.Mode != "auto" {
		t.Fatalf("expected effort=high and mode=auto preserved, got %+v", patchOut.Session)
	}

	// Verify cleared fields persisted on reload.
	persisted, err := env.app.Store().GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatalf("GetSession: %v", err)
	}
	if persisted.Model != "" || persisted.RotationGroup != "" || persisted.Effort != "high" || persisted.Mode != "auto" {
		t.Fatalf("unexpected persisted runtime meta: model=%q group=%q effort=%q mode=%q",
			persisted.Model, persisted.RotationGroup, persisted.Effort, persisted.Mode)
	}
}

func TestStreamEventsBatchEncodesSequentialCursors(t *testing.T) {
	env := newTestEnv(t)
	nodeID, _, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx := context.Background()

	sess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:     "sess-w3-cur1",
		NodeID: nodeID,
		Source: protocol.SourceNativeAgent,
		Engine: protocol.EngineCodex,
		Title:  "Batch Cursor Session",
		Status: protocol.StatusRunning,
	})
	if err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	now := time.Now().UTC()
	batch := []protocol.TranscriptEvent{
		{
			EventID:   "ev-w3-c1",
			SessionID: sess.ID,
			Seq:       1,
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(`{"text":"chunk-1"}`),
			EmittedAt: now,
		},
		{
			EventID:   "ev-w3-c2",
			SessionID: sess.ID,
			Seq:       2,
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(`{"text":"chunk-2"}`),
			EmittedAt: now.Add(time.Millisecond),
		},
		{
			EventID:   "ev-w3-c3",
			SessionID: sess.ID,
			Seq:       3,
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(`{"text":"chunk-3"}`),
			EmittedAt: now.Add(2 * time.Millisecond),
		},
	}
	sendFrame(protocol.FrameStreamEvent, "batch-w3-1", batch)

	var initialPage struct {
		Events          []protocol.TranscriptEvent `json:"events"`
		LiveCursor      string                     `json:"live_cursor"`
		NextAfterCursor string                     `json:"next_after_cursor"`
	}
	deadline := time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/events?limit=10", nil, nil)
		if resp.StatusCode == http.StatusOK {
			var page struct {
				Events          []protocol.TranscriptEvent `json:"events"`
				LiveCursor      string                     `json:"live_cursor"`
				NextAfterCursor string                     `json:"next_after_cursor"`
			}
			if err := json.Unmarshal(data, &page); err == nil && len(page.Events) == 3 {
				initialPage = page
				break
			}
		}
		time.Sleep(25 * time.Millisecond)
	}
	events := initialPage.Events
	if len(events) != 3 {
		t.Fatalf("expected 3 ingested batch events, got %d", len(events))
	}
	if initialPage.LiveCursor == "" {
		t.Fatal("expected non-empty live_cursor from events response")
	}

	seen := make(map[string]struct{}, len(events))
	var sharedGen string
	for i, ev := range events {
		if ev.Cursor == "" {
			t.Fatalf("event %d (seq=%d) missing encoded cursor", i, ev.Seq)
		}
		if _, dup := seen[ev.Cursor]; dup {
			t.Fatalf("duplicate cursor %q encoded in batch", ev.Cursor)
		}
		seen[ev.Cursor] = struct{}{}

		parts := strings.Split(ev.Cursor, ".")
		if len(parts) != 2 {
			t.Fatalf("event %d cursor missing signature separator: %q", i, ev.Cursor)
		}
		rawPayload, err := base64.RawURLEncoding.DecodeString(parts[0])
		if err != nil {
			t.Fatalf("event %d cursor base64 decode failed: %v", i, err)
		}
		var payload struct {
			Kind       string `json:"k"`
			Session    string `json:"s"`
			Generation string `json:"g"`
			Position   int64  `json:"p"`
		}
		if err := json.Unmarshal(rawPayload, &payload); err != nil {
			t.Fatalf("event %d cursor JSON decode failed: %v", i, err)
		}
		if payload.Kind != "event" || payload.Session != sess.ID || payload.Generation == "" {
			t.Fatalf("event %d unexpected cursor payload: %+v", i, payload)
		}
		if i == 0 {
			sharedGen = payload.Generation
		} else if payload.Generation != sharedGen {
			t.Fatalf("event %d generation mismatch: got %q, want %q", i, payload.Generation, sharedGen)
		}
		if payload.Position != int64(i+1) {
			t.Fatalf("event %d expected sequential position %d, got %d", i, i+1, payload.Position)
		}
	}

	// Send a 4th event and verify after_cursor=<live_cursor> returns seq 4 and advances next_after_cursor.
	sendFrame(protocol.FrameStreamEvent, "batch-w3-2", []protocol.TranscriptEvent{
		{
			EventID:   "ev-w3-c4",
			SessionID: sess.ID,
			Seq:       4,
			Kind:      "assistant_delta",
			Payload:   json.RawMessage(`{"text":"chunk-4"}`),
			EmittedAt: now.Add(3 * time.Millisecond),
		},
	})

	var tail struct {
		Events          []protocol.TranscriptEvent `json:"events"`
		NextAfterCursor string                     `json:"next_after_cursor"`
	}
	deadline = time.Now().Add(4 * time.Second)
	for time.Now().Before(deadline) {
		resp, data := doJSONReq(t, env.client, http.MethodGet, env.srv.URL+"/api/v1/sessions/"+sess.ID+"/events?limit=10&after_cursor="+initialPage.LiveCursor, nil, nil)
		if resp.StatusCode == http.StatusOK {
			if err := json.Unmarshal(data, &tail); err == nil && len(tail.Events) == 1 {
				break
			}
		}
		time.Sleep(25 * time.Millisecond)
	}
	if len(tail.Events) != 1 || tail.Events[0].Seq != 4 {
		t.Fatalf("expected event seq 4 after live_cursor, got %+v", tail.Events)
	}
	if tail.NextAfterCursor == "" || tail.NextAfterCursor == initialPage.LiveCursor {
		t.Fatalf("expected next_after_cursor to advance past %q, got %q", initialPage.LiveCursor, tail.NextAfterCursor)
	}
}
