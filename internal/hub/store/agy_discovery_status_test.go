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

	if _, err := s.UpsertSession(ctx, SessionRecord{
		ID:        "agy-waiting-input",
		NodeID:    node.ID,
		Source:    protocol.SourceNativeAgent,
		Engine:    protocol.EngineAGY,
		NativeID:  "agy-nat-waiting",
		Title:     "AGY waiting preserved",
		Status:    protocol.StatusWaitingInput,
		UpdatedAt: now.Add(-5 * time.Minute),
	}); err != nil {
		t.Fatal(err)
	}
	gotWaitingPreserved, _, err := s.UpsertDiscoveredSession(ctx, node.ID, DiscoveredSessionInput{
		NativeID:  "agy-nat-waiting",
		Engine:    protocol.EngineAGY,
		Title:     "AGY waiting preserved",
		Status:    protocol.StatusIdle,
		UpdatedAt: now,
	})
	if err != nil {
		t.Fatal(err)
	}
	if gotWaitingPreserved.Status != protocol.StatusWaitingInput {
		t.Fatalf("AGY waiting_input status = %q, want waiting_input", gotWaitingPreserved.Status)
	}
}
