package daemon_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestDaemonApprovalLoopFSRPCAndWorkflowStepLogs(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	subDir := filepath.Join(projDir, "src")
	if err := os.MkdirAll(subDir, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(subDir, "app.go"), []byte("package main\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatal(err)
	}
	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatal(err)
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	wsDone := make(chan error, 1)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-w63", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 12*time.Second)
		defer cancel()

		// FrameHello
		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		sendCmd := func(id, sessionID, action string, args any, nonce string) {
			rawArgs, _ := json.Marshal(args)
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-w63",
				SessionID: sessionID,
				Action:    action,
				Args:      rawArgs,
				Nonce:     nonce,
				IssuedAt:  time.Now().UTC(),
				ExpiresAt: time.Now().UTC().Add(time.Minute),
			})
			f, _ := protocol.NewFrame(protocol.FrameCommand, "f-"+id, signed)
			b, _ := protocol.EncodeFrame(f)
			if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
				t.Errorf("write cmd %s: %v", id, werr)
			}
		}

		// 1. Confirm-mode session.start -> ApprovalRequest -> session.approve(true) -> succeeds.
		sendCmd("cmd-appr-ok", "sess-appr-1", "session.start", protocol.SessionStartArgs{
			SessionID: "sess-appr-1",
			Engine:    protocol.EngineClaudeCode,
			Project:   "repo",
			Mode:      "confirm",
			Prompt:    "check repo",
		}, "n-1")

		var gotApprReq, gotApprRes bool
		for !gotApprRes {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			switch frame.Type {
			case protocol.FrameApprovalRequest:
				req, _ := protocol.DecodePayload[protocol.ApprovalRequestPayload](frame)
				if req.SessionID == "sess-appr-1" && req.RequestID != "" {
					gotApprReq = true
					sendCmd("cmd-appr-dec", "sess-appr-1", "session.approve", protocol.ApprovalDecisionArgs{
						SessionID: req.SessionID,
						RequestID: req.RequestID,
						Approved:  true,
						Reason:    "approved in test",
					}, "n-2")
				}
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "cmd-appr-ok" {
					if res.Status != "succeeded" {
						t.Errorf("expected approved turn to succeed, got %+v", res)
					}
					gotApprRes = true
				}
			}
		}
		if !gotApprReq {
			t.Fatal("expected FrameApprovalRequest for confirm mode")
		}

		// 2. Confirm-mode deny -> info + idle status + approval_denied result.
		sendCmd("cmd-appr-deny", "sess-appr-2", "session.start", protocol.SessionStartArgs{
			SessionID: "sess-appr-2",
			Engine:    protocol.EngineClaudeCode,
			Project:   "repo",
			Mode:      "confirm",
			Prompt:    "deny me",
		}, "n-3")

		var sawInfo, sawIdle, gotDenyRes bool
		for !gotDenyRes {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			switch frame.Type {
			case protocol.FrameApprovalRequest:
				req, _ := protocol.DecodePayload[protocol.ApprovalRequestPayload](frame)
				if req.SessionID == "sess-appr-2" {
					sendCmd("cmd-appr-deny-dec", "sess-appr-2", "session.approve", protocol.ApprovalDecisionArgs{
						SessionID: req.SessionID,
						RequestID: req.RequestID,
						Approved:  false,
						Reason:    "deny",
					}, "n-4")
				}
			case protocol.FrameStreamEvent:
				ev, _ := protocol.DecodePayload[protocol.TranscriptEvent](frame)
				if ev.SessionID == "sess-appr-2" {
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
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "cmd-appr-deny" {
					if res.Status != "failed" || res.ErrorCode != "approval_denied" {
						t.Errorf("expected failed/approval_denied, got %+v", res)
					}
					gotDenyRes = true
				}
			}
		}
		if !sawInfo || !sawIdle {
			t.Errorf("expected info and idle events on denied turn, sawInfo=%v sawIdle=%v", sawInfo, sawIdle)
		}

		// 3. RPC fs.list_dir and fs.search_files.
		sendRPC := func(id, method string, params any) protocol.RPCResponse {
			rawParams, _ := json.Marshal(params)
			f, _ := protocol.NewFrame(protocol.FrameRPCRequest, id, protocol.RPCRequest{
				Method: method,
				Params: rawParams,
			})
			b, _ := protocol.EncodeFrame(f)
			if werr := conn.Write(ctx, websocket.MessageText, b); werr != nil {
				t.Fatalf("write rpc %s: %v", method, werr)
			}
			for {
				_, msg, rerr := conn.Read(ctx)
				if rerr != nil {
					t.Fatalf("read rpc %s: %v", method, rerr)
				}
				rf, _ := protocol.DecodeFrame(msg)
				if rf.Type == protocol.FrameRPCResponse && rf.ID == id {
					resp, _ := protocol.DecodePayload[protocol.RPCResponse](rf)
					return resp
				}
			}
		}

		listResp := sendRPC("rpc-list-1", "fs.list_dir", protocol.FSListDirRequest{IncludeFiles: false})
		if !listResp.OK {
			t.Fatalf("fs.list_dir failed: %s", listResp.Error)
		}
		var dirOut protocol.FSListDirResponse
		if uerr := json.Unmarshal(listResp.Result, &dirOut); uerr != nil {
			t.Fatal(uerr)
		}
		if dirOut.Path != projDir || len(dirOut.Entries) != 1 || dirOut.Entries[0].Name != "src" {
			t.Fatalf("unexpected fs.list_dir output: %+v", dirOut)
		}

		searchResp := sendRPC("rpc-search-1", "fs.search_files", protocol.FSSearchFilesRequest{
			WorkDir: projDir,
			Query:   "app.go",
		})
		if !searchResp.OK {
			t.Fatalf("fs.search_files failed: %s", searchResp.Error)
		}
		var searchOut protocol.FSSearchFilesResponse
		if uerr := json.Unmarshal(searchResp.Result, &searchOut); uerr != nil {
			t.Fatal(uerr)
		}
		if len(searchOut.Files) != 1 || searchOut.Files[0] != "src/app.go" {
			t.Fatalf("unexpected fs.search_files output: %+v", searchOut)
		}

		// 4. workflow.run_step agent step WITHOUT session_id -> streams FrameWorkflowStepLog.
		sendCmd("cmd-wf-agent", "", "workflow.run_step", map[string]any{
			"job_id":   "job-1",
			"step_id":  "step-agent",
			"step_key": "review",
			"engine":   "claude_code",
			"project":  "repo",
			"prompt":   "review code",
		}, "n-5")

		var agentLogs []protocol.WorkflowStepLogPayload
		for {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			if frame.Type == protocol.FrameWorkflowStepLog {
				lg, _ := protocol.DecodePayload[protocol.WorkflowStepLogPayload](frame)
				if lg.StepID == "step-agent" {
					agentLogs = append(agentLogs, lg)
				}
			} else if frame.Type == protocol.FrameCommandResult {
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "cmd-wf-agent" {
					if res.Status != "succeeded" {
						t.Errorf("agent workflow step failed: %+v", res)
					}
					break
				}
			}
		}
		if len(agentLogs) == 0 {
			t.Fatal("expected FrameWorkflowStepLog frames for agent step without session_id")
		}
		if agentLogs[0].Seq <= 0 || agentLogs[0].JobID != "job-1" || agentLogs[0].CommandID != "cmd-wf-agent" {
			t.Fatalf("unexpected agent step log metadata: %+v", agentLogs[0])
		}
		if strings.Contains(agentLogs[0].Text, "sk-1234567890") {
			t.Fatalf("agent step log leaked secret: %q", agentLogs[0].Text)
		}

		// 5. workflow.run_step sandbox command step -> streams FrameWorkflowStepLog for stdout/stderr.
		sendCmd("cmd-wf-sb", "", "workflow.run_step", map[string]any{
			"job_id":   "job-1",
			"step_id":  "step-cmd",
			"step_key": "test",
			"project":  "repo",
			"command":  os.Args[0],
			"args":     []string{"--sandbox-stream-test"},
		}, "n-6")

		var sbLogs []protocol.WorkflowStepLogPayload
		for {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			if frame.Type == protocol.FrameWorkflowStepLog {
				lg, _ := protocol.DecodePayload[protocol.WorkflowStepLogPayload](frame)
				if lg.StepID == "step-cmd" {
					sbLogs = append(sbLogs, lg)
				}
			} else if frame.Type == protocol.FrameCommandResult {
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "cmd-wf-sb" {
					if res.Status != "succeeded" {
						t.Errorf("sandbox workflow step failed: %+v", res)
					}
					break
				}
			}
		}
		if len(sbLogs) < 2 {
			t.Fatalf("expected stdout and stderr FrameWorkflowStepLog frames for sandbox step, got %d", len(sbLogs))
		}
		var sawStdout, sawStderr bool
		for _, lg := range sbLogs {
			if strings.Contains(lg.Text, "sk-proj-") || strings.Contains(lg.Text, "ghp_") {
				t.Fatalf("sandbox step log leaked secret: %q", lg.Text)
			}
			if lg.Stream == "stdout" && strings.Contains(lg.Text, "step stdout line 1 [REDACTED]") {
				sawStdout = true
			}
			if lg.Stream == "stderr" && strings.Contains(lg.Text, "step stderr line 1 [REDACTED]") {
				sawStderr = true
			}
		}
		if !sawStdout || !sawStderr {
			t.Fatalf("expected redacted stdout and stderr step logs, got %+v", sbLogs)
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-w63",
		NodeName:       "w63-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.3.0-test")
	if err != nil {
		t.Fatal(err)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws wave63 test failed: %v", err)
		}
	case <-time.After(12 * time.Second):
		t.Fatal("timed out waiting for wave63 daemon ws tests")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}
