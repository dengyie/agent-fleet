package daemon_test

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func TestDaemonWorkflowCancelStepAndAGYLoginEvents(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_AGY_LOGIN_BIN", os.Args[0])
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_DAEMON_SLOW_STEP", "1")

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
		if err := verifyRequestHandshake(r, nodePub, "node-w2b", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 10*time.Second)
		defer cancel()

		// Expect FrameHello.
		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		sendCmd := func(id, action string, args any, nonce string) {
			rawArgs, _ := json.Marshal(args)
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-w2b",
				SessionID: "sess-wf-cancel",
				Action:    action,
				Args:      rawArgs,
				Nonce:     nonce,
				IssuedAt:  time.Now().UTC(),
				ExpiresAt: time.Now().UTC().Add(time.Minute),
			})
			f, _ := protocol.NewFrame(protocol.FrameCommand, "f-"+id, signed)
			b, _ := protocol.EncodeFrame(f)
			if err := conn.Write(ctx, websocket.MessageText, b); err != nil {
				t.Errorf("write %s: %v", action, err)
			}
		}

		// 1. Start a slow sandbox workflow step, wait for ack, then send workflow.cancel_step.
		sendCmd("cmd-wf-slow", "workflow.run_step", map[string]any{
			"job_id":   "job-cancel",
			"step_id":  "step-slow",
			"step_key": "slow",
			"project":  "repo",
			"command":  os.Args[0],
		}, "n-wf-slow")

		// Wait for CommandAck for cmd-wf-slow before cancelling.
		for {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			if f.Type == protocol.FrameCommandAck {
				ack, _ := protocol.DecodePayload[protocol.CommandAck](f)
				if ack.CommandID == "cmd-wf-slow" {
					break
				}
			}
		}

		// Give sandbox step a moment to spawn child and register workflowCancels.
		time.Sleep(80 * time.Millisecond)

		sendCmd("cmd-wf-cancel", "workflow.cancel_step", protocol.WorkflowCancelStepArgs{
			CommandID: "cmd-wf-slow",
			JobID:     "job-cancel",
			StepID:    "step-slow",
		}, "n-wf-cancel")

		var gotSlowCancelled, gotCancelRes bool
		for !gotSlowCancelled || !gotCancelRes {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			if f.Type == protocol.FrameCommandResult {
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				switch res.CommandID {
				case "cmd-wf-slow":
					if res.Status != "cancelled" {
						t.Errorf("expected cmd-wf-slow cancelled, got %+v", res)
					}
					gotSlowCancelled = true
				case "cmd-wf-cancel":
					if res.Status != "succeeded" {
						t.Errorf("expected cmd-wf-cancel succeeded, got %+v", res)
					}
					var out struct {
						Cancelled bool `json:"cancelled"`
					}
					if json.Unmarshal(res.Output, &out) != nil || !out.Cancelled {
						t.Errorf("expected cancelled=true in cancel output, got %s", string(res.Output))
					}
					gotCancelRes = true
				}
			}
		}

		// 2. Test agy.login.start -> FrameAGYLoginEvent(url) -> token write -> FrameAGYLoginEvent(completed).
		t.Setenv("AGF_DAEMON_SLOW_STEP", "")
		t.Setenv("AGF_DAEMON_LOGIN_HELPER", "1")
		sendCmd("cmd-agy-login", "agy.login.start", protocol.AGYLoginStartArgs{
			Slot:         4,
			SessionToken: "ws-tok-4",
		}, "n-login-1")

		var gotLoginStartRes, gotURLEvent, gotCompletedEvent bool
		for !gotLoginStartRes || !gotURLEvent || !gotCompletedEvent {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			switch f.Type {
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-agy-login" {
					if res.Status != "succeeded" {
						t.Errorf("agy.login.start failed: %+v", res)
					}
					gotLoginStartRes = true
				}
			case protocol.FrameAGYLoginEvent:
				ev, _ := protocol.DecodePayload[protocol.AGYLoginEventPayload](f)
				if ev.Slot == 4 && ev.SessionToken == "ws-tok-4" {
					if ev.Event == "url" && ev.URL != "" {
						gotURLEvent = true
						// Switch helper away from login sleep so usage probe succeeds, then write oauth token.
						t.Setenv("AGF_DAEMON_LOGIN_HELPER", "")
						cliDir4, _ := agents.AGYSlotCLIDir(4)
						if werr := os.WriteFile(filepath.Join(cliDir4, "antigravity-oauth-token"), []byte(`{"id_token_email":"ws4@example.com"}`), 0o600); werr != nil {
							t.Errorf("write oauth token: %v", werr)
						}
					} else if ev.Event == "completed" {
						if ev.Email != "ws4@example.com" || len(ev.AGYSlots) != 11 {
							t.Errorf("unexpected completed login event: %+v", ev)
						}
						gotCompletedEvent = true
					}
				}
			}
		}

		// 3. Test agy.login.cancel on slot 5.
		t.Setenv("AGF_DAEMON_LOGIN_HELPER", "1")
		sendCmd("cmd-agy-login-5", "agy.login.start", protocol.AGYLoginStartArgs{
			Slot:         5,
			SessionToken: "ws-tok-5",
		}, "n-login-5")

		for {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			if f.Type == protocol.FrameAGYLoginEvent {
				ev, _ := protocol.DecodePayload[protocol.AGYLoginEventPayload](f)
				if ev.Slot == 5 && ev.SessionToken == "ws-tok-5" && ev.Event == "url" {
					break
				}
			}
		}

		sendCmd("cmd-agy-cancel-5", "agy.login.cancel", protocol.AGYLoginCancelArgs{
			Slot:         5,
			SessionToken: "ws-tok-5",
		}, "n-cancel-5")

		var gotCancel5Res, gotCancelled5Ev bool
		for !gotCancel5Res || !gotCancelled5Ev {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, _ := protocol.DecodeFrame(msg)
			switch f.Type {
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](f)
				if res.CommandID == "cmd-agy-cancel-5" && res.Status == "succeeded" {
					gotCancel5Res = true
				}
			case protocol.FrameAGYLoginEvent:
				ev, _ := protocol.DecodePayload[protocol.AGYLoginEventPayload](f)
				if ev.Slot == 5 && ev.SessionToken == "ws-tok-5" && ev.Event == "cancelled" {
					gotCancelled5Ev = true
				}
			}
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-w2b",
		NodeName:       "w2b-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.2.0-test")
	if err != nil {
		t.Fatal(err)
	}
	defer d.Close()

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws wave2b test failed: %v", err)
		}
	case <-time.After(10 * time.Second):
		t.Fatal("timed out waiting for wave2b daemon ws tests")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}

func TestDaemonStartSeqAccountSlotAndSelfRestartHook(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_DAEMON_AGY_HELPER", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "agy-default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))

	// Seed isolated slot 2 auth token for t3code ACP execution.
	acpDir2, err := agents.AGYSlotACPDir(2)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(acpDir2, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(acpDir2, "antigravity-oauth-token"), []byte(`{"id_token_email":"slot2@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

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
		if err := verifyRequestHandshake(r, nodePub, "node-seq-1", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
		defer cancel()

		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		argsRaw, _ := json.Marshal(protocol.SessionStartArgs{
			SessionID:   "sess-seq-agy",
			Engine:      protocol.EngineAGY,
			Project:     "repo",
			AccountSlot: 2,
			StartSeq:    25,
			Prompt:      "turn with start_seq",
		})
		signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
			CommandID: "cmd-seq-1",
			NodeID:    "node-seq-1",
			SessionID: "sess-seq-agy",
			Action:    "session.start",
			Args:      argsRaw,
			Nonce:     "n-seq-1",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		})
		f, _ := protocol.NewFrame(protocol.FrameCommand, "f-seq-1", signed)
		b, _ := protocol.EncodeFrame(f)
		if err := conn.Write(ctx, websocket.MessageText, b); err != nil {
			wsDone <- err
			return
		}

		var sawEventAfter25, sawTurnAccountSlot2, gotRes bool
		for !sawEventAfter25 || !sawTurnAccountSlot2 || !gotRes {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			switch frame.Type {
			case protocol.FrameStreamEvent:
				ev, _ := protocol.DecodePayload[protocol.TranscriptEvent](frame)
				if ev.SessionID == "sess-seq-agy" {
					if ev.Seq <= 25 {
						t.Errorf("expected stream event seq > 25, got %d", ev.Seq)
					}
					sawEventAfter25 = true
				}
			case protocol.FrameTurnResult:
				turn, _ := protocol.DecodePayload[protocol.TurnDiffPayload](frame)
				if turn.SessionID == "sess-seq-agy" {
					if turn.AccountSlot != 2 {
						t.Errorf("expected FrameTurnResult AccountSlot=2, got %d", turn.AccountSlot)
					}
					sawTurnAccountSlot2 = true
				}
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "cmd-seq-1" && res.Status == "succeeded" {
					gotRes = true
				}
			}
		}
		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-seq-1",
		NodeName:       "seq-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.2.0-test")
	if err != nil {
		t.Fatal(err)
	}

	var exitCode atomic.Int32
	exitCode.Store(-1)
	d.SetSelfRestartHook(10*time.Millisecond, func(code int) {
		exitCode.Store(int32(code))
	})

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws seq/slot test failed: %v", err)
		}
	case <-time.After(8 * time.Second):
		t.Fatal("timed out waiting for seq/slot daemon test")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}
