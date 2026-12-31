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

func TestSessionWorktreeCleanupAndArchiveWithCleanup(t *testing.T) {
	env := newTestEnv(t)
	nodeID, wsConn, sendFrame, _ := setupAdminAndNodeWS(t, env)
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()

	var mu sync.Mutex
	var lastReq protocol.WorktreeCleanupRequest
	var cleanupCalls int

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
			cleanupCalls++
			lastReq = args
			mu.Unlock()

			var out protocol.WorktreeCleanupResponse
			if !args.Force && args.SessionID == "sess-w4-dirty" {
				out = protocol.WorktreeCleanupResponse{
					Removed: false,
					Dirty:   true,
					Message: "worktree has uncommitted changes; pass force=true to discard",
				}
			} else {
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

	// 1. Non-worktree session -> 400 not_worktree.
	plainSess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:          "sess-w4-plain",
		NodeID:      nodeID,
		Source:      protocol.SourceNativeAgent,
		Engine:      protocol.EngineCodex,
		Title:       "Plain Session",
		Status:      protocol.StatusIdle,
		UseWorktree: false,
	})
	if err != nil {
		t.Fatalf("UpsertSession plain: %v", err)
	}
	resp, data := doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+plainSess.ID+"/worktree/cleanup", nil, nil)
	if resp.StatusCode != http.StatusBadRequest {
		t.Fatalf("expected 400 for non-worktree session, got %d: %s", resp.StatusCode, data)
	}

	// 2. Running worktree session -> 409 session_running.
	runSess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:          "sess-w4-running",
		NodeID:      nodeID,
		Source:      protocol.SourceNativeAgent,
		Engine:      protocol.EngineCodex,
		Title:       "Running Worktree Session",
		Status:      protocol.StatusRunning,
		UseWorktree: true,
	})
	if err != nil {
		t.Fatalf("UpsertSession running: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+runSess.ID+"/worktree/cleanup", nil, nil)
	if resp.StatusCode != http.StatusConflict {
		t.Fatalf("expected 409 for running session, got %d: %s", resp.StatusCode, data)
	}

	// 3. Dirty worktree without force -> 409 worktree_dirty.
	dirtySess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:          "sess-w4-dirty",
		NodeID:      nodeID,
		Source:      protocol.SourceNativeAgent,
		Engine:      protocol.EngineCodex,
		Project:     "demo",
		WorkDir:     "/tmp/wt/demo-dirty",
		Title:       "Dirty Worktree Session",
		Status:      protocol.StatusIdle,
		UseWorktree: true,
	})
	if err != nil {
		t.Fatalf("UpsertSession dirty: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+dirtySess.ID+"/worktree/cleanup", map[string]any{}, nil)
	if resp.StatusCode != http.StatusConflict {
		t.Fatalf("expected 409 worktree_dirty, got %d: %s", resp.StatusCode, data)
	}
	var dirtyOut struct {
		Error           string                           `json:"error"`
		WorktreeCleanup protocol.WorktreeCleanupResponse `json:"worktree_cleanup"`
	}
	if err := json.Unmarshal(data, &dirtyOut); err != nil {
		t.Fatalf("unmarshal dirty response: %v", err)
	}
	if dirtyOut.Error != "worktree_dirty" || !dirtyOut.WorktreeCleanup.Dirty {
		t.Fatalf("unexpected dirty payload: %+v", dirtyOut)
	}

	// 4. Dirty worktree with force=true -> 200 removed=true.
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+dirtySess.ID+"/worktree/cleanup", map[string]any{"force": true}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("expected 200 for forced cleanup, got %d: %s", resp.StatusCode, data)
	}
	var okOut struct {
		WorktreeCleanup protocol.WorktreeCleanupResponse `json:"worktree_cleanup"`
	}
	if err := json.Unmarshal(data, &okOut); err != nil || !okOut.WorktreeCleanup.Removed || !okOut.WorktreeCleanup.BranchDeleted {
		t.Fatalf("unexpected forced cleanup payload: %s (err=%v)", data, err)
	}

	// 5. Archive with cleanup_worktree=true archives cleanly even when node is offline.
	_ = wsConn.Close(1000, "test offline")
	if _, err := env.app.Store().UpsertNode(ctx, store.NodeRecord{
		ID:        "node-offline-w4",
		Name:      "offline-w4",
		PublicKey: "offline-test-pubkey-w4",
		Status:    "offline",
	}); err != nil {
		t.Fatalf("UpsertNode offline: %v", err)
	}
	offlineSess, err := env.app.Store().UpsertSession(ctx, store.SessionRecord{
		ID:          "sess-w4-arch-offline",
		NodeID:      "node-offline-w4",
		Source:      protocol.SourceNativeAgent,
		Engine:      protocol.EngineCodex,
		Project:     "demo",
		Title:       "Offline Worktree Archive",
		Status:      protocol.StatusIdle,
		UseWorktree: true,
	})
	if err != nil {
		t.Fatalf("UpsertSession offline: %v", err)
	}
	resp, data = doJSONReq(t, env.client, http.MethodPost, env.srv.URL+"/api/v1/sessions/"+offlineSess.ID+"/archive", map[string]any{
		"archived":         true,
		"cleanup_worktree": true,
	}, nil)
	if resp.StatusCode != http.StatusOK {
		t.Fatalf("archive with offline node must still succeed: %d %s", resp.StatusCode, data)
	}
	var archOut struct {
		Session struct {
			Archived bool `json:"archived"`
		} `json:"session"`
		WorktreeCleanup protocol.WorktreeCleanupResponse `json:"worktree_cleanup"`
	}
	if err := json.Unmarshal(data, &archOut); err != nil {
		t.Fatalf("unmarshal archive response: %v", err)
	}
	if !archOut.Session.Archived || archOut.WorktreeCleanup.Removed {
		t.Fatalf("expected archived=true and cleanup removed=false while offline, got %+v", archOut)
	}

	mu.Lock()
	defer mu.Unlock()
	if cleanupCalls != 2 || !lastReq.Force {
		t.Fatalf("expected 2 RPC calls ending with force=true, got calls=%d lastReq=%+v", cleanupCalls, lastReq)
	}
}
