package daemon_test

import (
	"context"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/node/agents"
	nodecfg "github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/daemon"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func runDaemonACPFixture() {
	if !strings.Contains(strings.Join(os.Args, " "), " acp") {
		return
	}
	dec := json.NewDecoder(os.Stdin)
	for {
		var req map[string]any
		if dec.Decode(&req) != nil {
			return
		}
		result := `{}`
		switch req["method"] {
		case "initialize":
			result = `{"protocolVersion":1,"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
		case "session/resume":
			p, _ := req["params"].(map[string]any)
			if p["sessionId"] != "native-exact" {
				return
			}
			result = `{"sessionId":"native-exact"}`
		case "session/prompt":
			fmt.Fprintln(os.Stdout, `{"jsonrpc":"2.0","id":"native-permission","method":"session/request_permission","params":{"sessionId":"native-exact","toolCall":{"title":"Read file"},"options":[{"optionId":"allow_once","name":"Allow once"}]}}`)
			var answer map[string]any
			if dec.Decode(&answer) != nil {
				return
			}
			raw, _ := json.Marshal(answer)
			if answer["id"] != "native-permission" || !strings.Contains(string(raw), `"optionId":"allow_once"`) {
				return
			}
			fmt.Fprintln(os.Stdout, `{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"native-exact","update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"permission reached exact native session"}}}}`)
			result = `{"stopReason":"end_turn"}`
		default:
			return // login, print and sibling session creation are never allowed.
		}
		fmt.Fprintf(os.Stdout, "{\"jsonrpc\":\"2.0\",\"id\":%v,\"result\":%s}\n", req["id"], result)
	}
}

func TestDaemonAGYACPExactResumePermissionAndSignedAnswer(t *testing.T) {
	dir := t.TempDir()
	repo := filepath.Join(dir, "repo")
	if err := os.MkdirAll(repo, 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_DAEMON_ACP_HELPER", "1")
	t.Setenv("AGF_AGY_ACP_PREVIEW", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_AGY_SLOTS_DIR", filepath.Join(dir, "slots"))
	t.Setenv("AGF_AGY_DEFAULT_HOME", filepath.Join(dir, "default"))
	t.Setenv("AGF_AGY_NATIVE_HOME", filepath.Join(dir, "native"))
	for _, key := range []string{"AGF_CLAUDE_HOME", "AGF_CODEX_HOME", "AGF_HERMES_HOME", "AGF_ZCODE_HOME"} {
		t.Setenv(key, filepath.Join(dir, key))
	}
	cliDir, err := agents.AGYSlotCLIDir(2)
	if err != nil {
		t.Fatal(err)
	}
	if err = os.MkdirAll(cliDir, 0700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(filepath.Join(cliDir, "antigravity-oauth-token"), []byte(`{"fixture":true}`), 0600); err != nil {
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
	if err = protocol.SavePrivateKey(keyPath, nodePriv); err != nil {
		t.Fatal(err)
	}
	nonces := protocol.NewNonceCache(protocol.DefaultNonceTTL, protocol.DefaultMaxNonces)
	done := make(chan error, 1)
	mux := http.NewServeMux()
	mux.HandleFunc("/api/v1/node/ws", func(w http.ResponseWriter, r *http.Request) {
		if err := verifyRequestHandshake(r, nodePub, "acp-node", nonces); err != nil {
			http.Error(w, "unauthorized", 401)
			return
		}
		conn, err := websocket.Accept(w, r, nil)
		if err != nil {
			done <- err
			return
		}
		defer conn.CloseNow()
		ctx, cancel := context.WithTimeout(r.Context(), 8*time.Second)
		defer cancel()
		if _, _, err = conn.Read(ctx); err != nil {
			done <- err
			return
		}
		send := func(id, action string, args any) error {
			raw, _ := json.Marshal(args)
			signed, err := protocol.SignCommand(hubPriv, protocol.CommandPayload{CommandID: id, NodeID: "acp-node", SessionID: "session-1", Action: action, Args: raw, Nonce: id, IssuedAt: time.Now().UTC(), ExpiresAt: time.Now().Add(time.Minute)})
			if err != nil {
				return err
			}
			frame, _ := protocol.NewFrame(protocol.FrameCommand, id, signed)
			data, _ := protocol.EncodeFrame(frame)
			return conn.Write(ctx, websocket.MessageText, data)
		}
		if err = send("turn-1", "session.send", protocol.SessionSendArgs{SessionID: "session-1", NativeID: "native-exact", Engine: protocol.EngineAGY, Project: "repo", AccountSlot: 2, Mode: "approval-required", Text: "hello", EnableBidirectionalControl: true}); err != nil {
			done <- err
			return
		}
		sawQuestion := false
		sawText := false
		for {
			_, data, err := conn.Read(ctx)
			if err != nil {
				done <- err
				return
			}
			frame, err := protocol.DecodeFrame(data)
			if err != nil {
				done <- err
				return
			}
			switch frame.Type {
			case protocol.FrameQuestionRequest:
				q, err := protocol.DecodePayload[protocol.QuestionRequestPayload](frame)
				if err != nil || q.CommandID != "turn-1" || q.SessionID != "session-1" || q.Delivery != "native_permission" || len(q.Options) != 1 {
					done <- fmt.Errorf("invalid permission binding: %+v %v", q, err)
					return
				}
				sawQuestion = true
				if err = send("answer-1", "session.answer", protocol.QuestionAnswerArgs{SessionID: q.SessionID, CommandID: q.CommandID, RequestID: q.RequestID, SelectedOptionIDs: []string{q.Options[0].ID}, Answer: q.Options[0].Label}); err != nil {
					done <- err
					return
				}
			case protocol.FrameStreamEvent:
				ev, _ := protocol.DecodePayload[protocol.TranscriptEvent](frame)
				if ev.Kind == "assistant_delta" && strings.Contains(string(ev.Payload), "permission reached") {
					sawText = true
				}
			case protocol.FrameCommandResult:
				res, _ := protocol.DecodePayload[protocol.CommandResult](frame)
				if res.CommandID == "turn-1" {
					if res.Status != "succeeded" || !sawQuestion || !sawText {
						done <- fmt.Errorf("turn failed: %+v question=%v text=%v", res, sawQuestion, sawText)
						return
					}
					done <- nil
					return
				}
			}
		}
	})
	srv := httptest.NewServer(mux)
	defer srv.Close()
	d, err := daemon.New(&nodecfg.NodeConfig{HubURL: srv.URL, NodeID: "acp-node", NodeName: "fixture", PrivateKeyPath: keyPath, HubPublicKey: protocol.EncodePublicKey(hubPub), Projects: []nodecfg.ProjectConfig{{Name: "repo", Path: repo}}, ProxyMode: nodecfg.ProxyModeDirect}, "fixture")
	if err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	stopped := make(chan error, 1)
	go func() { stopped <- d.Run(ctx) }()
	select {
	case err := <-done:
		cancel()
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(10 * time.Second):
		cancel()
		t.Fatal("ACP daemon timeout")
	}
	select {
	case err := <-stopped:
		if err != nil {
			t.Fatal(err)
		}
	case <-time.After(3 * time.Second):
		t.Fatal("daemon did not stop")
	}
}
