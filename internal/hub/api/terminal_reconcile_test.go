package api

import (
	"context"
	"fmt"
	"io"
	"log/slog"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestReconcileNodeTerminalsBlocksCrossNodeHijackAndSanitizes(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	defer func() { _ = st.Close() }()

	for _, n := range []store.NodeRecord{
		{ID: "node-a", Name: "node-a", PublicKey: "pk-a", Status: "online"},
		{ID: "node-b", Name: "node-b", PublicKey: "pk-b", Status: "online"},
	} {
		if _, err := st.UpsertNode(ctx, n); err != nil {
			t.Fatalf("UpsertNode %s: %v", n.ID, err)
		}
	}
	for _, srec := range []store.SessionRecord{
		{ID: "sess-a", NodeID: "node-a", Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, NativeID: "na", Title: "A", Status: protocol.StatusIdle},
		{ID: "sess-b", NodeID: "node-b", Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, NativeID: "nb", Title: "B", Status: protocol.StatusIdle},
	} {
		if _, err := st.UpsertSession(ctx, srec); err != nil {
			t.Fatalf("UpsertSession %s: %v", srec.ID, err)
		}
	}

	s := &Server{
		store:               st,
		logger:              slog.New(slog.NewTextHandler(io.Discard, nil)),
		activeTerminals:     make(map[string]activeTerminalMeta),
		securityTelemetryAt: make(map[string]time.Time),
	}

	s.reconcileNodeTerminals(ctx, "node-a", []protocol.TerminalOpenResponse{
		{TerminalID: "tid-shared", SessionID: "sess-a", Shell: "/usr/bin/bash", CwdLabel: "/Users/alice/proj", PTYMode: "pty", Cols: 80, Rows: 24},
	})
	if got := s.activeTerminals["tid-shared"]; got.NodeID != "node-a" || got.Shell != "bash" || strings.Contains(got.CwdLabel, "/Users/alice") {
		t.Fatalf("unexpected node-a reconciled terminal: %+v", got)
	}

	// Node B tries to hijack node-a's terminal_id and flood >64 entries + bad id + bogus mode.
	attack := make([]protocol.TerminalOpenResponse, 0, 80)
	attack = append(attack, protocol.TerminalOpenResponse{
		TerminalID: "tid-shared", SessionID: "sess-b", Shell: "evil", PTYMode: "bogus",
	})
	attack = append(attack, protocol.TerminalOpenResponse{
		TerminalID: "bad id with spaces!", SessionID: "sess-b", Shell: "bash",
	})
	for i := 0; i < 75; i++ {
		attack = append(attack, protocol.TerminalOpenResponse{
			TerminalID: fmt.Sprintf("tid-b-%02d", i), SessionID: "sess-b", Shell: "/bin/sh", PTYMode: "bogus",
		})
	}
	s.reconcileNodeTerminals(ctx, "node-b", attack)

	if got := s.activeTerminals["tid-shared"]; got.NodeID != "node-a" || got.SessionID != "sess-a" {
		t.Fatalf("cross-node terminal hijack succeeded: %+v", got)
	}
	if _, badExists := s.activeTerminals["bad id with spaces!"]; badExists {
		t.Fatal("invalid terminal_id should have been rejected")
	}
	nodeBCount := 0
	for _, meta := range s.activeTerminals {
		if meta.NodeID == "node-b" {
			nodeBCount++
			if meta.PTYMode != "pipe" {
				t.Fatalf("expected unknown pty_mode normalized to pipe, got %q", meta.PTYMode)
			}
		}
	}
	if nodeBCount > maxReconciledTerminalsPerHello {
		t.Fatalf("expected node-b reconciled terminals capped at %d, got %d", maxReconciledTerminalsPerHello, nodeBCount)
	}
}

func TestPendingApprovalsLockOrderingUnderRace(t *testing.T) {
	ctx := context.Background()
	st, err := store.Open(t.TempDir())
	if err != nil {
		t.Fatalf("store.Open: %v", err)
	}
	defer func() { _ = st.Close() }()

	if _, err := st.UpsertNode(ctx, store.NodeRecord{ID: "node-p", Name: "node-p", PublicKey: "pk-p", Status: "online"}); err != nil {
		t.Fatalf("UpsertNode: %v", err)
	}
	if _, err := st.UpsertSession(ctx, store.SessionRecord{ID: "sess-p", NodeID: "node-p", Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, NativeID: "np", Title: "P", Status: protocol.StatusRunning}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	s := &Server{
		store:            st,
		logger:           slog.New(slog.NewTextHandler(io.Discard, nil)),
		pendingApprovals: make(map[string]map[string]protocol.ApprovalRequestPayload),
	}

	var wg sync.WaitGroup
	for i := 0; i < 8; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			reqID := fmt.Sprintf("req-%d", idx)
			s.addPendingApproval(protocol.ApprovalRequestPayload{
				SessionID: "sess-p",
				RequestID: reqID,
				ToolName:  "bash",
				Summary:   "test",
			})
			_ = s.listPendingApprovals("sess-p")
			_ = s.removePendingApproval("sess-p", reqID)
		}(i)
	}
	wg.Wait()
	s.clearPendingApprovals("sess-p")
	if got := s.listPendingApprovals("sess-p"); len(got) != 0 {
		t.Fatalf("expected 0 in-memory approvals, got %d", len(got))
	}
	rows, err := st.ListPendingApprovals(ctx)
	if err != nil || len(rows) != 0 {
		t.Fatalf("expected 0 persisted approvals, got %d (err=%v)", len(rows), err)
	}
}
