package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestCursorTailBeforePagesAndLiveDeltaKeepStableAnchors(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "cursor-session", "cursor-node", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "cursor-operator", Username: "cursor-operator", PasswordHash: "hash"}); err != nil {
		t.Fatal(err)
	}
	service := newTestSessionService(t, st, nil, nil, nil, allowAllProjector{})
	principal := auth.Principal{User: store.User{ID: "cursor-operator"}}
	for i := 1; i <= 9; i++ {
		event := protocol.TranscriptEvent{EventID: fmt.Sprintf("vendor-%d", i), SessionID: "cursor-session", Seq: int64(i), Kind: "assistant_message", Payload: json.RawMessage(fmt.Sprintf(`{"text":"event-%d"}`, i)), EmittedAt: time.Now().UTC()}
		if err := st.AppendCachedEvents(ctx, []protocol.TranscriptEvent{event}); err != nil {
			t.Fatal(err)
		}
	}

	tail, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{Limit: 3, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, tail.Events, 7, 8, 9)
	if !tail.HasMore || tail.BeforeCursor == "" || tail.AfterCursor == "" || tail.NextAfterCursor != tail.AfterCursor {
		t.Fatalf("tail cursors/has_more incomplete: %+v", tail)
	}
	for _, ev := range tail.Events {
		if ev.Cursor == "" || ev.HubCursor <= 0 {
			t.Fatalf("event lacks stable Hub cursor: %+v", ev)
		}
	}
	frozenLiveCursor := tail.AfterCursor

	// A live event may arrive while the client is loading older pages. The
	// before-cursor must carry the original live anchor through every page.
	newEvent := protocol.TranscriptEvent{EventID: "vendor-10", SessionID: "cursor-session", Seq: 10, Kind: "assistant_delta", Payload: json.RawMessage(`{"text":"event-10"}`), EmittedAt: time.Now().UTC()}
	if err := st.AppendCachedEvents(ctx, []protocol.TranscriptEvent{newEvent}); err != nil {
		t.Fatal(err)
	}

	seen := map[int64]bool{7: true, 8: true, 9: true}
	beforeCursor := tail.BeforeCursor
	for want := 4; want >= 1; want -= 3 {
		page, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{BeforeCursor: beforeCursor, Limit: 3, CursorMode: true})
		if err != nil {
			t.Fatal(err)
		}
		for _, ev := range page.Events {
			if seen[ev.Seq] {
				t.Fatalf("duplicate event sequence %d across before pages", ev.Seq)
			}
			seen[ev.Seq] = true
		}
		if page.AfterCursor != frozenLiveCursor {
			t.Fatalf("before paging moved live anchor: got %q want %q", page.AfterCursor, frozenLiveCursor)
		}
		if want == 1 {
			assertSeqs(t, page.Events, 1, 2, 3)
			if page.HasMore {
				t.Fatalf("oldest retained page unexpectedly has more: %+v", page)
			}
			break
		}
		assertSeqs(t, page.Events, 4, 5, 6)
		if !page.HasMore || page.BeforeCursor == "" {
			t.Fatalf("middle page lost continuation: %+v", page)
		}
		beforeCursor = page.BeforeCursor
	}
	for i := int64(1); i <= 9; i++ {
		if !seen[i] {
			t.Fatalf("missing retained event sequence %d", i)
		}
	}

	increment, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{AfterCursor: frozenLiveCursor, Limit: 2, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, increment.Events, 10)
	if increment.HasMore || increment.NextAfterCursor == frozenLiveCursor {
		t.Fatalf("after cursor did not advance to the last returned event: %+v", increment)
	}
}

func TestCursorTailEmptyHistoryIsExplicitlyIncompleteWhenSourceUnavailable(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "empty-cursor-session", "cursor-node", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "cursor-operator", Username: "cursor-operator", PasswordHash: "hash"}); err != nil {
		t.Fatal(err)
	}
	service := newTestSessionService(t, st, nil, nil, nil, allowAllProjector{})
	page, err := service.CursorEvents(ctx, auth.Principal{User: store.User{ID: "cursor-operator"}}, "empty-cursor-session", EventQuery{Limit: 10, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	if len(page.Events) != 0 || page.HasMore || !page.HistoryGap || page.ColdSource != "unavailable" {
		t.Fatalf("empty unavailable history was reported as complete: %+v", page)
	}
}

type pagedCursorHistory struct {
	queries []HistoryQuery
	pages   map[string]HistoryResult
}

func (h *pagedCursorHistory) ReadSessionHistory(_ context.Context, _ store.SessionRecord, query HistoryQuery) (HistoryResult, error) {
	h.queries = append(h.queries, query)
	if page, ok := h.pages[query.SourceBeforeCursor]; ok {
		return page, nil
	}
	return HistoryResult{}, nil
}

func TestCursorColdHistoryUsesExactBoundedSourceContinuation(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "cold-cursor-session", "cursor-node", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "cursor-operator", Username: "cursor-operator", PasswordHash: "hash"}); err != nil {
		t.Fatal(err)
	}
	history := &pagedCursorHistory{pages: map[string]HistoryResult{
		"":            {Events: []protocol.TranscriptEvent{coldCursorEvent("cold-cursor-session", 8), coldCursorEvent("cold-cursor-session", 9)}, HasMore: true, Available: true, NextSourceCursor: "page:older", ExactContinuation: true},
		"page:older":  {Events: []protocol.TranscriptEvent{coldCursorEvent("cold-cursor-session", 6), coldCursorEvent("cold-cursor-session", 7)}, HasMore: true, Available: true, NextSourceCursor: "page:oldest", ExactContinuation: true},
		"page:oldest": {Events: []protocol.TranscriptEvent{coldCursorEvent("cold-cursor-session", 4), coldCursorEvent("cold-cursor-session", 5)}, Available: true, HistoryGap: false},
	}}
	service := newTestSessionService(t, st, nil, history, nil, allowAllProjector{})
	principal := auth.Principal{User: store.User{ID: "cursor-operator"}}
	tail, err := service.CursorEvents(ctx, principal, "cold-cursor-session", EventQuery{Limit: 2, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, tail.Events, 8, 9)
	if !tail.HasMore || tail.BeforeCursor == "" || tail.HistoryGap {
		t.Fatalf("exact cold tail continuation not represented: %+v", tail)
	}
	page2, err := service.CursorEvents(ctx, principal, "cold-cursor-session", EventQuery{BeforeCursor: tail.BeforeCursor, Limit: 2, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, page2.Events, 6, 7)
	if !page2.HasMore || page2.HistoryGap || len(history.queries) != 2 || history.queries[1].SourceBeforeCursor != "page:older" || !history.queries[1].RequireExactContinuation || history.queries[1].Limit > 100 {
		t.Fatalf("second exact cold page query/result incorrect: query=%+v page=%+v", history.queries, page2)
	}
	page3, err := service.CursorEvents(ctx, principal, "cold-cursor-session", EventQuery{BeforeCursor: page2.BeforeCursor, Limit: 2, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, page3.Events, 4, 5)
	if page3.HasMore || page3.HistoryGap || history.queries[2].SourceBeforeCursor != "page:oldest" {
		t.Fatalf("final exact cold page incorrect: query=%+v page=%+v", history.queries, page3)
	}
	for _, event := range page3.Events {
		if event.CaptureClass != "history" {
			t.Fatalf("cold older event class=%q, want history", event.CaptureClass)
		}
	}
	tailAgain, err := service.CursorEvents(ctx, principal, "cold-cursor-session", EventQuery{Limit: 2, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	assertSeqs(t, tailAgain.Events, 8, 9)
	if tailAgain.Events[0].CaptureClass != "tail_seed" || tailAgain.Events[1].CaptureClass != "tail_seed" {
		t.Fatalf("cold history leaked into tail: %+v", tailAgain.Events)
	}
}

func coldCursorEvent(sessionID string, seq int64) protocol.TranscriptEvent {
	return protocol.TranscriptEvent{SessionID: sessionID, EventID: fmt.Sprintf("cold-%d", seq), Seq: seq, Kind: "assistant_message", Payload: json.RawMessage(fmt.Sprintf(`{"text":"cold-%d"}`, seq)), EmittedAt: time.Now().UTC()}
}

func TestCursorRejectsFutureAndExpiredAnchors(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "cursor-session", "cursor-node", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "cursor-operator", Username: "cursor-operator", PasswordHash: "hash"}); err != nil {
		t.Fatal(err)
	}
	service := newTestSessionService(t, st, nil, nil, nil, allowAllProjector{})
	principal := auth.Principal{User: store.User{ID: "cursor-operator"}}
	if err := st.AppendCachedEvents(ctx, []protocol.TranscriptEvent{{EventID: "one", SessionID: "cursor-session", Seq: 1, Kind: "assistant_message", Payload: json.RawMessage(`{"text":"one"}`)}}); err != nil {
		t.Fatal(err)
	}
	generation, _, err := st.CursorGenerations(ctx)
	if err != nil {
		t.Fatal(err)
	}
	future, err := service.cursors.EncodeAfter("cursor-session", generation, 1<<50)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{AfterCursor: future, Limit: 10, CursorMode: true}); !errors.Is(err, ErrInvalidCursor) {
		t.Fatalf("future after cursor error=%v, want invalid", err)
	}
	page, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{Limit: 1, CursorMode: true})
	if err != nil {
		t.Fatal(err)
	}
	if _, err := service.CursorEvents(ctx, principal, "cursor-session", EventQuery{BeforeCursor: page.BeforeCursor, Limit: 1, CursorMode: true}); !errors.Is(err, ErrCursorExpired) {
		t.Fatalf("before cursor requiring unavailable cold history error=%v, want expired", err)
	}
}

func assertSeqs(t *testing.T, events []protocol.TranscriptEvent, want ...int64) {
	t.Helper()
	if len(events) != len(want) {
		t.Fatalf("event sequences=%v, want %v", eventSeqs(events), want)
	}
	for i := range want {
		if events[i].Seq != want[i] {
			t.Fatalf("event sequences=%v, want %v", eventSeqs(events), want)
		}
	}
}

func eventSeqs(events []protocol.TranscriptEvent) []int64 {
	out := make([]int64, len(events))
	for i := range events {
		out[i] = events[i].Seq
	}
	return out
}
