package realtime

import (
	"encoding/json"
	"fmt"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestBrokerMonotonicIDsAndSubscribeBackwardsCompat(t *testing.T) {
	b := NewBroker()

	// Publish historical events before plain Subscribe().
	b.Publish("session.event", map[string]any{"session_id": "s-1", "seq": 1})
	b.Publish("", map[string]any{"ignored": true})
	b.Publish("session.event", map[string]any{"session_id": "s-1", "seq": 2})

	id, ch, unsub := b.Subscribe()
	defer unsub()
	if id == "" {
		t.Fatal("expected non-empty subscriber ID")
	}

	// Plain Subscribe() must NOT replay buffered events.
	select {
	case ev := <-ch:
		t.Fatalf("plain Subscribe() unexpectedly received historical event: %+v", ev)
	default:
	}

	b.Publish("session.event", map[string]any{"session_id": "s-1", "seq": 3})

	select {
	case ev := <-ch:
		if ev.ID != 3 {
			t.Fatalf("expected event ID 3, got %d", ev.ID)
		}
		if ev.Type != "session.event" {
			t.Fatalf("expected type session.event, got %q", ev.Type)
		}
		if ev.SessionID != "s-1" {
			t.Fatalf("expected SessionID s-1, got %q", ev.SessionID)
		}
	case <-time.After(time.Second):
		t.Fatal("timed out waiting for live event")
	}
}

func TestBrokerLastEventIDReplayAndLiveContinuity(t *testing.T) {
	b := NewBroker()

	for i := 1; i <= 5; i++ {
		b.Publish("session.event", map[string]any{
			"session_id": "sess-1",
			"n":          i,
		})
	}

	_, ch, replay, unsub := b.SubscribeWithOptions(SubscribeFilter{
		LastEventID: 2,
	})
	defer unsub()

	if len(replay) != 3 {
		t.Fatalf("expected 3 replayed events (IDs 3,4,5), got %d", len(replay))
	}
	for idx, wantID := range []uint64{3, 4, 5} {
		if replay[idx].ID != wantID {
			t.Fatalf("replay[%d].ID = %d, want %d", idx, replay[idx].ID, wantID)
		}
	}

	b.Publish("session.event", map[string]any{"session_id": "sess-1", "n": 6})

	select {
	case ev := <-ch:
		if ev.ID != 6 {
			t.Fatalf("expected live event ID 6, got %d", ev.ID)
		}
	case <-time.After(time.Second):
		t.Fatal("timed out waiting for live event after replay")
	}
}

func TestBrokerReplayCursorIsScopedToBrokerGeneration(t *testing.T) {
	previousProcess := NewBroker()
	_, previousEvents, unsubscribePrevious := previousProcess.Subscribe()
	defer unsubscribePrevious()
	previousProcess.Publish("turn.completed", map[string]any{"turn_id": "old"})
	oldCursor := (<-previousEvents).Cursor

	currentProcess := NewBroker()
	currentProcess.Publish("turn.completed", map[string]any{"turn_id": "new-1"})
	currentProcess.Publish("turn.completed", map[string]any{"turn_id": "new-2"})

	_, _, replay, unsubscribe := currentProcess.SubscribeWithOptions(SubscribeFilter{
		Topics:          map[string]bool{"turn.completed": true},
		LastEventCursor: oldCursor,
	})
	defer unsubscribe()
	if len(replay) != 2 {
		t.Fatalf("reconnecting from a previous broker generation should replay current events, got %d", len(replay))
	}
	if got := string(replay[0].Data); !containsTurnID(got, "new-1") {
		t.Fatalf("first replayed event = %s, want new-1", got)
	}
	if got := string(replay[1].Data); !containsTurnID(got, "new-2") {
		t.Fatalf("second replayed event = %s, want new-2", got)
	}

	currentCursor := replay[0].Cursor
	_, _, sameGenerationReplay, unsubscribeSame := currentProcess.SubscribeWithOptions(SubscribeFilter{
		Topics:          map[string]bool{"turn.completed": true},
		LastEventCursor: currentCursor,
	})
	defer unsubscribeSame()
	if len(sameGenerationReplay) != 1 || !containsTurnID(string(sameGenerationReplay[0].Data), "new-2") {
		t.Fatalf("same-generation replay = %+v, want only new-2", sameGenerationReplay)
	}
}

func containsTurnID(data, id string) bool {
	return strings.Contains(data, `"turn_id":"`+id+`"`)
}

func TestBrokerFutureCursorReplaysCurrentEvents(t *testing.T) {
	b := NewBroker()
	_, events, unsubscribeEvents := b.Subscribe()
	defer unsubscribeEvents()
	b.Publish("turn.completed", map[string]any{"turn_id": "current"})
	currentEvent := <-events
	generation, _, _ := parseEventCursor(currentEvent.Cursor)
	_, _, currentReplay, sequence, unsubscribe := b.SubscribeWithOptionsAndSequence(SubscribeFilter{
		LastEventCursor: generation + ":99",
	})
	defer unsubscribe()
	if len(currentReplay) != 1 || sequence != 0 {
		t.Fatalf("future cursor should replay current events from sequence zero; replay=%d sequence=%d", len(currentReplay), sequence)
	}
}

func TestBrokerSubscriberOverflowClosesAndReplaysFromCursor(t *testing.T) {
	b := NewBroker()
	_, ch, unsubscribe := b.Subscribe()

	// Simulate an SSE client that successfully wrote the first event, then
	// stopped consuming its live channel. The broker must close this slow
	// subscriber once its bounded queue is exhausted.
	b.Publish("turn.completed", map[string]any{"turn_id": "received"})
	received := <-ch
	if received.Cursor == "" {
		t.Fatal("received event did not include a replay cursor")
	}

	for i := 0; i < subscriberBufferSize+1; i++ {
		b.Publish("turn.completed", map[string]any{"turn_id": fmt.Sprintf("queued-%d", i)})
	}

	closed := make(chan struct{})
	go func() {
		for range ch {
		}
		close(closed)
	}()
	select {
	case <-closed:
	case <-time.After(time.Second):
		t.Fatal("slow subscriber was not closed after queue overflow")
	}

	b.mu.Lock()
	if len(b.subs) != 0 {
		t.Fatalf("overflowed subscriber was not unregistered: %d subscribers remain", len(b.subs))
	}
	b.mu.Unlock()

	// The overflowed subscriber's last acknowledged cursor is still valid. A
	// reconnect from it must recover every event that was queued or triggered
	// the overflow, including the event that caused the close.
	_, _, replay, reconnect := b.SubscribeWithOptions(SubscribeFilter{
		Topics:          map[string]bool{"turn.completed": true},
		LastEventCursor: received.Cursor,
	})
	defer reconnect()
	if len(replay) != subscriberBufferSize+1 {
		t.Fatalf("reconnect replay length = %d, want %d", len(replay), subscriberBufferSize+1)
	}
	if replay[0].ID != received.ID+1 {
		t.Fatalf("reconnect replay starts at ID %d, want %d", replay[0].ID, received.ID+1)
	}
	if replay[len(replay)-1].ID != received.ID+subscriberBufferSize+1 {
		t.Fatalf("reconnect replay ends at ID %d, want %d", replay[len(replay)-1].ID, received.ID+subscriberBufferSize+1)
	}

	// The handler defers unsubscribe after observing a closed channel. Calling
	// it repeatedly, including concurrently, must remain harmless.
	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			unsubscribe()
		}()
	}
	wg.Wait()
}

func TestBrokerRingBufferWraparound(t *testing.T) {
	b := NewBroker()

	const total = replayBufferSize + 476 // 1500
	for i := 1; i <= total; i++ {
		b.Publish("tick", map[string]any{"n": i})
	}

	_, _, replayAll, unsubAll := b.SubscribeWithOptions(SubscribeFilter{
		LastEventID: 1,
	})
	defer unsubAll()

	if len(replayAll) != replayBufferSize {
		t.Fatalf("expected %d retained events after wraparound, got %d", replayBufferSize, len(replayAll))
	}
	wantFirst := uint64(total - replayBufferSize + 1) // 477
	if replayAll[0].ID != wantFirst {
		t.Fatalf("oldest retained event ID = %d, want %d", replayAll[0].ID, wantFirst)
	}
	if replayAll[len(replayAll)-1].ID != uint64(total) {
		t.Fatalf("newest retained event ID = %d, want %d", replayAll[len(replayAll)-1].ID, total)
	}
	for i := 1; i < len(replayAll); i++ {
		if replayAll[i].ID != replayAll[i-1].ID+1 {
			t.Fatalf("non-contiguous replay at index %d: %d -> %d", i, replayAll[i-1].ID, replayAll[i].ID)
		}
	}

	_, _, replayTail, unsubTail := b.SubscribeWithOptions(SubscribeFilter{
		LastEventID: uint64(total - 5),
	})
	defer unsubTail()
	if len(replayTail) != 5 {
		t.Fatalf("expected 5 tail events, got %d", len(replayTail))
	}
	if replayTail[0].ID != uint64(total-4) || replayTail[4].ID != uint64(total) {
		t.Fatalf("unexpected tail replay IDs: first=%d last=%d", replayTail[0].ID, replayTail[4].ID)
	}
}

func TestBrokerFilteringAndRoutingMetadata(t *testing.T) {
	b := NewBroker()

	// Seed events covering nested and top-level metadata shapes.
	b.Publish("session.event", map[string]any{
		"event": map[string]any{
			"session_id": "sess-a",
			"kind":       "assistant_delta",
		},
	}) // ID 1
	b.Publish("session.updated", map[string]any{
		"id":      "sess-a",
		"node_id": "node-1",
		"status":  "running",
	}) // ID 2
	b.Publish("session.updated", map[string]any{
		"session": map[string]any{
			"id":      "sess-b",
			"node_id": "node-2",
		},
	}) // ID 3
	b.Publish("workflow.updated", map[string]any{
		"job": map[string]any{
			"id":         "job-1",
			"node_id":    "node-1",
			"session_id": "sess-a",
		},
		"steps": []any{},
	}) // ID 4
	b.Publish("workflow.step_log", map[string]any{
		"job_id":  "job-1",
		"step_id": "step-1",
		"text":    "ok",
	}) // ID 5
	b.Publish("node.updated", map[string]any{
		"id":     "node-1",
		"status": "online",
	}) // ID 6
	b.Publish("service.updated", map[string]any{
		"id": "svc-1",
	}) // ID 7 (global/unscoped event)

	// Session filter: should match IDs 1, 2, 4 (NOT 3, 5, 6, 7).
	topics := map[string]bool{"session.event": true, "session.updated": true}
	_, sessCh, sessReplay, unsubSess := b.SubscribeWithOptions(SubscribeFilter{
		Topics:      topics,
		SessionID:   "sess-a",
		LastEventID: 1, // should only replay ID 2 (ID 1 is not > 1, ID 4 excluded by topic)
	})
	defer unsubSess()

	// Mutate caller's map after SubscribeWithOptions to verify defensive cloning.
	topics["node.updated"] = true

	if len(sessReplay) != 1 || sessReplay[0].ID != 2 {
		t.Fatalf("expected only event ID 2 in session+topic replay, got %+v", sessReplay)
	}

	// Job filter: should match IDs 4 and 5 only.
	_, _, jobReplay, unsubJob := b.SubscribeWithOptions(SubscribeFilter{
		JobID:       "job-1",
		LastEventID: 1,
	})
	defer unsubJob()
	if len(jobReplay) != 2 || jobReplay[0].ID != 4 || jobReplay[1].ID != 5 {
		t.Fatalf("expected job-1 replay IDs [4, 5], got %+v", jobReplay)
	}

	// Node filter: should match IDs 2, 4, 6.
	_, nodeCh, nodeReplay, unsubNode := b.SubscribeWithOptions(SubscribeFilter{
		NodeID:      "node-1",
		LastEventID: 1,
	})
	defer unsubNode()
	if len(nodeReplay) != 3 || nodeReplay[0].ID != 2 || nodeReplay[1].ID != 4 || nodeReplay[2].ID != 6 {
		t.Fatalf("expected node-1 replay IDs [2, 4, 6], got %+v", nodeReplay)
	}

	// Live filtered delivery check (including verifying mutated caller Topics didn't leak node.updated).
	b.Publish("node.updated", json.RawMessage(`{"id":"node-1","status":"offline"}`))
	b.Publish("session.event", map[string]any{"session_id": "sess-b"})
	b.Publish("session.event", map[string]any{"event": map[string]any{"session_id": "sess-a"}})

	select {
	case ev := <-sessCh:
		if ev.ID != 10 || ev.SessionID != "sess-a" {
			t.Fatalf("unexpected sessCh event: %+v", ev)
		}
	case <-time.After(time.Second):
		t.Fatal("timed out waiting for filtered sessCh event")
	}

	select {
	case ev := <-nodeCh:
		if ev.ID != 8 || ev.NodeID != "node-1" {
			t.Fatalf("unexpected nodeCh event: %+v", ev)
		}
	case <-time.After(time.Second):
		t.Fatal("timed out waiting for filtered nodeCh event")
	}
}

func TestBrokerConcurrentPublishSubscribeAndUnsubscribe(t *testing.T) {
	b := NewBroker()

	// Seed a few initial events so LastEventID > 0 exercises replay under concurrency.
	for i := 0; i < 10; i++ {
		b.Publish("session.event", map[string]any{"session_id": "s-race", "i": i})
	}

	const publishers = 4
	const perPublisher = 50
	const subscribers = 12

	var pubWG sync.WaitGroup
	var subWG sync.WaitGroup

	// Start concurrent subscribers that check replay+live monotonic continuity (no gaps/duplicates).
	for s := 0; s < subscribers; s++ {
		subWG.Add(1)
		go func(idx int) {
			defer subWG.Done()
			lastID := uint64((idx % 5) + 1)
			_, ch, replay, unsub := b.SubscribeWithOptions(SubscribeFilter{
				SessionID:   "s-race",
				LastEventID: lastID,
			})

			prevID := lastID
			for _, ev := range replay {
				if ev.ID <= prevID {
					t.Errorf("sub %d: non-monotonic replay ID %d <= %d", idx, ev.ID, prevID)
					unsub()
					return
				}
				prevID = ev.ID
			}

			deadline := time.After(2 * time.Second)
			received := 0
			for received < 20 {
				select {
				case ev, ok := <-ch:
					if !ok {
						unsub()
						return
					}
					if ev.ID <= prevID {
						t.Errorf("sub %d: non-monotonic live ID %d <= %d", idx, ev.ID, prevID)
					}
					prevID = ev.ID
					received++
				case <-deadline:
					unsub()
					return
				}
			}
			// Calling unsub multiple times concurrently must be safe.
			unsub()
			unsub()
		}(s)
	}

	for p := 0; p < publishers; p++ {
		pubWG.Add(1)
		go func(pid int) {
			defer pubWG.Done()
			for i := 0; i < perPublisher; i++ {
				b.Publish("session.event", map[string]any{
					"session_id": "s-race",
					"pub":        fmt.Sprintf("%d-%d", pid, i),
				})
				if i%10 == 0 {
					b.Publish("node.updated", map[string]any{"id": "n-other"})
				}
			}
		}(p)
	}

	pubWG.Wait()
	subWG.Wait()
}

func TestNodeHubOnlineNodeIDs(t *testing.T) {
	var nilHub *NodeHub
	if got := nilHub.OnlineNodeIDs(); len(got) != 0 {
		t.Fatalf("nil NodeHub.OnlineNodeIDs() = %v, want empty", got)
	}

	hub := NewNodeHub()
	if got := hub.OnlineNodeIDs(); len(got) != 0 {
		t.Fatalf("empty NodeHub.OnlineNodeIDs() = %v, want empty", got)
	}

	hub.Register("node-c", nil, nil)
	hub.Register("node-a", nil, nil)
	connB := hub.Register("node-b", nil, nil)

	got := hub.OnlineNodeIDs()
	want := []string{"node-a", "node-b", "node-c"}
	if len(got) != len(want) {
		t.Fatalf("OnlineNodeIDs() len = %d, want %d (%v)", len(got), len(want), got)
	}
	for i := range want {
		if got[i] != want[i] {
			t.Fatalf("OnlineNodeIDs()[%d] = %q, want %q (full=%v)", i, got[i], want[i], got)
		}
	}

	// Mutating returned slice must not affect NodeHub state.
	got[0] = "mutated"
	gotAgain := hub.OnlineNodeIDs()
	if gotAgain[0] != "node-a" {
		t.Fatalf("OnlineNodeIDs() mutated internal state: %v", gotAgain)
	}

	hub.Unregister("node-b", connB)
	gotAfterUnreg := hub.OnlineNodeIDs()
	if len(gotAfterUnreg) != 2 || gotAfterUnreg[0] != "node-a" || gotAfterUnreg[1] != "node-c" {
		t.Fatalf("after Unregister(node-b): got %v, want [node-a node-c]", gotAfterUnreg)
	}

	hub.Disconnect("node-a", "test")
	gotAfterDisc := hub.OnlineNodeIDs()
	if len(gotAfterDisc) != 1 || gotAfterDisc[0] != "node-c" {
		t.Fatalf("after Disconnect(node-a): got %v, want [node-c]", gotAfterDisc)
	}

	hub.CloseAll()
	if gotAfterClose := hub.OnlineNodeIDs(); len(gotAfterClose) != 0 {
		t.Fatalf("after CloseAll(): got %v, want empty", gotAfterClose)
	}
}
