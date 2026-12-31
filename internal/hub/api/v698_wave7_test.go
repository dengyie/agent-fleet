package api_test

import (
	"context"
	"encoding/json"
	"net/http"
	"sync"
	"testing"

	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestBatchArchiveSessionsWithSafeWorktreeCleanup(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var mu sync.Mutex
	var calls []protocol.WorktreeCleanupRequest

	go func() {
		for {
			_, raw, err := wsConn.Read(ctx)
			if err != nil {
				return
			}
			frame, err := protocol.DecodeFrame(raw)
			if err != nil || frame.Type != protocol.FrameRPCRequest {
				continue
			}
			req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
			if err != nil || req.Method != "session.cleanup_worktree" {
				continue
			}
			var args protocol.WorktreeCleanupRequest
			_ = json.Unmarshal(req.Params, &args)

			mu.Lock()
			calls = append(calls, args)
			mu.Unlock()

			var out protocol.WorktreeCleanupResponse
			switch args.SessionID {
			case "sess-w7-dirty":
				out = protocol.WorktreeCleanupResponse{
					Removed: false,
					Dirty:   true,
					Message: "uncommitted edits",
				}
			default:
				out = protocol.WorktreeCleanupResponse{
					Removed:       true,
					BranchDeleted: true,
					Message:       "worktree removed",
				}
			}
			rawOut, _ := json.Marshal(out)
			sendFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{
				OK:     true,
				Result: rawOut,
			})
		}
	}()

	if _, err := env.app.Store().UpsertNode(ctx, store.NodeRecord{
		ID:        "node-offline-w7",
		Name:      "offline-w7",
		PublicKey: "offline-test-pubkey-w7",
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode offline: %v", err)
	}

	sessions := []store.SessionRecord{
		{ID: "sess-w7-clean", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, Project: "demo", Title: "Clean WT", Status: protocol.StatusIdle, UseWorktree: true},
		{ID: "sess-w7-dirty", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, Project: "demo", Title: "Dirty WT", Status: protocol.StatusIdle, UseWorktree: true},
		{ID: "sess-w7-offline", NodeID: "node-offline-w7", Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, Project: "demo", Title: "Offline WT", Status: protocol.StatusIdle, UseWorktree: true},
		{ID: "sess-w7-plain", NodeID: nodeID, Source: protocol.SourceNativeAgent, Engine: protocol.EngineCodex, Project: "demo", Title: "Plain", Status: protocol.StatusIdle, UseWorktree: false},
	}
	for _, rec := range sessions {
		if _, err := env.app.Store().UpsertSession(ctx, rec); err != nil {
			t.Fatalf("UpsertSession %s: %v", rec.ID, err)
		}
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"session_ids":      []string{"sess-w7-clean", "sess-w7-dirty", "sess-w7-offline", "sess-w7-plain"},
		"archived":         true,
		"cleanup_worktree": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", resp.StatusCode, data)
	}

	var out struct {
		Affected              int `json:"affected"`
		WorktreesCleaned      int `json:"worktrees_cleaned"`
		WorktreesAlreadyGone  int `json:"worktrees_already_gone"`
		WorktreesSkippedDirty int `json:"worktrees_skipped_dirty"`
		WorktreesFailed       int `json:"worktrees_failed"`
	}
	if err := json.Unmarshal(data, &out); err != nil {
		t.Fatalf("unmarshal response: %v", err)
	}
	if out.Affected != 4 || out.WorktreesCleaned != 1 || out.WorktreesSkippedDirty != 1 || out.WorktreesFailed != 1 {
		t.Fatalf("unexpected batch archive cleanup summary: %+v", out)
	}

	mu.Lock()
	defer mu.Unlock()
	if len(calls) != 2 {
		t.Fatalf("expected exactly 2 node RPC calls (clean + dirty), got %d: %+v", len(calls), calls)
	}
	for _, c := range calls {
		if c.Force {
			t.Fatalf("batch archive MUST never send force=true: %+v", c)
		}
	}
}

func TestBatchArchiveSessionsWithoutCleanupSkipsNodeRPC(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var mu sync.Mutex
	var calls int
	go func() {
		for {
			_, raw, err := wsConn.Read(ctx)
			if err != nil {
				return
			}
			frame, err := protocol.DecodeFrame(raw)
			if err != nil || frame.Type != protocol.FrameRPCRequest {
				continue
			}
			req, err := protocol.DecodePayload[protocol.RPCRequest](frame)
			if err != nil || req.Method != "session.cleanup_worktree" {
				continue
			}
			mu.Lock()
			calls++
			mu.Unlock()
			sendFrame(protocol.FrameRPCResponse, frame.ID, protocol.RPCResponse{OK: true})
		}
	}()

	if _, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:          "sess-w7-noclean",
		NodeID:      nodeID,
		Source:      protocol.SourceNativeAgent,
		Engine:      protocol.EngineCodex,
		Project:     "demo",
		Title:       "No Cleanup WT",
		Status:      protocol.StatusIdle,
		UseWorktree: true,
	}); err != nil {
		t.Fatalf("UpsertSession: %v", err)
	}

	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/archive-batch", map[string]any{
		"session_ids":      []string{"sess-w7-noclean"},
		"archived":         true,
		"cleanup_worktree": false,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200, got %d: %s", resp.StatusCode, data)
	}
	var out struct {
		Affected int `json:"affected"`
	}
	if err := json.Unmarshal(data, &out); err != nil || out.Affected != 1 {
		t.Fatalf("expected affected=1, got %s (err=%v)", data, err)
	}

	mu.Lock()
	defer mu.Unlock()
	if calls != 0 {
		t.Fatalf("expected 0 node RPC calls when cleanup_worktree=false, got %d", calls)
	}
}
