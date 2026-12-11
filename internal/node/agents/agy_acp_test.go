package agents

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

// Uses ordinary maps and literal protocol names, not the implementation structs.
func acpFixturePeer(in io.Reader, out io.Writer, scenario string) error {
	dec := json.NewDecoder(in)
	send := func(s string) error { _, err := io.WriteString(out, s+"\n"); return err }
	for {
		var req map[string]any
		if err := dec.Decode(&req); err != nil {
			return err
		}
		method, _ := req["method"].(string)
		p, _ := req["params"].(map[string]any)
		result := `{}`
		switch method {
		case "initialize":
			if p["protocolVersion"] != float64(1) {
				return fmt.Errorf("wrong version")
			}
			result = `{"protocolVersion":1,"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			if scenario == "no_resume" {
				result = `{"protocolVersion":1}`
			}
		case "authenticate":
			return fmt.Errorf("unsolicited OAuth authentication")
		case "session/resume":
			if p["sessionId"] != "native-1" {
				return fmt.Errorf("wrong resume identity")
			}
			if scenario == "resume_fail" {
				send(fmt.Sprintf(`{"jsonrpc":"2.0","id":%v,"error":{"code":-32000,"message":"secret"}}`, req["id"]))
				continue
			}
			fallthrough
		case "session/new":
			if scenario == "resume_fail" || scenario == "no_resume" {
				return fmt.Errorf("unexpected sibling")
			}
			result = `{"sessionId":"native-1","models":{"currentModelId":"m1","availableModels":[{"modelId":"m1"}]},"modes":{"availableModes":[{"id":"plan"}]}}`
		case "session/set_model":
			if p["modelId"] != "m1" {
				return fmt.Errorf("unadvertised model")
			}
		case "session/set_mode":
			if p["modeId"] != "plan" {
				return fmt.Errorf("unadvertised mode")
			}
		case "session/prompt":
			if p["sessionId"] != "native-1" {
				return fmt.Errorf("wrong prompt session")
			}
			if scenario == "cancel" {
				continue
			}
			if scenario == "stderr" {
				_, _ = os.Stderr.WriteString(strings.Repeat("stderr-secret", 100000))
			}
			session := "native-1"
			if scenario == "cross_session" {
				session = "another"
			}
			send(fmt.Sprintf(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":%q,"update":{"sessionUpdate":"agent_message_chunk","content":{"type":"text","text":"你好世界"}}}}`, session))
			send(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"native-1","update":{"sessionUpdate":"agent_thought_chunk","content":{"type":"text","text":"observed thought"}}}}`)
			send(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"native-1","update":{"sessionUpdate":"tool_call","toolCallId":"t1","title":"read","status":"in_progress","rawInput":{"file":"README.md"}}}}`)
			if scenario != "unfinished" {
				send(`{"jsonrpc":"2.0","method":"session/update","params":{"sessionId":"native-1","update":{"sessionUpdate":"tool_call_update","toolCallId":"t1","status":"completed","rawOutput":{"ok":true}}}}`)
			}
			if strings.HasPrefix(scenario, "permission") {
				send(`{"jsonrpc":"2.0","id":"permission-1","method":"session/request_permission","params":{"sessionId":"native-1","toolCall":{"title":"Read file"},"options":[{"optionId":"allow_once","name":"Allow once"},{"optionId":"reject_once","name":"Reject"}]}}`)
				var answer map[string]any
				if err := dec.Decode(&answer); err != nil {
					return err
				}
				raw, _ := json.Marshal(answer)
				if answer["id"] != "permission-1" || (scenario == "permission" && !strings.Contains(string(raw), `"optionId":"allow_once"`)) || (scenario == "permission_cancel" && !strings.Contains(string(raw), `"outcome":"cancelled"`)) {
					return fmt.Errorf("invalid native choice")
				}
			}
			result = `{"stopReason":"end_turn"}`
		case "session/cancel":
			if p["sessionId"] != "native-1" {
				return fmt.Errorf("wrong cancel identity")
			}
			return nil
		default:
			return fmt.Errorf("unexpected method %q", method)
		}
		if err := send(fmt.Sprintf(`{"jsonrpc":"2.0","id":%v,"result":%s}`, req["id"], result)); err != nil {
			return err
		}
	}
}

func fixtureACP(t *testing.T, scenario string) *acpTransport {
	t.Helper()
	input, out := io.Pipe()
	in, output := io.Pipe()
	tr := newACPTransport(input, output)
	go func() { defer out.Close(); defer in.Close(); _ = acpFixturePeer(in, out, scenario) }()
	t.Cleanup(tr.Close)
	return tr
}
func TestAGYACPLifecycleAndNoFallback(t *testing.T) {
	for _, scenario := range []string{"new", "resume", "resume_fail", "no_resume", "cross_session", "unfinished"} {
		t.Run(scenario, func(t *testing.T) {
			opts := RunOptions{SessionID: "public", AccountSlot: 2, WorkDir: t.TempDir(), Prompt: "hello", Model: "m1", Mode: "plan"}
			if scenario == "resume" || scenario == "resume_fail" || scenario == "no_resume" {
				opts.NativeID = "native-1"
			}
			var events []protocol.TranscriptEvent
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			res, err := runAGYACPTurn(ctx, fixtureACP(t, scenario), opts, func(e protocol.TranscriptEvent) { events = append(events, e) })
			if scenario == "new" || scenario == "resume" {
				if err != nil || res.NativeID != "native-1" || res.AccountSlot != 2 || res.Summary != "你好世界" {
					t.Fatalf("result=%+v err=%v", res, err)
				}
				var kinds []string
				for _, e := range events {
					kinds = append(kinds, e.Kind)
				}
				if strings.Join(kinds, ",") != "status,assistant_delta,thinking,tool_call,tool_result,status" {
					t.Fatalf("event order: %v", kinds)
				}
			} else if err == nil {
				t.Fatalf("unsafe success: %+v", res)
			}
		})
	}
}
func TestAGYACPPermissionBinding(t *testing.T) {
	for _, bad := range []string{"", "session", "request", "command", "option", "expired", "freeform", "label"} {
		t.Run(bad, func(t *testing.T) {
			opts := RunOptions{SessionID: "public", CommandID: "command-1"}
			opts.RequestQuestion = func(ctx context.Context, r protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
				if r.CommandID != "command-1" || r.Delivery != "native_permission" || r.AllowFreeform || len(r.Options) != 2 {
					t.Fatalf("invalid binding: %+v", r)
				}
				a := protocol.QuestionAnswerArgs{SessionID: r.SessionID, RequestID: r.RequestID, CommandID: r.CommandID, SelectedOptionIDs: []string{r.Options[0].ID}}
				switch bad {
				case "session":
					a.SessionID = "other"
				case "request":
					a.RequestID = "stale"
				case "command":
					a.CommandID = "other-command"
				case "option":
					a.SelectedOptionIDs = []string{"unknown"}
				case "expired":
					return a, context.DeadlineExceeded
				case "freeform":
					a.Answer = "yes"
				case "label":
					a.Answer = r.Options[0].Label
				}
				return a, nil
			}
			ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
			defer cancel()
			scenario := "permission"
			if bad != "" && bad != "label" {
				scenario = "permission_cancel"
			}
			_, err := runAGYACPTurn(ctx, fixtureACP(t, scenario), opts, nil)
			if err != nil {
				t.Fatal(err)
			}
		})
	}
}
func TestAGYACPCancellation(t *testing.T) {
	ctx, cancel := context.WithCancel(context.Background())
	defer cancel()
	go func() { time.Sleep(50 * time.Millisecond); cancel() }()
	start := time.Now()
	_, err := runAGYACPTurn(ctx, fixtureACP(t, "cancel"), RunOptions{SessionID: "s", NativeID: "native-1"}, nil)
	if err == nil || time.Since(start) > time.Second {
		t.Fatalf("unbounded cancellation: %v", err)
	}
}
func TestAGYACPRejectsRotationAndUnadvertisedModel(t *testing.T) {
	for _, opts := range []RunOptions{{RotationGroup: "default"}, {Model: "unavailable"}, {AccountSlot: 11}} {
		ctx, cancel := context.WithTimeout(context.Background(), time.Second)
		_, err := runAGYACPTurn(ctx, fixtureACP(t, "new"), opts, nil)
		cancel()
		if err == nil {
			t.Fatal("unadvertised choice accepted")
		}
	}
}
func TestAGYACPRequiresNativeAuthenticationBeforeSpawn(t *testing.T) {
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "must-not-run"))
	_, err := runAGYACP(context.Background(), RunOptions{AccountSlot: 2}, nil)
	if err == nil || err.Error() != "agy_acp_native_auth_required" {
		t.Fatalf("unexpected auth result %v", err)
	}
}
func TestAGYACPOwnedProcessAndStderrDrain(t *testing.T) {
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_TEST_MODE", "acp_peer")
	t.Setenv("AGF_ACP_SCENARIO", "stderr")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	home, err := agySlotHomeDir(2)
	if err != nil {
		t.Fatal(err)
	}
	path := filepath.Join(home, ".gemini", "oauth_creds.json")
	if err = os.MkdirAll(filepath.Dir(path), 0700); err != nil {
		t.Fatal(err)
	}
	if err = os.WriteFile(path, []byte(`{"fixture":true}`), 0600); err != nil {
		t.Fatal(err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	res, err := runAGYACP(ctx, RunOptions{SessionID: "s", AccountSlot: 2, WorkDir: t.TempDir(), Prompt: "hello"}, nil)
	if err != nil || res.Summary != "你好世界" {
		t.Fatalf("owned process: %+v %v", res, err)
	}
}

func TestAGYACPPermissionCannotReplayOrCrossIncarnation(t *testing.T) {
	var prior protocol.QuestionAnswerArgs
	makeTurn := func() *agyACPTurn {
		return &agyACPTurn{sessionID: "n", nativeRequests: make(map[string]bool), opts: RunOptions{SessionID: "s", CommandID: "c", RequestQuestion: func(ctx context.Context, r protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
			if prior.RequestID != "" {
				return prior, nil
			}
			prior = protocol.QuestionAnswerArgs{SessionID: r.SessionID, RequestID: r.RequestID, CommandID: r.CommandID, SelectedOptionIDs: []string{r.Options[0].ID}}
			return prior, nil
		}}}
	}
	frame := acpFrame{Method: "session/request_permission", ID: json.RawMessage(`"native-rpc"`), Params: json.RawMessage(`{"sessionId":"n","options":[{"optionId":"yes","name":"Yes"}]}`)}
	first := makeTurn()
	result, err := first.handle(context.Background(), frame)
	raw, _ := json.Marshal(result)
	if err != nil || !strings.Contains(string(raw), `"selected"`) {
		t.Fatalf("first answer %s %v", raw, err)
	}
	if _, err := first.handle(context.Background(), frame); err == nil {
		t.Fatal("native request reused")
	}
	next := makeTurn()
	result, err = next.handle(context.Background(), frame)
	raw, _ = json.Marshal(result)
	if err != nil || !strings.Contains(string(raw), `"cancelled"`) {
		t.Fatalf("stale incarnation answer reached peer: %s %v", raw, err)
	}
}
func TestAGYACPPreviewHasTruthfulCapabilitiesAndNoPrintFallback(t *testing.T) {
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_BIN", filepath.Join(t.TempDir(), "must-not-run"))
	entry := BuildEngineCapabilityEntry(protocol.EngineAGY, true, "1.5.27")
	if entry.Protocol != "acp" ||
		entry.Capabilities["generic_question"].Status != protocol.CapUnsupported ||
		entry.Capabilities["active_steer"].Status != protocol.CapSupported ||
		entry.Capabilities["exact_resume"].Status != protocol.CapSupported ||
		entry.Capabilities["plan_checkpoint"].Status != protocol.CapSupported ||
		entry.Capabilities["file_broker"].Status != protocol.CapPartial ||
		entry.Capabilities["terminal_broker"].Status != protocol.CapUnsupported {
		t.Fatalf("untruthful ACP ledger: %+v", entry)
	}
	_, err := NewAGYAdapter().StartOrSend(context.Background(), RunOptions{AccountSlot: 2}, nil)
	if err == nil || err.Error() != "agy_acp_native_auth_required" {
		t.Fatalf("print fallback or implicit login: %v", err)
	}
	if !agyACPAccountLeases[2].TryLock() {
		t.Fatal("failed startup leaked lease")
	}
	agyACPAccountLeases[2].Unlock()
}
func TestAGYACPAccountLeaseRejectsConcurrentTurn(t *testing.T) {
	agyACPAccountLeases[2].Lock()
	defer agyACPAccountLeases[2].Unlock()
	_, err := runAGYACP(context.Background(), RunOptions{AccountSlot: 2}, nil)
	if err == nil || err.Error() != "agy_acp_account_busy" {
		t.Fatalf("second turn accepted: %v", err)
	}
}
func TestACPTransportStalledWriterCancellation(t *testing.T) {
	input, peerOut := io.Pipe()
	defer peerOut.Close()
	peerIn, output := io.Pipe()
	defer peerIn.Close()
	tr := newACPTransport(input, output)
	defer tr.Close()
	ctx, cancel := context.WithTimeout(context.Background(), 20*time.Millisecond)
	defer cancel()
	start := time.Now()
	_, err := tr.Request(ctx, "initialize", nil, nil)
	if err == nil || time.Since(start) > time.Second {
		t.Fatalf("writer stalled: %v", err)
	}
}
