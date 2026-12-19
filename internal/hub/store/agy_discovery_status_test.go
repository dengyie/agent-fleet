package store

import (
	"context"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestUpsertDiscoveredSessionAGYTransitionsWithoutActiveCommand(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-agy-disc",
		Name:      "agy-box",
		PublicKey: "pk-agy",
		Status:    "online",
	})
	if err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}

	now := time.Now().UTC()

	// 1. Native AGY running with no active Hub command transitions immediately to StatusIdle
	// when entry.UpdatedAt > existing.UpdatedAt (even <30s old).
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-no-cmd-idle",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-1",
		Title:     "AGY idle transition",
		Status:    protocol.StatusRunning,
		UpdatedAt: now.Add(-10 * time.Second),
	}); err != nil {
		t.Fatal(err)
	}
	gotIdle, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-1",
		Engine:    protocol.EngineAGY,
		Title:     "AGY idle transition",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession agy->idle: %v", err)
	}
	if gotIdle.Status != protocol.StatusIdle {
		t.Fatalf("AGY without active command status = %q, want idle", gotIdle.Status)
	}

	// 2. Native AGY running with no active Hub command transitions immediately to StatusWaitingInput.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-no-cmd-wait",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-2",
		Title:     "AGY waiting transition",
		Status:    protocol.StatusRunning,
		UpdatedAt: now.Add(-10 * time.Second),
	}); err != nil {
		t.Fatal(err)
	}
	gotWait, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-2",
		Engine:    protocol.EngineAGY,
		Title:     "AGY waiting transition",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession agy->waiting_input: %v", err)
	}
	if gotWait.Status != protocol.StatusWaitingInput {
		t.Fatalf("AGY without active command status = %q, want waiting_input", gotWait.Status)
	}

	// 3. Native AGY running >30s old with equal/older UpdatedAt and no active command still demotes immediately.
	staleUpdated := now.Add(-45 * time.Second)
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-stale-no-cmd",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-3",
		Title:     "AGY >30s demote",
		Status:    protocol.StatusRunning,
		UpdatedAt: staleUpdated,
	}); err != nil {
		t.Fatal(err)
	}
	gotDemoted, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-3",
		Engine:    protocol.EngineAGY,
		Title:     "AGY >30s demote",
		Status:    protocol.StatusIdle,
		UpdatedAt: staleUpdated,
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession agy >30s demote: %v", err)
	}
	if gotDemoted.Status != protocol.StatusIdle {
		t.Fatalf("AGY >30s old without active command status = %q, want idle", gotDemoted.Status)
	}

	// 4. Native AGY running <30s old with stale/equal UpdatedAt stays running to avoid immediate flicker.
	recentUpdated := now.Add(-5 * time.Second)
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-recent-equal",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-4",
		Title:     "AGY <30s equal",
		Status:    protocol.StatusRunning,
		UpdatedAt: recentUpdated,
	}); err != nil {
		t.Fatal(err)
	}
	gotRecent, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-4",
		Engine:    protocol.EngineAGY,
		Title:     "AGY <30s equal",
		Status:    protocol.StatusIdle,
		UpdatedAt: recentUpdated,
	})
	if err != nil {
		t.Fatalf("UpsertDiscoveredSession agy <30s equal: %v", err)
	}
	if gotRecent.Status != protocol.StatusRunning {
		t.Fatalf("AGY <30s old with non-advancing UpdatedAt = %q, want running", gotRecent.Status)
	}

	// 5. Native AGY running WITH an active command (pending/dispatched/running) stays StatusRunning,
	// while terminal commands (e.g. succeeded) allow transition.
	for _, cmdStatus := range []string{"pending", "dispatched", "running", "succeeded"} {
		sessID := "agy-cmd-" + cmdStatus
		natID := "agy-nat-cmd-" + cmdStatus
		if _, err := s.UpsertSession(ctx, SessionRecord{
			ID:        sessID,
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  natID,
			Title:     "AGY cmd " + cmdStatus,
			Status:    protocol.StatusRunning,
			UpdatedAt: now.Add(-2 * time.Minute),
		}); err != nil {
			t.Fatal(err)
		}
		if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
			ClientToken: "tok-" + cmdStatus,
			NodeID:      node.ID,
			SessionID:   sessID,
			Action:      "session.send",
			Status:      cmdStatus,
		}); err != nil {
			t.Fatal(err)
		}
		gotCmd, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
			NativeID:  natID,
			Engine:    protocol.EngineAGY,
			Title:     "AGY cmd " + cmdStatus,
			Status:    protocol.StatusIdle,
			UpdatedAt: now,
		})
		if err != nil {
			t.Fatalf("UpsertDiscoveredSession cmd=%s: %v", cmdStatus, err)
		}
		want := protocol.StatusRunning
		if cmdStatus == "succeeded" {
			want = protocol.StatusIdle
		}
		if gotCmd.Status != want {
			t.Fatalf("AGY with command=%s status = %q, want %q", cmdStatus, gotCmd.Status, want)
		}
	}

	// 6. Non-AGY engine (claude_code) keeps the 10m guard, and waiting_input remains preserved.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "claude-recent-running",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "claude-nat-recent",
		Title:     "Claude recent",
		Status:    protocol.StatusRunning,
		UpdatedAt: now.Add(-2 * time.Minute),
	}); err != nil {
		t.Fatal(err)
	}
	gotClaude, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "claude-nat-recent",
		Engine:    protocol.EngineClaudeCode,
		Title:     "Claude recent",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotClaude.Status != protocol.StatusRunning {
		t.Fatalf("claude_code <10m running status = %q, want running", gotClaude.Status)
	}

	// 6. Non-AGY waiting_input remains preserved, while AGY waiting_input respects
	// pending_session_questions, active commands, and the 30s flicker guard.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "claude-waiting-input",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineClaudeCode,
		NativeID:  "claude-nat-waiting",
		Title:     "Claude waiting preserved",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now.Add(-5 * time.Minute),
	}); err != nil {
		t.Fatal(err)
	}
	gotClaudeWaiting, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "claude-nat-waiting",
		Engine:    protocol.EngineClaudeCode,
		Title:     "Claude waiting preserved",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotClaudeWaiting.Status != protocol.StatusWaitingInput {
		t.Fatalf("claude_code waiting_input status = %q, want waiting_input", gotClaudeWaiting.Status)
	}

	// 7. Native AGY waiting_input WITH a pending_session_questions row stays waiting_input.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-waiting-pending-q",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-waiting-q",
		Title:     "AGY waiting with question",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now.Add(-5 * time.Minute),
	}); err != nil {
		t.Fatal(err)
	}
	if _, err := s.SavePendingSessionQuestion(ctx, protocol.QuestionRequestPayload{
		SessionID: "agy-waiting-pending-q",
		RequestID: "req-agy-wait-1",
		Prompt:    "Approve action?",
		CreatedAt: now.Add(-5 * time.Minute),
	}); err != nil {
		t.Fatalf("SavePendingSessionQuestion: %v", err)
	}
	gotPendingQ, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-waiting-q",
		Engine:    protocol.EngineAGY,
		Title:     "AGY waiting with question",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotPendingQ.Status != protocol.StatusWaitingInput {
		t.Fatalf("AGY waiting_input with pending question = %q, want waiting_input", gotPendingQ.Status)
	}

	// 8. Native AGY waiting_input WITH an active command stays waiting_input,
	// while a terminal command allows transitioning to idle.
	for _, cmdStatus := range []string{"pending", "dispatched", "running", "succeeded"} {
		sessID := "agy-wait-cmd-" + cmdStatus
		natID := "agy-nat-wait-cmd-" + cmdStatus
		if _, err := s.UpsertSession(ctx, SessionRecord{
			ID:        sessID,
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  natID,
			Title:     "AGY wait cmd " + cmdStatus,
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: now.Add(-2 * time.Minute),
		}); err != nil {
			t.Fatal(err)
		}
		if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
			ClientToken: "tok-wait-" + cmdStatus,
			NodeID:      node.ID,
			SessionID:   sessID,
			Action:      "session.send",
			Status:      cmdStatus,
		}); err != nil {
			t.Fatal(err)
		}
		gotWaitCmd, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
			NativeID:  natID,
			Engine:    protocol.EngineAGY,
			Title:     "AGY wait cmd " + cmdStatus,
			Status:    protocol.StatusIdle,
			UpdatedAt: now,
		})
		if err != nil {
			t.Fatalf("UpsertDiscoveredSession wait cmd=%s: %v", cmdStatus, err)
		}
		want := protocol.StatusWaitingInput
		if cmdStatus == "succeeded" {
			want = protocol.StatusIdle
		}
		if gotWaitCmd.Status != want {
			t.Fatalf("AGY waiting_input with command=%s status = %q, want %q", cmdStatus, gotWaitCmd.Status, want)
		}
	}

	// 9. Native AGY waiting_input <30s old with non-advancing UpdatedAt stays waiting_input.
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-wait-recent-equal",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-wait-recent",
		Title:     "AGY wait <30s equal",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: recentUpdated,
	}); err != nil {
		t.Fatal(err)
	}
	gotWaitRecent, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-wait-recent",
		Engine:    protocol.EngineAGY,
		Title:     "AGY wait <30s equal",
		Status:    protocol.StatusIdle,
		UpdatedAt: recentUpdated,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotWaitRecent.Status != protocol.StatusWaitingInput {
		t.Fatalf("AGY waiting_input <30s old with non-advancing UpdatedAt = %q, want waiting_input", gotWaitRecent.Status)
	}

	// 10. Native AGY waiting_input without active command or pending question transitions to idle
	// (both advancing UpdatedAt and >30s old) and transitions to running (resumed in terminal).
	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-wait-advancing-idle",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-wait-adv-idle",
		Title:     "AGY wait advancing idle",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now.Add(-10 * time.Second),
	}); err != nil {
		t.Fatal(err)
	}
	gotWaitAdvIdle, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-wait-adv-idle",
		Engine:    protocol.EngineAGY,
		Title:     "AGY wait advancing idle",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotWaitAdvIdle.Status != protocol.StatusIdle {
		t.Fatalf("AGY waiting_input advancing UpdatedAt -> idle = %q, want idle", gotWaitAdvIdle.Status)
	}

	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-wait-stale-idle",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-wait-stale-idle",
		Title:     "AGY wait stale idle",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: staleUpdated,
	}); err != nil {
		t.Fatal(err)
	}
	gotWaitStaleIdle, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-wait-stale-idle",
		Engine:    protocol.EngineAGY,
		Title:     "AGY wait stale idle",
		Status:    protocol.StatusIdle,
		UpdatedAt: staleUpdated,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotWaitStaleIdle.Status != protocol.StatusIdle {
		t.Fatalf("AGY waiting_input >30s old -> idle = %q, want idle", gotWaitStaleIdle.Status)
	}

	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-wait-resumed-running",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-wait-running",
		Title:     "AGY wait resumed running",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now.Add(-10 * time.Second),
	}); err != nil {
		t.Fatal(err)
	}
	gotWaitRunning, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-wait-running",
		Engine:    protocol.EngineAGY,
		Title:     "AGY wait resumed running",
		Status:    protocol.StatusRunning,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotWaitRunning.Status != protocol.StatusRunning {
		t.Fatalf("AGY waiting_input resumed -> running = %q, want running", gotWaitRunning.Status)
	}
}

func TestReconcileStaleRunningSessionsAGYWaitingInput(t *testing.T) {
	s := openTestStore(t)
	ctx := context.Background()

	node, err := s.UpsertNode(ctx, NodeRecord{
		ID:        "node-agy-rec",
		Name:      "agy-rec-node",
		PublicKey: "pk-agy-rec",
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
			ID:        "agy-rec-stale-no-guard",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-1",
			Title:     "Stale AGY waiting no guard",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-finished-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-2",
			Title:     "Stale AGY waiting finished cmd",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-pending-q",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-3",
			Title:     "Stale AGY waiting pending question",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-pending-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-4",
			Title:     "Stale AGY waiting pending cmd",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-dispatched-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-5",
			Title:     "Stale AGY waiting dispatched cmd",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-running-cmd",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-6",
			Title:     "Stale AGY waiting running cmd",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-fresh-waiting",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-7",
			Title:     "Fresh AGY waiting",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: freshTime,
		},
		{
			ID:        "claude-rec-stale-waiting",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineClaudeCode,
			NativeID:  "claude-rec-1",
			Title:     "Stale Claude waiting",
			Status:    protocol.StatusWaitingInput,
			UpdatedAt: staleTime,
		},
		{
			ID:        "agy-rec-stale-approval",
			NodeID:    node.ID,
			Source:    protocol.SourceNativeAgent,
			Engine:    protocol.EngineAGY,
			NativeID:  "agy-rec-8",
			Title:     "Stale AGY waiting approval",
			Status:    protocol.StatusWaitingApproval,
			UpdatedAt: staleTime,
		},
	}
	for _, sess := range sessions {
		if _, err := s.UpsertSession(ctx, sess); err != nil {
			t.Fatalf("UpsertSession %s: %v", sess.ID, err)
		}
	}

	if _, err := s.SavePendingSessionQuestion(ctx, protocol.QuestionRequestPayload{
		SessionID: "agy-rec-stale-pending-q",
		RequestID: "req-rec-1",
		Prompt:    "Need input",
		CreatedAt: staleTime,
	}); err != nil {
		t.Fatalf("SavePendingSessionQuestion: %v", err)
	}

	for _, tc := range []struct {
		sessID string
		status string
	}{
		{"agy-rec-stale-finished-cmd", "succeeded"},
		{"agy-rec-stale-pending-cmd", "pending"},
		{"agy-rec-stale-dispatched-cmd", "dispatched"},
		{"agy-rec-stale-running-cmd", "running"},
	} {
		if _, _, err := s.CreateOrGetCommand(ctx, CommandRecord{
			ClientToken: "tok-rec-" + tc.sessID,
			NodeID:      node.ID,
			SessionID:   tc.sessID,
			Action:      "session.send",
			Status:      tc.status,
		}); err != nil {
			t.Fatalf("CreateOrGetCommand %s: %v", tc.sessID, err)
		}
	}

	affected, err := s.ReconcileStaleRunningSessions(ctx, now.Add(-30*time.Minute))
	if err != nil {
		t.Fatalf("ReconcileStaleRunningSessions: %v", err)
	}
	if affected != 2 {
		t.Fatalf("expected 2 reconciled AGY waiting_input sessions, got %d", affected)
	}

	want := map[string]protocol.SessionStatus{
		"agy-rec-stale-no-guard":       protocol.StatusIdle,
		"agy-rec-stale-finished-cmd":   protocol.StatusIdle,
		"agy-rec-stale-pending-q":      protocol.StatusWaitingInput,
		"agy-rec-stale-pending-cmd":    protocol.StatusWaitingInput,
		"agy-rec-stale-dispatched-cmd": protocol.StatusWaitingInput,
		"agy-rec-stale-running-cmd":    protocol.StatusWaitingInput,
		"agy-rec-fresh-waiting":        protocol.StatusWaitingInput,
		"claude-rec-stale-waiting":     protocol.StatusWaitingInput,
		"agy-rec-stale-approval":       protocol.StatusWaitingApproval,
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
