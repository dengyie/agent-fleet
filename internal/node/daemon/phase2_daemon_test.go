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

func TestDaemonWorkflowRunStepAgentAndSandbox(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatalf("mkdir projDir: %v", err)
	}

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "agy-slots"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "agy-native"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))

	nodePub, nodePriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair node: %v", err)
	}
	hubPub, hubPriv, err := protocol.GenerateKeyPair()
	if err != nil {
		t.Fatalf("GenerateKeyPair hub: %v", err)
	}
	keyPath := filepath.Join(dir, "node.key")
	if err := protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatalf("SavePrivateKey: %v", err)
	}

	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	wsDone := make(chan error, 1)

	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "node-wf-test", nonces); err != nil {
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

		// Read FrameHello.
		if _, _, err := conn.Read(ctx); err != nil {
			wsDone <- err
			return
		}

		// 1. Send workflow.run_step (agent turn with session_id -> expects FrameStreamEvent + CommandResult).
		agentArgs, _ := json.Marshal(map[string]any{
			"job_id":     "job-1",
			"step_id":    "step-1",
			"step_key":   "dev",
			"session_id": "wf-sess-1",
			"engine":     "claude_code",
			"project":    "repo",
			"prompt":     "implement step",
		})
		signedAgent, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
			CommandID: "cmd-wf-agent",
			NodeID:    "node-wf-test",
			SessionID: "wf-sess-1",
			Action:    "workflow.run_step",
			Args:      agentArgs,
			Nonce:     "nonce-wf-1",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		})
		f1, _ := protocol.NewFrame(protocol.FrameCommand, "f-wf-1", signedAgent)
		b1, _ := protocol.EncodeFrame(f1)
		if err := conn.Write(ctx, websocket.MessageText, b1); err != nil {
			wsDone <- err
			return
		}

		var sawStream, gotAgentRes bool
		for !sawStream || !gotAgentRes {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, err := protocol.DecodeFrame(msg)
			if err != nil {
				wsDone <- err
				return
			}
			switch f.Type {
			case protocol.FrameStreamEvent:
				ev, err := protocol.DecodePayload[protocol.TranscriptEvent](f)
				if err == nil && ev.SessionID == "wf-sess-1" {
					sawStream = true
				}
			case protocol.FrameCommandResult:
				res, err := protocol.DecodePayload[protocol.CommandResult](f)
				if err == nil && res.CommandID == "cmd-wf-agent" {
					if res.Status != "succeeded" {
						t.Errorf("agent workflow.run_step failed: %+v", res)
					}
					if strings.Contains(string(res.Output), "sk-1234567890") {
						t.Errorf("agent workflow output was not redacted: %s", string(res.Output))
					}
					var out struct {
						Summary  string `json:"summary"`
						ExitCode int    `json:"exit_code"`
					}
					if err := json.Unmarshal(res.Output, &out); err != nil || out.ExitCode != 0 || out.Summary == "" {
						t.Errorf("unexpected agent workflow output: %s (%v)", string(res.Output), err)
					}
					gotAgentRes = true
				}
			}
		}

		// 2. Send workflow.run_step (sandbox command step).
		sbArgs, _ := json.Marshal(map[string]any{
			"job_id":   "job-1",
			"step_id":  "step-2",
			"step_key": "test",
			"project":  "repo",
			"command":  os.Args[0],
		})
		signedSB, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
			CommandID: "cmd-wf-sb",
			NodeID:    "node-wf-test",
			Action:    "workflow.run_step",
			Args:      sbArgs,
			Nonce:     "nonce-wf-2",
			IssuedAt:  time.Now().UTC(),
			ExpiresAt: time.Now().UTC().Add(time.Minute),
		})
		f2, _ := protocol.NewFrame(protocol.FrameCommand, "f-wf-2", signedSB)
		b2, _ := protocol.EncodeFrame(f2)
		if err := conn.Write(ctx, websocket.MessageText, b2); err != nil {
			wsDone <- err
			return
		}

		for {
			_, msg, err := conn.Read(ctx)
			if err != nil {
				wsDone <- err
				return
			}
			f, err := protocol.DecodeFrame(msg)
			if err != nil {
				wsDone <- err
				return
			}
			if f.Type != protocol.FrameCommandResult {
				continue
			}
			res, err := protocol.DecodePayload[protocol.CommandResult](f)
			if err != nil || res.CommandID != "cmd-wf-sb" {
				continue
			}
			if res.Status != "succeeded" {
				t.Errorf("sandbox workflow.run_step failed: %+v", res)
			}
			if strings.Contains(string(res.Output), "sk-1234567890") {
				t.Errorf("sandbox workflow output was not redacted: %s", string(res.Output))
			}
			var out struct {
				Summary  string                    `json:"summary"`
				ExitCode int                       `json:"exit_code"`
				DiffStat []protocol.DiffFileStat   `json:"diff_stat"`
			}
			if err := json.Unmarshal(res.Output, &out); err != nil || out.ExitCode != 0 || out.Summary == "" {
				t.Errorf("unexpected sandbox workflow output: %s (%v)", string(res.Output), err)
			}
			break
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-wf-test",
		NodeName:       "wf-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}

	d, err := daemon.New(cfg, "0.2.0-test")
	if err != nil {
		t.Fatalf("daemon.New: %v", err)
	}

	runCtx, cancelRun := context.WithCancel(context.Background())
	runErrCh := make(chan error, 1)
	go func() {
		runErrCh <- d.Run(runCtx)
	}()

	select {
	case err := <-wsDone:
		if err != nil {
			t.Fatalf("ws workflow test failed: %v", err)
		}
	case <-time.After(8 * time.Second):
		t.Fatalf("timed out waiting for workflow.run_step daemon tests")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}
