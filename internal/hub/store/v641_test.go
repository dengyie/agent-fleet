package store

import (
	"context"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestMarkStaleNodesOffline(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	now := time.Now().UTC().Truncate(time.Millisecond)
	recentSeen := now.Add(-1 * time.Minute)
	staleRecentSeen := now.Add(-5 * time.Minute)
	activeOldSeen := now.Add(-10 * time.Minute)
	alreadyOfflineSeen := now.Add(-2 * time.Hour)

	seeds := []NodeRecord{
		{
			ID:         "node-active",
			Name:       "active-node",
			PublicKey:  "pk-active",
			Status:     "online",
			LastSeenAt: &activeOldSeen,
		},
		{
			ID:         "node-recent",
			Name:       "recent-node",
			PublicKey:  "pk-recent",
			Status:     "online",
			LastSeenAt: &recentSeen,
		},
		{
			ID:         "node-stale-recent",
			Name:       "stale-recent-node",
			PublicKey:  "pk-stale-recent",
			Status:     "online",
			LastSeenAt: &staleRecentSeen,
		},
		{
			ID:         "node-stale-nil",
			Name:       "stale-nil-node",
			PublicKey:  "pk-stale-nil",
			Status:     "online",
			LastSeenAt: nil,
		},
		{
			ID:         "node-already-offline",
			Name:       "already-offline-node",
			PublicKey:  "pk-already-offline",
			Status:     "offline",
			LastSeenAt: &alreadyOfflineSeen,
		},
	}
	for _, n := range seeds {
		if _, err := s.UpsertNode(ctx, n); err != nil {
			t.Fatalf("UpsertNode %s: %v", n.ID, err)
		}
	}

	transitioned, err := s.MarkStaleNodesOffline(ctx, []string{"node-active"}, now.Add(-3*time.Minute))
	if err != nil {
		t.Fatalf("MarkStaleNodesOffline: %v", err)
	}
	if len(transitioned) != 2 {
		t.Fatalf("expected 2 transitioned nodes, got %d: %+v", len(transitioned), transitioned)
	}

	byID := make(map[string]NodeRecord, len(transitioned))
	for _, n := range transitioned {
		byID[n.ID] = n
	}

	staleRec, ok := byID["node-stale-recent"]
	if !ok {
		t.Fatalf("expected node-stale-recent in transitioned list: %+v", transitioned)
	}
	if staleRec.Status != "offline" {
		t.Fatalf("expected transitioned status offline, got %q", staleRec.Status)
	}
	if staleRec.LastSeenAt == nil || !staleRec.LastSeenAt.Equal(staleRecentSeen) {
		t.Fatalf("expected pre-update LastSeenAt %v preserved, got %v", staleRecentSeen, staleRec.LastSeenAt)
	}

	staleNil, ok := byID["node-stale-nil"]
	if !ok {
		t.Fatalf("expected node-stale-nil in transitioned list: %+v", transitioned)
	}
	if staleNil.Status != "offline" || staleNil.LastSeenAt != nil {
		t.Fatalf("expected node-stale-nil status=offline and LastSeenAt=nil, got %+v", staleNil)
	}

	wantStatus := map[string]string{
		"node-active":          "online",
		"node-recent":          "online",
		"node-stale-recent":    "offline",
		"node-stale-nil":       "offline",
		"node-already-offline": "offline",
	}
	for id, want := range wantStatus {
		got, err := s.GetNode(ctx, id)
		if err != nil {
			t.Fatalf("GetNode %s: %v", id, err)
		}
		if got.Status != want {
			t.Fatalf("node %s status = %q, want %q", id, got.Status, want)
		}
	}
}

func TestReconcileStaleRunningSessions(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-rec",
		Name:      "rec-node",
		PublicKey: "pk-rec",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Now().UTC().Truncate(time.Millisecond)
	staleTime := now.Add(-45 * time.Minute)
	freshTime := now.Add(-10 * time.Minute)

	sessions := []SessionRecord{
		{
			ID:        "sess-stale-no-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "nat-1",
			Title:     "Stale no cmd",
			Status:    protocol.StatusRunning,
			UpdatedAt: staleTime,
		},
		{
			ID:        "sess-stale-finished-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "nat-2",
			Title:     "Stale finished cmd",
			Status:    protocol.StatusRunning,
			UpdatedAt: staleTime,
		},
		{
			ID:        "sess-stale-pending-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "nat-3",
			Title:     "Stale pending cmd",
			Status:    protocol.StatusRunning,
			UpdatedAt: staleTime,
		},
		{
			ID:        "sess-stale-dispatched-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "nat-4",
			Title:     "Stale dispatched cmd",
			Status:    protocol.StatusRunning,
			UpdatedAt: staleTime,
		},
		{
			ID:        "sess-stale-running-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "nat-5",
			Title:     "Stale running cmd",
			Status:    protocol.StatusRunning,
			UpdatedAt: staleTime,
		},
		{
			ID:        "sess-fresh-running",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineCodex,
			NativeID:  "nat-6",
			Title:     "Fresh running",
			Status:    protocol.StatusRunning,
			UpdatedAt: freshTime,
		},
		{
			ID:        "sess-stale-waiting",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineCodex,
			NativeID:  "nat-7",
			Title:     "Stale waiting approval",
			Status:    protocol.StatusWaitingApproval,
			UpdatedAt: staleTime,
		},
	}
	for _, sess := range sessions {
		if _, err := s.UpsertSession(ctx, sess); err != nil {
			t.Fatalf("UpsertSession %s: %v", sess.ID, err)
		}
	}

	commands := []CommandRecord{
		{
			ID:          "cmd-finished",
			ClientToken: "tok-finished",
			NodeID:      node.ID,
			SessionID:   "sess-stale-finished-cmd",
			Action:      "send_prompt",
			Status:      "succeeded",
		},
		{
			ID:          "cmd-pending",
			ClientToken: "tok-pending",
			NodeID:      node.ID,
			SessionID:   "sess-stale-pending-cmd",
			Action:      "send_prompt",
			Status:      "pending",
		},
		{
			ID:          "cmd-dispatched",
			ClientToken: "tok-dispatched",
			NodeID:      node.ID,
			SessionID:   "sess-stale-dispatched-cmd",
			Action:      "send_prompt",
			Status:      "dispatched",
		},
		{
			ID:          "cmd-running",
			ClientToken: "tok-running",
			NodeID:      node.ID,
			SessionID:   "sess-stale-running-cmd",
			Action:      "send_prompt",
			Status:      "running",
		},
	}
	for _, cmd := range commands {
		if _, _, err := s.CreateOrGetCommand(ctx, cmd); err != nil {
			t.Fatalf("CreateOrGetCommand %s: %v", cmd.ID, err)
		}
	}

	affected, err := s.ReconcileStaleRunningSessions(ctx, now.Add(-30*time.Minute))
	if err != nil {
		t.Fatalf("ReconcileStaleRunningSessions: %v", err)
	}
	if affected != 2 {
		t.Fatalf("expected 2 reconciled sessions, got %d", affected)
	}

	want := map[string]protocol.SessionStatus{
		"sess-stale-no-cmd":         protocol.StatusIdle,
		"sess-stale-finished-cmd":   protocol.StatusIdle,
		"sess-stale-pending-cmd":    protocol.StatusRunning,
		"sess-stale-dispatched-cmd": protocol.StatusRunning,
		"sess-stale-running-cmd":    protocol.StatusRunning,
		"sess-fresh-running":        protocol.StatusRunning,
		"sess-stale-waiting":        protocol.StatusWaitingApproval,
	}
	for id, wantStatus := range want {
		got, err := s.GetSession(ctx, id)
		if err != nil {
			t.Fatalf("GetSession %s: %v", id, err)
		}
		if got.Status != wantStatus {
			t.Fatalf("session %s status = %q, want %q", id, got.Status, wantStatus)
		}
	}
}

func TestUpsertDiscoveredSessionReconcilesStaleRunning(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-disc",
		Name:      "disc-node",
		PublicKey: "pk-disc",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Now().UTC()

	// 1. Active (<10m) running session should remain running when discovery reports idle.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-active-turn",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "nat-active-turn",
		Title:     "Active turn",
		Status:    protocol.StatusRunning,
		UpdatedAt: now.Add(-2 * time.Minute),
	}); err != nil {
		t.Fatalf("UpsertSession active: %v", err)
	}

	resActive, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-active-turn",
		Engine:    protocol.EngineClaudeCode,
		Title:     "Active turn",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession active: created=%v err=%v", created, err)
	}
	if resActive.Status != protocol.StatusRunning {
		t.Fatalf("expected recent running session to stay running, got %q", resActive.Status)
	}

	// 2. Stale (>10m) running session should transition to idle when discovery reports idle.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-stale-turn",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "nat-stale-turn",
		Title:     "Stale turn",
		Status:    protocol.StatusRunning,
		UpdatedAt: now.Add(-15 * time.Minute),
	}); err != nil {
		t.Fatalf("UpsertSession stale: %v", err)
	}

	resStale, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-stale-turn",
		Engine:    protocol.EngineClaudeCode,
		Title:     "Stale turn",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession stale: created=%v err=%v", created, err)
	}
	if resStale.Status != protocol.StatusIdle {
		t.Fatalf("expected stale running session (>10m) to reconcile to idle, got %q", resStale.Status)
	}
	gotStale, err := s.GetSession(ctx, "sess-stale-turn")
	if err != nil {
		t.Fatalf("GetSession stale: %v", err)
	}
	if gotStale.Status != protocol.StatusIdle {
		t.Fatalf("DB status = %q, want idle", gotStale.Status)
	}

	// 3. waiting_approval (>10m) should remain waiting_approval when discovery reports idle.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "sess-waiting-turn",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineCodex,
		NativeID:  "nat-waiting-turn",
		Title:     "Waiting turn",
		Status:    protocol.StatusWaitingApproval,
		UpdatedAt: now.Add(-15 * time.Minute),
	}); err != nil {
		t.Fatalf("UpsertSession waiting: %v", err)
	}

	resWaiting, created, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "nat-waiting-turn",
		Engine:    protocol.EngineCodex,
		Title:     "Waiting turn",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil || created {
		t.Fatalf("UpsertDiscoveredSession waiting: created=%v err=%v", created, err)
	}
	if resWaiting.Status != protocol.StatusWaitingApproval {
		t.Fatalf("expected waiting_approval to be preserved, got %q", resWaiting.Status)
	}
}
