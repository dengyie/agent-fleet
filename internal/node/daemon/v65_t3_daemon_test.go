package daemon_test

import (
	"context"
	"encoding/json"
	"errors"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func buildV65DaemonMockCLI(t *testing.T) string {
	t.Helper()
	srcDir := t.TempDir()
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte("module v65daemonmock\n\ngo 1.21\n"), 0o600); err != nil {
		t.Fatal(err)
	}
	src := `package main

import (
	"bufio"
	"encoding/json"
	"fmt"
	"os"
	"strings"
	"time"
)

func emit(v any) {
	b, _ := json.Marshal(v)
	_, _ = os.Stdout.Write(append(b, '\n'))
}

func main() {
	for _, a := range os.Args[1:] {
		if a == "--version" {
			fmt.Fprintln(os.Stdout, "claude 2.1.42 (Claude Code)")
			return
		}
	}

	if os.Getenv("V65_DAEMON_MODE") == "oneshot_slow" {
		emit(map[string]any{"type": "system", "subtype": "init", "session_id": "d-oneshot-1"})
		time.Sleep(1500 * time.Millisecond)
		emit(map[string]any{"type": "result", "session_id": "d-oneshot-1", "result": "oneshot finished"})
		return
	}

	emit(map[string]any{"type": "system", "subtype": "init", "session_id": "d-nat-1", "turn_id": "d-turn-1"})
	emit(map[string]any{
		"type":       "control_request",
		"request_id": "dq-1",
		"request": map[string]any{
			"subtype":     "request_user_dialog",
			"dialog_kind": "AskUserQuestionPermissionDialog",
			"payload": map[string]any{
				"questions": []map[string]any{{
					"header":   "Deploy check",
					"question": "Confirm target?",
					"options":  []map[string]any{{"id": "staging", "label": "Staging"}},
				}},
			},
		},
	})

	sc := bufio.NewScanner(os.Stdin)
	var got []string
	for sc.Scan() {
		line := sc.Text()
		got = append(got, line)
		if strings.Contains(line, "control_response") && strings.Contains(line, "dq-1") {
			break
		}
	}

	emit(map[string]any{"type": "status", "status": "running", "ready_for_steer": true})
	for sc.Scan() {
		line := sc.Text()
		got = append(got, line)
		// Claude bidirectional sessions use the vendor stream-json user
		// envelope for live steer. Keep accepting the legacy Fleet fixture
		// envelope so this mock remains useful for older adapters too.
		if strings.Contains(line, "user_steer") ||
			(strings.Contains(line, "\"type\":\"user\"") && strings.Contains(line, "Run go test next")) {
			break
		}
	}

	emit(map[string]any{
		"type": "plan_update",
		"items": []any{
			map[string]any{"id": "step-1", "label": "Apply patch", "status": "completed"},
		},
	})
	emit(map[string]any{
		"type":    "subagent_result",
		"id":      "sub-d1",
		"name":    "reviewer",
		"role":    "review",
		"status":  "completed",
		"summary": "LGTM",
	})
	emit(map[string]any{
		"type":      "tool_result",
		"command":   "go test ./...",
		"result":    "--- PASS: TestOne (0.01s)\n--- PASS: TestTwo (0.01s)\nPASS",
		"exit_code": 0,
	})
	emit(map[string]any{
		"type":       "result",
		"session_id": "d-nat-1",
		"turn_id":    "d-turn-1",
		"result":     "daemon bidirectional done: " + strings.Join(got, "|"),
	})
}
`
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	binName := "v65daemonmock"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(srcDir, binName)
	cmd := exec.Command("go", "build", "-o", binPath, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build v65 daemon mock cli: %v\n%s", err, string(out))
	}
	// Separate first-launch OS validation of a newly linked unsigned fixture
	// from the production two-second --version budget used by telemetry.
	warmCtx, warmCancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer warmCancel()
	if out, err := exec.CommandContext(warmCtx, binPath, "--version").Output(); err != nil || len(out) == 0 {
		t.Fatalf("warm daemon fixture: %v", err)
	}
	return binPath
}

func TestV65DaemonCapabilitiesQuestionSteerAndTurnTimelineWS(t *testing.T) {
	dir := t.TempDir()
	projDir := filepath.Join(dir, "repo")
	if err := os.MkdirAll(projDir, 0o755); err != nil {
		t.Fatal(err)
	}

	mockBin := buildV65DaemonMockCLI(t)
	missingPi := filepath.Join(dir, "missing-pi-bin")

	t.Setenv("AGF_CLAUDE_BIN", mockBin)
	t.Setenv("AGF_PI_BIN", missingPi)
	t.Setenv("AGF_CLAUDE_HOME", filepath.Join(dir, "claude-home"))
	t.Setenv("AGF_CODEX_HOME", filepath.Join(dir, "codex-home"))
	t.Setenv("AGF_HERMES_HOME", filepath.Join(dir, "hermes-home"))
	t.Setenv("AGF_ZCODE_HOME", filepath.Join(dir, "zcode-home"))
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(dir, "missing-bridge.json"))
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
		if err := verifyRequestHandshake(r, nodePub, "node-v65", nonces); err != nil {
			http.Error(w, err.Error(), http.StatusUnauthorized)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			wsDone <- err
			return
		}
		defer conn.CloseNow()

		ctx, cancel := context.WithTimeout(r.Context(), 15*time.Second)
		defer cancel()

		// 1. Verify FrameHello includes truthful EngineCapabilities.
		_, rawHello, err := conn.Read(ctx)
		if err != nil {
			wsDone <- err
			return
		}
		helloFrame, err := protocol.DecodeFrame(rawHello)
		if err != nil || helloFrame.Type != protocol.FrameHello {
			wsDone <- errors.New("expected FrameHello")
			return
		}
		hello, err := protocol.DecodePayload[protocol.HelloPayload](helloFrame)
		if err != nil {
			wsDone <- err
			return
		}
		claudeCap, ok := hello.Telemetry.EngineCapabilities[protocol.EngineClaudeCode]
		if !ok || !claudeCap.Installed || claudeCap.Version != "claude 2.1.42 (Claude Code)" || len(claudeCap.Capabilities) != 17 {
			wsDone <- errors.New("unexpected claude_code EngineCapabilities in hello")
			t.Errorf("claude_code caps = %+v", claudeCap)
			return
		}
		if claudeCap.Capabilities["file_broker"].Status != protocol.CapUnsupported ||
			claudeCap.Capabilities["active_steer"].Status != protocol.CapPartial {
			wsDone <- errors.New("untruthful capability ledger in hello")
			return
		}
		piCap, ok := hello.Telemetry.EngineCapabilities[protocol.EnginePi]
		if !ok || piCap.Installed || piCap.Capabilities["streaming_text"].Source != "binary_probe" {
			wsDone <- errors.New("unexpected missing pi EngineCapabilities in hello")
			t.Errorf("pi caps = %+v", piCap)
			return
		}

		sendCmd := func(id, sessionID, action string, args any, nonce string) {
			rawArgs, _ := json.Marshal(args)
			signed, _ := protocol.SignCommand(hubPriv, protocol.CommandPayload{
				CommandID: id,
				NodeID:    "node-v65",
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

		// 2. Bidirectional session.start -> FrameQuestionRequest -> session.answer -> session.steer (live_stdin) -> FrameTurnResult.
		sendCmd("cmd-bidir", "sess-v65-1", "session.start", map[string]any{
			"session_id":                   "sess-v65-1",
			"engine":                       protocol.EngineClaudeCode,
			"project":                      "repo",
			"prompt":                       "deploy with checks",
			"enable_bidirectional_control": true,
		}, "n-1")

		var gotQuestion, gotAnswerRes, gotSteerRes, gotTurnResult, gotStartRes bool
		for !(gotQuestion && gotAnswerRes && gotSteerRes && gotTurnResult && gotStartRes) {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			switch frame.Type {
			case protocol.FrameQuestionRequest:
				qreq, _ := protocol.DecodePayload[protocol.QuestionRequestPayload](frame)
				if qreq.SessionID == "sess-v65-1" && qreq.RequestID == "dq-1" {
					gotQuestion = true
					sendCmd("cmd-ans-1", "sess-v65-1", "session.answer", protocol.QuestionAnswerArgs{
						SessionID:         qreq.SessionID,
						RequestID:         qreq.RequestID,
						Answer:            "Staging",
						SelectedOptionIDs: []string{"staging"},
					}, "n-2")
				}
			case protocol.FrameStreamEvent:
				ev, _ := protocol.DecodePayload[protocol.TranscriptEvent](frame)
				if ev.SessionID == "sess-v65-1" && ev.Kind == "status" && strings.Contains(string(ev.Payload), "ready_for_steer") {
					sendCmd("cmd-steer-1", "sess-v65-1", "session.steer", protocol.SessionSteerArgs{
						SessionID: "sess-v65-1",
						CommandID: "cmd-steer-1",
						Text:      "Run go test next",
					}, "n-3")
				}
			case protocol.FrameTurnResult:
				turn, _ := protocol.DecodePayload[protocol.TurnDiffPayload](frame)
				if turn.SessionID == "sess-v65-1" {
					gotTurnResult = true
					if turn.NativeTurnID != "d-turn-1" ||
						turn.CaptureState != "no_git_repo" ||
						len(turn.Plan) != 1 ||
						len(turn.Subagents) != 1 ||
						turn.TestSummary == nil ||
						turn.TestSummary.Passed != 2 ||
						turn.TestSummary.Status != "passed" {
						t.Errorf("unexpected FrameTurnResult v6.5 fields: %+v", turn)
					}
				}
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				switch res.CommandID {
				case "cmd-ans-1":
					if res.Status != "succeeded" {
						t.Errorf("session.answer failed: %+v", res)
					}
					gotAnswerRes = true
				case "cmd-steer-1":
					if res.Status != "succeeded" {
						t.Errorf("session.steer failed: %+v", res)
					}
					var sr agents.SteerResult
					if uerr := json.Unmarshal(res.Output, &sr); uerr != nil || !sr.Delivered || sr.Mode != "live_stdin" {
						t.Errorf("expected live_stdin SteerResult, got %s (err=%v)", string(res.Output), uerr)
					}
					gotSteerRes = true
				case "cmd-bidir":
					if res.Status != "succeeded" {
						t.Errorf("bidirectional session.start failed: %+v", res)
					}
					gotStartRes = true
				}
			}
		}

		// 3. One-shot session.start -> session.steer must honestly report queue_fallback.
		t.Setenv("V65_DAEMON_MODE", "oneshot_slow")
		sendCmd("cmd-oneshot", "sess-v65-oneshot", "session.start", protocol.SessionStartArgs{
			SessionID: "sess-v65-oneshot",
			Engine:    protocol.EngineClaudeCode,
			Project:   "repo",
			Prompt:    "slow oneshot",
		}, "n-4")

		var sentOneshotSteer, gotOneshotSteerRes, gotOneshotRes bool
		for !(gotOneshotSteerRes && gotOneshotRes) {
			_, msg, rerr := conn.Read(ctx)
			if rerr != nil {
				wsDone <- rerr
				return
			}
			frame, _ := protocol.DecodeFrame(msg)
			switch frame.Type {
			case protocol.FrameStreamEvent:
				ev, _ := protocol.DecodePayload[protocol.TranscriptEvent](frame)
				if ev.SessionID == "sess-v65-oneshot" && !sentOneshotSteer {
					sentOneshotSteer = true
					sendCmd("cmd-steer-fb", "sess-v65-oneshot", "session.steer", protocol.SessionSteerArgs{
						SessionID: "sess-v65-oneshot",
						Text:      "steer oneshot",
					}, "n-5")
				}
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				switch res.CommandID {
				case "cmd-steer-fb":
					var sr agents.SteerResult
					if uerr := json.Unmarshal(res.Output, &sr); uerr != nil || sr.Delivered || sr.Mode != "queue_fallback" {
						t.Errorf("expected honest queue_fallback SteerResult, got %s (err=%v)", string(res.Output), uerr)
					}
					gotOneshotSteerRes = true
				case "cmd-oneshot":
					if res.Status != "succeeded" {
						t.Errorf("oneshot session.start failed: %+v", res)
					}
					gotOneshotRes = true
				}
			}
		}

		wsDone <- nil
	})

	srv := httptest.NewServer(mux)
	defer srv.Close()

	cfg := &nodecfg.NodeConfig{
		HubURL:         srv.URL,
		NodeID:         "node-v65",
		NodeName:       "v65-box",
		PrivateKeyPath: keyPath,
		HubPublicKey:   protocol.EncodePublicKey(hubPub),
		Projects:       []nodecfg.ProjectConfig{{Name: "repo", Path: projDir}},
		ProxyMode:      nodecfg.ProxyModeDirect,
	}
	d, err := daemon.New(cfg, "0.5.0-test")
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
			t.Fatalf("v65 daemon ws test failed: %v", err)
		}
	case <-time.After(15 * time.Second):
		t.Fatal("timed out waiting for v65 daemon ws test")
	}

	cancelRun()
	if err := <-runErrCh; err != nil {
		t.Fatalf("daemon.Run error: %v", err)
	}
}
