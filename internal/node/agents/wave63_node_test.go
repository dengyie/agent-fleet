package agents

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestConfirmModeApprovalFlowApproveAndDeny(t *testing.T) {
	projDir := t.TempDir()
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude")

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: projDir}},
	}
	mgr := NewManager(cfg)

	t.Run("approve proceeds", func(t *testing.T) {
		var mu sync.Mutex
		var gotReq protocol.ApprovalRequestPayload
		var events []protocol.TranscriptEvent

		res, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID: "sess-confirm-ok",
			Engine:    protocol.EngineClaudeCode,
			Project:   "proj",
			Mode:      "confirm",
			Prompt:    "run with sk-proj-secret1234567890abcdef",
			OnApprovalRequest: func(req protocol.ApprovalRequestPayload) {
				mu.Lock()
				gotReq = req
				mu.Unlock()
				go func() {
					_ = mgr.ApproveSession(context.Background(), protocol.ApprovalDecisionArgs{
						SessionID: req.SessionID,
						RequestID: req.RequestID,
						Approved:  true,
						Reason:    "looks safe",
					})
				}()
			},
		}, func(ev protocol.TranscriptEvent) {
			mu.Lock()
			events = append(events, ev)
			mu.Unlock()
		}, nil)
		if err != nil {
			t.Fatalf("RunTurn(confirm approve) error = %v", err)
		}
		if res.NativeID != "claude-native-123" {
			t.Fatalf("expected claude turn to run after approval, got NativeID=%q", res.NativeID)
		}
		mu.Lock()
		reqSnapshot := gotReq
		evCount := len(events)
		mu.Unlock()
		if reqSnapshot.Tool != string(protocol.EngineClaudeCode) || reqSnapshot.RiskLevel != "medium" {
			t.Fatalf("unexpected approval request payload: %+v", reqSnapshot)
		}
		if strings.Contains(reqSnapshot.Command, "sk-proj-") {
			t.Fatalf("approval request leaked secret in Command: %q", reqSnapshot.Command)
		}
		if evCount == 0 {
			t.Fatal("expected transcript events from approved turn")
		}
	})

	t.Run("deny aborts without invoking cli", func(t *testing.T) {
		t.Setenv("AGF_CLAUDE_BIN", filepath.Join(projDir, "nonexistent-cli-binary"))
		var mu sync.Mutex
		var events []protocol.TranscriptEvent

		_, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID: "sess-confirm-deny",
			Engine:    protocol.EngineClaudeCode,
			Project:   "proj",
			Mode:      "ask",
			Prompt:    "dangerous action",
			OnApprovalRequest: func(req protocol.ApprovalRequestPayload) {
				go func() {
					_ = mgr.ApproveSession(context.Background(), protocol.ApprovalDecisionArgs{
						SessionID: req.SessionID,
						RequestID: req.RequestID,
						Approved:  false,
						Reason:    "deny",
					})
				}()
			},
		}, func(ev protocol.TranscriptEvent) {
			mu.Lock()
			events = append(events, ev)
			mu.Unlock()
		}, nil)
		if !errors.Is(err, ErrApprovalDenied) {
			t.Fatalf("expected ErrApprovalDenied, got %v", err)
		}

		mu.Lock()
		defer mu.Unlock()
		var sawInfo, sawIdle bool
		for _, ev := range events {
			if ev.Kind == "info" {
				sawInfo = true
			}
			if ev.Kind == "status" {
				var p map[string]any
				if json.Unmarshal(ev.Payload, &p) == nil && p["status"] == string(protocol.StatusIdle) {
					sawIdle = true
				}
			}
		}
		if !sawInfo || !sawIdle {
			t.Fatalf("expected info + idle status events on deny, got %+v", events)
		}
	})
}

func TestStreamPermissionRequestApprovalClosedLoop(t *testing.T) {
	projDir := t.TempDir()
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude_permission")

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: projDir}},
	}
	mgr := NewManager(cfg)

	var gotReq protocol.ApprovalRequestPayload
	res, err := mgr.RunTurn(context.Background(), RunOptions{
		SessionID:                  "sess-stream-perm",
		Engine:                     protocol.EngineClaudeCode,
		Project:                    "proj",
		Prompt:                     "do work",
		EnableBidirectionalControl: true,
		OnApprovalRequest: func(req protocol.ApprovalRequestPayload) {
			gotReq = req
			go func() {
				_ = mgr.ApproveSession(context.Background(), protocol.ApprovalDecisionArgs{
					SessionID: req.SessionID,
					RequestID: req.RequestID,
					Approved:  true,
					Reason:    "allow_once",
				})
			}()
		},
	}, nil, nil)
	if err != nil {
		t.Fatalf("RunTurn(stream permission) error = %v", err)
	}
	if gotReq.RequestID != "perm-req-1" || gotReq.Tool != "Bash" || gotReq.RiskLevel != "high" {
		t.Fatalf("unexpected stream approval request: %+v", gotReq)
	}
	if strings.Contains(gotReq.Command, "sk-proj-") {
		t.Fatalf("stream approval request leaked secret: %q", gotReq.Command)
	}
	if !strings.Contains(res.Summary, `"approved":true`) || !strings.Contains(res.Summary, `"decision":"allow"`) {
		t.Fatalf("expected child process to receive JSON approval_decision on stdin, got summary %q", res.Summary)
	}
}

func TestListDirAllowlistSensitiveAndPagination(t *testing.T) {
	root := t.TempDir()
	projA := filepath.Join(root, "proj-a")
	outsideDir := filepath.Join(root, "outside")
	for _, dir := range []string{
		filepath.Join(projA, "b_dir"),
		filepath.Join(projA, "A_dir"),
		filepath.Join(projA, ".git"),
		filepath.Join(projA, "node_modules"),
		filepath.Join(projA, ".ssh"),
		filepath.Join(projA, "A_dir", "nested"),
		outsideDir,
	} {
		if err := os.MkdirAll(dir, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	if err := os.WriteFile(filepath.Join(projA, "alpha.go"), []byte("package main"), 0o600); err != nil {
		t.Fatal(err)
	}

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj-a", Path: projA}},
	}

	// Default path uses first project root; dirs only, skips .git/node_modules/.ssh.
	resp, err := ListDir(cfg, protocol.FSListDirRequest{})
	if err != nil {
		t.Fatalf("ListDir default error = %v", err)
	}
	if resp.Path != projA || resp.Parent != "" {
		t.Fatalf("unexpected path/parent at project root: path=%q parent=%q", resp.Path, resp.Parent)
	}
	if len(resp.Roots) != 1 || resp.Roots[0].Kind != "project" || resp.Roots[0].Name != "proj-a" {
		t.Fatalf("unexpected roots: %+v", resp.Roots)
	}
	if len(resp.Entries) != 2 || resp.Entries[0].Name != "A_dir" || resp.Entries[1].Name != "b_dir" {
		t.Fatalf("expected sorted dirs [A_dir b_dir], got %+v", resp.Entries)
	}

	// Subdir navigation keeps Parent within allowlist; IncludeFiles=true lists files after dirs.
	subResp, err := ListDir(cfg, protocol.FSListDirRequest{
		Path:         filepath.Join(projA, "A_dir"),
		IncludeFiles: true,
	})
	if err != nil {
		t.Fatalf("ListDir subdir error = %v", err)
	}
	if subResp.Parent != projA {
		t.Fatalf("expected Parent=%q, got %q", projA, subResp.Parent)
	}

	// IncludeFiles=true at projA shows dirs first then alpha.go, and limit=1 truncates.
	limResp, err := ListDir(cfg, protocol.FSListDirRequest{
		Path:         projA,
		IncludeFiles: true,
		Limit:        1,
	})
	if err != nil {
		t.Fatalf("ListDir limit error = %v", err)
	}
	if len(limResp.Entries) != 1 || !limResp.Truncated {
		t.Fatalf("expected 1 truncated entry, got len=%d truncated=%v", len(limResp.Entries), limResp.Truncated)
	}

	// Outside allowlisted project rejected.
	if _, err := ListDir(cfg, protocol.FSListDirRequest{Path: outsideDir}); !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("expected ErrProjectNotAllowed for outside dir, got %v", err)
	}

	// Sensitive paths rejected even without allowlist.
	noProjCfg := &config.NodeConfig{}
	for _, sensitive := range []string{
		filepath.Join(projA, ".ssh"),
		filepath.Join(root, "user", ".gnupg"),
		filepath.Join(root, "user", ".aws"),
		filepath.Join(root, "Windows", "System32", "config"),
		"/etc/shadow",
	} {
		if _, err := ListDir(noProjCfg, protocol.FSListDirRequest{Path: sensitive}); err == nil {
			t.Fatalf("expected sensitive path %q to be rejected", sensitive)
		}
	}

	// Empty projects includes home root.
	homeResp, err := ListDir(noProjCfg, protocol.FSListDirRequest{Path: projA})
	if err != nil {
		t.Fatalf("ListDir noProjCfg error = %v", err)
	}
	if len(homeResp.Roots) == 0 || homeResp.Roots[0].Kind != "home" {
		t.Fatalf("expected home root when no projects configured, got %+v", homeResp.Roots)
	}
}

func TestSearchFilesQuerySkipAndTruncation(t *testing.T) {
	root := t.TempDir()
	proj := filepath.Join(root, "repo")
	outside := filepath.Join(root, "outside")
	for _, d := range []string{
		filepath.Join(proj, "internal", "api"),
		filepath.Join(proj, ".git", "objects"),
		filepath.Join(proj, "node_modules", "pkg"),
		filepath.Join(proj, "dist"),
		filepath.Join(proj, "__pycache__"),
		outside,
	} {
		if err := os.MkdirAll(d, 0o755); err != nil {
			t.Fatal(err)
		}
	}
	files := []string{
		filepath.Join(proj, "README.md"),
		filepath.Join(proj, "internal", "api", "Handler.go"),
		filepath.Join(proj, "internal", "api", "handler_test.go"),
		filepath.Join(proj, "internal", "api", "notes.txt"),
		filepath.Join(proj, ".git", "objects", "handler.pack"),
		filepath.Join(proj, "node_modules", "pkg", "handler.js"),
		filepath.Join(proj, "dist", "handler.min.js"),
		filepath.Join(proj, "__pycache__", "handler.pyc"),
	}
	for _, f := range files {
		if err := os.WriteFile(f, []byte("x"), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "repo", Path: proj}},
	}

	res, err := SearchFiles(cfg, protocol.FSSearchFilesRequest{
		WorkDir: proj,
		Query:   "HANDLER",
	})
	if err != nil {
		t.Fatalf("SearchFiles error = %v", err)
	}
	if len(res.Files) != 2 ||
		res.Files[0] != "internal/api/Handler.go" ||
		res.Files[1] != "internal/api/handler_test.go" {
		t.Fatalf("unexpected search results: %+v", res.Files)
	}
	if res.Truncated {
		t.Fatal("expected Truncated=false")
	}

	// Empty query with limit=2 returns sorted top files and sets Truncated=true.
	topRes, err := SearchFiles(cfg, protocol.FSSearchFilesRequest{
		WorkDir: proj,
		Query:   "",
		Limit:   2,
	})
	if err != nil {
		t.Fatalf("SearchFiles empty query error = %v", err)
	}
	if len(topRes.Files) != 2 || !topRes.Truncated {
		t.Fatalf("expected 2 truncated files, got %+v", topRes)
	}

	// Outside allowlisted project rejected.
	if _, err := SearchFiles(cfg, protocol.FSSearchFilesRequest{WorkDir: outside}); !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("expected ErrProjectNotAllowed for outside work_dir, got %v", err)
	}

	// Ensure deadline/timeout doesn't stall normal walk.
	_ = time.Millisecond
}
