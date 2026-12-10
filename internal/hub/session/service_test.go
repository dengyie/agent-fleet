package session

import (
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"encoding/json"
	"errors"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type fakeDispatcher struct {
	mu     sync.Mutex
	store  *store.Store
	count  int
	ids    []string
	result bool
	err    error
}

func (d *fakeDispatcher) DispatchSessionCommand(ctx context.Context, command store.CommandRecord) (bool, error) {
	d.mu.Lock()
	d.count++
	d.ids = append(d.ids, command.ID)
	d.mu.Unlock()
	if d.result {
		if err := d.store.UpdateCommandStatus(ctx, command.ID, "dispatched", "", "", nil, nil); err != nil {
			return false, err
		}
	}
	return d.result, d.err
}

type fakeHistory struct {
	result HistoryResult
	query  HistoryQuery
	calls  int
}

func (h *fakeHistory) ReadSessionHistory(_ context.Context, _ store.SessionRecord, query HistoryQuery) (HistoryResult, error) {
	h.calls++
	h.query = query
	return h.result, nil
}

type fakePublisher struct {
	updated []store.SessionRecord
	events  []protocol.TranscriptEvent
	queued  []store.PromptQueueItem
}

func (p *fakePublisher) PublishSessionUpdated(sess store.SessionRecord) {
	p.updated = append(p.updated, sess)
}
func (p *fakePublisher) PublishSessionEvent(event protocol.TranscriptEvent) {
	p.events = append(p.events, event)
}
func (p *fakePublisher) PublishQueueUpdated(_ string, item store.PromptQueueItem) {
	p.queued = append(p.queued, item)
}

type allowAllProjector struct{}

func (allowAllProjector) ProjectTranscriptEvent(_ store.SessionRecord, event protocol.TranscriptEvent) (protocol.TranscriptEvent, bool) {
	return event, true
}

func openSessionTestStore(t *testing.T) *store.Store {
	t.Helper()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("open store: %v", err)
	}
	t.Cleanup(func() {
		if err := st.Close(); err != nil {
			t.Errorf("close store: %v", err)
		}
	})
	return st
}

func seedSession(t *testing.T, st *store.Store, id, nodeID string, status protocol.SessionStatus) store.SessionRecord {
	t.Helper()
	ctx := context.Background()
	pub, _, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatalf("generate node key: %v", err)
	}
	if _, err := st.UpsertNode(ctx, store.NodeRecord{ID: nodeID, Name: nodeID, PublicKey: protocol.EncodePublicKey(pub), Status: "offline"}); err != nil {
		t.Fatalf("upsert node: %v", err)
	}
	sess, err := st.UpsertSession(ctx, store.SessionRecord{
		ID: id, NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineClaudeCode,
		NativeID: "native-" + id, Title: "session " + id, Status: status,
		Capabilities: protocol.SessionCapabilities{Send: true, Queue: true},
	})
	if err != nil {
		t.Fatalf("upsert session: %v", err)
	}
	return sess
}

func newTestSessionService(t *testing.T, st *store.Store, dispatcher CommandDispatcher, history HistoryReader, publisher Publisher, projector EventProjector) *Service {
	t.Helper()
	service, err := NewService(st, dispatcher, history, publisher, projector, []byte("agent-fleet-session-test-signing-key-v1"))
	if err != nil {
		t.Fatalf("construct session service: %v", err)
	}
	return service
}

func TestServiceListGetAndAppendUseAuthenticatedPrincipalAndPorts(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "session-1", "node-1", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "operator-1", Username: "operator-1", PasswordHash: "test-hash"}); err != nil {
		t.Fatalf("create operator: %v", err)
	}
	dispatcher := &fakeDispatcher{store: st, result: true}
	publisher := &fakePublisher{}
	service := newTestSessionService(t, st, dispatcher, nil, publisher, allowAllProjector{})
	principal := auth.Principal{User: store.User{ID: "operator-1"}}

	page, err := service.List(ctx, principal, ListQuery{})
	if err != nil || len(page.Sessions) != 1 || page.Sessions[0].ID != "session-1" {
		t.Fatalf("List returned %+v, %v", page, err)
	}
	if _, err := service.Get(ctx, auth.Principal{}, "session-1"); err != ErrUnauthorized {
		t.Fatalf("Get without principal error = %v, want ErrUnauthorized", err)
	}
	got, err := service.Get(ctx, principal, "session-1")
	if err != nil || got.NodeID != "node-1" {
		t.Fatalf("Get returned %+v, %v", got, err)
	}

	req := AppendRequest{Text: "continue the task", ClientToken: "stable-client-token"}
	first, err := service.Append(ctx, principal, "session-1", req)
	if err != nil {
		t.Fatalf("first Append: %v", err)
	}
	second, err := service.Append(ctx, principal, "session-1", req)
	if err != nil {
		t.Fatalf("replay Append: %v", err)
	}
	if first.CommandID == "" || second.CommandID != first.CommandID || first.Status != "dispatched" || second.Status != first.Status {
		t.Fatalf("append replay changed receipt: first=%+v second=%+v", first, second)
	}
	if dispatcher.count != 1 || len(dispatcher.ids) != 1 || dispatcher.ids[0] != first.CommandID {
		t.Fatalf("dispatcher calls=%d ids=%v, want one call for %s", dispatcher.count, dispatcher.ids, first.CommandID)
	}
	events, _, err := st.ListCachedEvents(ctx, "session-1", 0, 0, 10)
	if err != nil || len(events) != 1 {
		t.Fatalf("cached user event count=%d err=%v, want one", len(events), err)
	}
	var payload map[string]string
	if err := json.Unmarshal(events[0].Payload, &payload); err != nil || payload["text"] != req.Text {
		t.Fatalf("unexpected projected user message: %s err=%v", events[0].Payload, err)
	}
	if len(publisher.events) != 1 {
		t.Fatalf("published %d user events, want one", len(publisher.events))
	}
	if err := st.UpdateUserPassword(ctx, "operator-1", "disabled-marker"); err != nil {
		t.Fatalf("prepare disabled-operator regression: %v", err)
	}
	if err := st.SetUserDisabled(ctx, "operator-1", true); err != nil {
		t.Fatalf("disable operator: %v", err)
	}
	if _, err := service.Append(ctx, principal, "session-1", AppendRequest{Text: "must be rejected", ClientToken: "disabled-token"}); err != ErrUnauthorized {
		t.Fatalf("Append for disabled operator error=%v, want ErrUnauthorized", err)
	}
}

func TestServiceEventsUsesOneBoundedHistoryReadAndProjectsEvents(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	seedSession(t, st, "session-history", "node-history", protocol.StatusIdle)
	if _, err := st.CreateUser(ctx, store.User{ID: "operator-1", Username: "operator-1", PasswordHash: "test-hash"}); err != nil {
		t.Fatalf("create operator: %v", err)
	}
	historyEvent := protocol.TranscriptEvent{
		EventID: "cold-event", SessionID: "native-session-history", Seq: 3,
		Kind: "assistant_message", Payload: json.RawMessage(`{"text":"from native history"}`), EmittedAt: time.Now().UTC(),
	}
	history := &fakeHistory{result: HistoryResult{Available: true, HasMore: true, Events: []protocol.TranscriptEvent{historyEvent}}}
	service := newTestSessionService(t, st, nil, history, &fakePublisher{}, allowAllProjector{})
	page, err := service.Events(ctx, auth.Principal{User: store.User{ID: "operator-1"}}, "session-history", EventQuery{BeforeSeq: 5, Limit: 20})
	if err != nil {
		t.Fatalf("Events: %v", err)
	}
	if history.calls != 1 || history.query.BeforeSeq != 5 || history.query.Limit != 20 {
		t.Fatalf("history calls=%d query=%+v", history.calls, history.query)
	}
	if page.ColdSource != "node" || len(page.Events) != 1 || page.Events[0].SessionID != "session-history" || !page.HasMore {
		t.Fatalf("unexpected event page: %+v", page)
	}
}

func TestOperationProjectionReplayDoesNotAdvanceSequenceOrPublishAgain(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	sess := seedSession(t, st, "projection-once", "projection-node", protocol.StatusIdle)
	pub := &fakePublisher{}
	svc := newTestSessionService(t, st, nil, nil, pub, allowAllProjector{})
	firstSeq, err := svc.AppendUserMessageOperationEvent(ctx, "stable-operation", sess.ID, "original text")
	if err != nil {
		t.Fatal(err)
	}
	secondSeq, err := svc.AppendUserMessageOperationEvent(ctx, "stable-operation", sess.ID, "original text")
	if err != nil {
		t.Fatal(err)
	}
	current, err := st.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatal(err)
	}
	if firstSeq != secondSeq || current.LastSeq != firstSeq || len(pub.events) != 1 {
		t.Fatalf("duplicate projection advanced/published: first=%d second=%d last=%d published=%d", firstSeq, secondSeq, current.LastSeq, len(pub.events))
	}
}

func TestAppendReturnsUnknownDispatchAndNeverDispatchesReplay(t *testing.T) {
	ctx := context.Background()
	st := openSessionTestStore(t)
	sess := seedSession(t, st, "unknown-dispatch", "unknown-node", protocol.StatusIdle)
	user, err := st.CreateUser(ctx, store.User{ID: "unknown-operator", Username: "unknown-operator", PasswordHash: "x"})
	if err != nil {
		t.Fatal(err)
	}
	dispatcher := &fakeDispatcher{store: st, err: errors.New("transport failed after handoff")}
	svc := newTestSessionService(t, st, dispatcher, nil, &fakePublisher{}, allowAllProjector{})
	req := AppendRequest{Text: "one intent", ClientToken: "unknown-send-token"}
	first, err := svc.Append(ctx, auth.Principal{User: user}, sess.ID, req)
	if err != nil {
		t.Fatal(err)
	}
	replay, err := svc.Append(ctx, auth.Principal{User: user}, sess.ID, req)
	if err != nil {
		t.Fatal(err)
	}
	if first.ReceiptState != "dispatch_unknown" || replay.ReceiptState != "dispatch_unknown" || first.CommandID != replay.CommandID || dispatcher.count != 1 {
		t.Fatalf("unknown handoff lost: first=%+v replay=%+v calls=%d", first, replay, dispatcher.count)
	}
}
