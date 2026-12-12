package agents

import (
	"bufio"
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	_ "modernc.org/sqlite"
)

func runAGYT3CodeHelper(mode string, args []string) bool {
	switch mode {
	case "t3_persistent_pid":
		dec := json.NewDecoder(os.Stdin)
		sid := "t3-persist-1"
		pidStr := strconv.Itoa(os.Getpid())
		turnNum := 0
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return true
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":2,"agentInfo":{"name":"antigravity-acp","version":"agy_acp_server_1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}},"auth":{"logout":{}}},"authMethods":[{"id":"oauth-personal","name":"Log in with Google"}]}`
			case "authenticate":
				p, _ := req["params"].(map[string]any)
				if p["methodId"] != "oauth-personal" {
					fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "error": map[string]any{"code": -32602, "message": "wrong auth method"}})
					continue
				}
				if os.Getenv("AGF_T3_FAIL_AUTH") == "1" {
					fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "error": map[string]any{"code": -32000, "message": "sign in required"}})
					continue
				}
				if os.Getenv("AGF_T3_FAIL_AUTH") == "nobrowser" {
					fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "error": map[string]any{"code": -32603, "message": "No browser is available here"}})
					continue
				}
			case "logout":
				result = `{}`
			case "session/new", "session/resume":
				if p, ok := req["params"].(map[string]any); ok {
					if s, ok := p["sessionId"].(string); ok && s != "" {
						sid = s
					}
				}
				result = fmt.Sprintf(`{"sessionId":%q,"models":{"currentModelId":"gemini-3.8-flash","availableModels":[{"modelId":"gemini-3.8-flash"}]},"modes":{"currentModeId":"default","availableModes":[{"id":"default"},{"id":"auto"},{"id":"plan"}]}}`, sid)
			case "session/prompt":
				turnNum++
				txt := fmt.Sprintf("pid=%s turn=%d", pidStr, turnNum)
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0",
					"method":  "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": txt},
						},
					},
				})
				result = `{"stopReason":"end_turn"}`
			}
			if req["id"] != nil {
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
			}
		}

	case "t3_midturn_steer":
		dec := json.NewDecoder(os.Stdin)
		sid := "t3-steer-1"
		var firstPromptID any
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return true
			}
			method, _ := req["method"].(string)
			switch method {
			case "initialize":
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"protocolVersion":2,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`)})
			case "session/new":
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"sessionId":"t3-steer-1"}`)})
			case "session/prompt":
				if firstPromptID == nil {
					firstPromptID = req["id"]
					fmtJSONLine(map[string]any{
						"jsonrpc": "2.0",
						"method":  "session/update",
						"params": map[string]any{
							"sessionId": sid,
							"update": map[string]any{
								"sessionUpdate": "agent_message_chunk",
								"content":       map[string]any{"type": "text", "text": "working..."},
							},
						},
					})
					// Hold first prompt open until concurrent steer prompt arrives!
					continue
				}
				// Concurrent steer arrived! Extract steer text, acknowledge both steer and original turn.
				steerText := ""
				if p, ok := req["params"].(map[string]any); ok {
					if blocks, ok := p["prompt"].([]any); ok && len(blocks) > 0 {
						if b0, ok := blocks[0].(map[string]any); ok {
							steerText, _ = b0["text"].(string)
						}
					}
				}
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0",
					"method":  "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": " steered:" + steerText},
						},
					},
				})
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"stopReason":"end_turn"}`)})
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": firstPromptID, "result": json.RawMessage(`{"stopReason":"end_turn"}`)})
				firstPromptID = nil
			}
		}

	case "t3_protocol_rich":
		dec := json.NewDecoder(os.Stdin)
		sid := "t3-rich-1"
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return true
			}
			method, _ := req["method"].(string)
			switch method {
			case "initialize":
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"protocolVersion":2,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`)})
			case "session/new":
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"sessionId":"t3-rich-1","modes":{"currentModeId":"default","availableModes":[{"id":"default"},{"id":"auto"},{"id":"plan"}]}}`)})
			case "session/set_mode":
				p, _ := req["params"].(map[string]any)
				if p["modeId"] == "yolo" || p["modeId"] == "auto_edit" {
					fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "error": map[string]any{"code": -32602, "message": "unsupported mode"}})
					continue
				}
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{}`)})
			case "session/prompt":
				// 1. Send Run update_steps -> should become plan_update!
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "method": "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "tool_call",
							"toolCallId":    "steps-1",
							"title":         "Run update_steps",
							"status":        "completed",
							"rawInput": map[string]any{
								"steps": []any{
									map[string]any{"title": "Read config", "status": "done"},
									map[string]any{"title": "Patch code", "status": "in_progress"},
								},
							},
						},
					},
				})
				// 2. Send execute tool with status=completed but exitCode=2 -> should become failed!
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "method": "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "tool_call",
							"toolCallId":    "cmd-1",
							"kind":          "execute",
							"title":         "Run go test",
							"status":        "completed",
							"rawInput":      map[string]any{"CommandLine": "go test ./..."},
							"rawOutput":     map[string]any{"combinedOutput": "FAIL", "exitCode": 2},
						},
					},
				})
				// 3. Request workspace file read via fs/read_text_file + client_view_file repair.
				targetFile := os.Getenv("AGF_T3_READ_FILE")
				if targetFile != "" {
					fmtJSONLine(map[string]any{
						"jsonrpc": "2.0", "id": "fs-1", "method": "fs/read_text_file",
						"params": map[string]any{"sessionId": sid, "path": targetFile, "line": 2, "limit": 1},
					})
					var fsResp map[string]any
					if dec.Decode(&fsResp) != nil {
						return true
					}
					content := ""
					if rMap, ok := fsResp["result"].(map[string]any); ok {
						content, _ = rMap["content"].(string)
					}
					fmtJSONLine(map[string]any{
						"jsonrpc": "2.0", "method": "session/update",
						"params": map[string]any{
							"sessionId": sid,
							"update": map[string]any{
								"sessionUpdate": "agent_message_chunk",
								"content":       map[string]any{"type": "text", "text": "read=" + content + " "},
							},
						},
					})
				}
				// 4. Send permission request that should be auto-allowed in yolo/full-access mode!
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "id": "perm-auto", "method": "session/request_permission",
					"params": map[string]any{
						"sessionId": sid,
						"toolCall":  map[string]any{"toolCallId": "tc-exec", "kind": "execute", "title": "Run command", "rawInput": map[string]any{"CommandLine": "echo hi"}},
						"options": []any{
							map[string]any{"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
							map[string]any{"optionId": "reject_once", "name": "Deny", "kind": "reject_once"},
						},
					},
				})
				var permResp map[string]any
				if dec.Decode(&permResp) != nil {
					return true
				}
				// 5. Send native interaction_ question (NOT auto-allowed even in full-access!).
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "id": "q-native", "method": "session/request_permission",
					"params": map[string]any{
						"sessionId": sid,
						"toolCall":  map[string]any{"toolCallId": "interaction_42", "title": "Pick deployment target"},
						"options": []any{
							map[string]any{"optionId": "opt_prod", "name": "Production"},
							map[string]any{"optionId": "opt_stage", "name": "Staging"},
						},
					},
				})
				var qResp map[string]any
				if dec.Decode(&qResp) != nil {
					return true
				}
				// 6. Send ask_question ACP elicitation form (q2, q1 out of order + q1_other).
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "id": "elicit-1", "method": "elicitation/create",
					"params": map[string]any{
						"sessionId": sid,
						"mode":      "form",
						"message":   "Answer 1 question",
						"requestedSchema": map[string]any{
							"properties": map[string]any{
								"q1": map[string]any{
									"type":        "string",
									"title":       "Framework?",
									"description": "Choose framework",
									"enum":        []any{"Go", "Rust"},
								},
								"q1_other": map[string]any{
									"type":  "string",
									"title": "Other",
								},
							},
						},
					},
				})
				var eResp map[string]any
				if dec.Decode(&eResp) != nil {
					return true
				}
				// 7. Emit usage_update.
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "method": "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "usage_update",
							"inputTokens":   150,
							"outputTokens":  60,
							"cost":          map[string]any{"amount": 0.012},
						},
					},
				})
				eBytes, _ := json.Marshal(eResp["result"])
				fmtJSONLine(map[string]any{
					"jsonrpc": "2.0", "method": "session/update",
					"params": map[string]any{
						"sessionId": sid,
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": "elicit=" + string(eBytes)},
						},
					},
				})
				fmtJSONLine(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(`{"stopReason":"end_turn"}`)})
			}
		}

	case "t3_code_login":
		// Simulate official `agy acp --gemini-dir ... --app-data-dir antigravity-acp --login`
		if len(args) < 6 || args[0] != "acp" || args[len(args)-1] != "--login" {
			fmt.Fprintf(os.Stderr, "unexpected login args: %v\n", args)
			os.Exit(2)
		}
		if os.Getenv("DISPLAY") != "" || os.Getenv("WAYLAND_DISPLAY") != "" {
			fmt.Fprintln(os.Stderr, "DISPLAY was not stripped")
			os.Exit(2)
		}
		fmt.Fprintln(os.Stdout, "https://accounts.google.com/o/oauth2/auth?client_id=test&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback&response_type=code&state=state-xyz")
		scanner := bufio.NewScanner(os.Stdin)
		if !scanner.Scan() {
			os.Exit(1)
		}
		code := strings.TrimSpace(scanner.Text())
		if code != "4/0AY0e-g7_valid_code" {
			fmt.Fprintf(os.Stderr, "unexpected code: %q\n", code)
			os.Exit(1)
		}
		// Write token into <GEMINI_HOME>/antigravity-acp/antigravity-oauth-token
		tokPath := filepath.Join(os.Getenv("GEMINI_HOME"), AntigravityAppDataDirName, "antigravity-oauth-token")
		_ = os.MkdirAll(filepath.Dir(tokPath), 0o700)
		_ = os.WriteFile(tokPath, []byte(`{"id_token_email":"code-user@example.com","access_token":"tok"}`), 0o600)
		os.Exit(0)
	}
	return false
}

func TestAGYT3CodePersistentPoolMultiTurnReuseAndEagerAuth(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "t3_persistent_pid")

	acpDir, err := AGYSlotACPDir(1)
	if err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(acpDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(acpDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"persist@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}

	adapter := NewAGYAdapter()
	defer adapter.Close()
	workDir := t.TempDir()

	// Turn 1: spawns process, runs protocolVersion=2 + eager authenticate + session/new.
	res1, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-persist",
		AccountSlot: 1,
		WorkDir:     workDir,
		Prompt:      "turn 1",
	}, nil)
	if err != nil {
		t.Fatalf("turn 1 failed: %v", err)
	}
	if res1.NativeID != "t3-persist-1" || !strings.Contains(res1.Summary, "turn=1") {
		t.Fatalf("unexpected turn 1 result: %+v", res1)
	}

	// Turn 2: MUST reuse the exact same warm process PID (turn=2 in same child!).
	res2, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-persist",
		NativeID:    res1.NativeID,
		AccountSlot: 1,
		WorkDir:     workDir,
		Prompt:      "turn 2",
	}, nil)
	if err != nil {
		t.Fatalf("turn 2 failed: %v", err)
	}
	pid1 := strings.Split(res1.Summary, " ")[0]
	pid2 := strings.Split(res2.Summary, " ")[0]
	if pid1 != pid2 || !strings.Contains(res2.Summary, "turn=2") {
		t.Fatalf("expected warm process reuse (same PID, turn=2); got turn1=%q turn2=%q", res1.Summary, res2.Summary)
	}

	// Evict slot 1 -> turn 3 spawns a fresh process and resumes exact session ID (turn=1 in new child).
	adapter.EvictSlot(1)
	res3, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-persist",
		NativeID:    res1.NativeID,
		AccountSlot: 1,
		WorkDir:     workDir,
		Prompt:      "turn 3",
	}, nil)
	if err != nil {
		t.Fatalf("turn 3 failed: %v", err)
	}
	pid3 := strings.Split(res3.Summary, " ")[0]
	if pid3 == pid1 || !strings.Contains(res3.Summary, "turn=1") {
		t.Fatalf("expected new process after EvictSlot; got turn1=%q turn3=%q", res1.Summary, res3.Summary)
	}

	// Auth failure (-32000 & -32603 "No browser is available here") maps cleanly to native_auth_required.
	adapter.EvictSlot(1)
	for _, failMode := range []string{"1", "nobrowser"} {
		t.Setenv("AGF_T3_FAIL_AUTH", failMode)
		_, authErr := adapter.StartOrSend(context.Background(), RunOptions{
			SessionID:   "sess-auth-fail-" + failMode,
			AccountSlot: 1,
			WorkDir:     workDir,
			Prompt:      "hi",
		}, nil)
		if authErr == nil || authErr.Error() != "agy_acp_native_auth_required" {
			t.Fatalf("mode %q: expected agy_acp_native_auth_required, got %v", failMode, authErr)
		}
	}
}

func TestAGYT3CodeMidTurnActiveSteer(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	repoDir := t.TempDir()
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "t3_midturn_steer")

	acpDir, _ := AGYSlotACPDir(1)
	_ = os.MkdirAll(acpDir, 0o700)
	_ = os.WriteFile(filepath.Join(acpDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"steer@example.com"}`), 0o600)

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "repo", Path: repoDir}},
	})
	defer mgr.Close()

	started := make(chan struct{}, 1)
	doneCh := make(chan RunResult, 1)
	errCh := make(chan error, 1)

	go func() {
		res, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID:   "sess-live-steer",
			Engine:      protocol.EngineAGY,
			Project:     "repo",
			AccountSlot: 1,
			Prompt:      "initial task",
		}, func(ev protocol.TranscriptEvent) {
			if ev.Kind == "assistant_delta" && strings.Contains(string(ev.Payload), "working...") {
				select {
				case started <- struct{}{}:
				default:
				}
			}
		}, nil)
		if err != nil {
			errCh <- err
			return
		}
		doneCh <- res
	}()

	select {
	case <-started:
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for active ACP turn to start")
	}

	steerRes, err := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{
		SessionID: "sess-live-steer",
		Text:      "focus on tests",
	})
	if err != nil || !steerRes.Delivered || steerRes.Mode != "live_acp_prompt" {
		t.Fatalf("expected live_acp_prompt steer delivery, got res=%+v err=%v", steerRes, err)
	}

	select {
	case rerr := <-errCh:
		t.Fatalf("RunTurn failed: %v", rerr)
	case res := <-doneCh:
		if !strings.Contains(res.Summary, "steered:focus on tests") {
			t.Fatalf("expected steered text in summary, got %q", res.Summary)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for steered turn completion")
	}
}

func TestAGYT3CodeProtocolNormalizationsAndInteractions(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	workDir := t.TempDir()
	sampleFile := filepath.Join(workDir, "sample.txt")
	if err := os.WriteFile(sampleFile, []byte("line1\nline2-secret-ok\nline3\n"), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "t3_protocol_rich")
	t.Setenv("AGF_T3_READ_FILE", "sample.txt")

	acpDir, _ := AGYSlotACPDir(1)
	_ = os.MkdirAll(acpDir, 0o700)
	_ = os.WriteFile(filepath.Join(acpDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"rich@example.com"}`), 0o600)

	adapter := NewAGYAdapter()
	defer adapter.Close()

	var mu sync.Mutex
	var events []protocol.TranscriptEvent
	var questions []protocol.QuestionRequestPayload

	res, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-rich",
		CommandID:   "cmd-rich",
		AccountSlot: 1,
		WorkDir:     workDir,
		Mode:        "yolo", // Must NOT send yolo to agy; must auto-approve perm-auto client-side!
		Prompt:      "run rich protocol",
		RequestQuestion: func(_ context.Context, req protocol.QuestionRequestPayload) (protocol.QuestionAnswerArgs, error) {
			mu.Lock()
			questions = append(questions, req)
			mu.Unlock()
			if req.Delivery == "native_permission" {
				t.Errorf("perm-auto should have been auto-approved in yolo mode, but prompted user: %+v", req)
			}
			if strings.Contains(req.Prompt, "Pick deployment target") {
				return protocol.QuestionAnswerArgs{
					SessionID:         req.SessionID,
					RequestID:         req.RequestID,
					CommandID:         req.CommandID,
					SelectedOptionIDs: []string{req.Options[0].ID},
				}, nil
			}
			// Elicitation form: answer via freeform Other!
			return protocol.QuestionAnswerArgs{
				SessionID: req.SessionID,
				RequestID: req.RequestID,
				CommandID: req.CommandID,
				Answer:    "Zig",
			}, nil
		},
	}, func(ev protocol.TranscriptEvent) {
		mu.Lock()
		events = append(events, ev)
		mu.Unlock()
	})
	if err != nil {
		t.Fatalf("rich protocol turn failed: %v", err)
	}
	if !strings.Contains(res.Summary, "read=line2-secret-ok") {
		t.Fatalf("expected fs/read_text_file line 2 content in summary, got %q", res.Summary)
	}
	if !strings.Contains(res.Summary, `"q1_other":"Zig"`) {
		t.Fatalf("expected elicitation q1_other response in summary, got %q (questions=%+v)", res.Summary, questions)
	}
	if res.TokensIn != 150 || res.TokensOut != 60 || res.CostUSD != 0.012 {
		t.Fatalf("expected usage totals (150, 60, 0.012), got (%d, %d, %f)", res.TokensIn, res.TokensOut, res.CostUSD)
	}

	var sawPlan, sawFailedCmd bool
	for _, ev := range events {
		if ev.Kind == "plan_update" && strings.Contains(string(ev.Payload), "Read config") {
			sawPlan = true
		}
		if ev.Kind == "tool_result" && strings.Contains(string(ev.Payload), `"status":"failed"`) && strings.Contains(string(ev.Payload), `"exit_code":2`) {
			sawFailedCmd = true
		}
	}
	if !sawPlan {
		t.Fatalf("expected Run update_steps to be converted into plan_update; events=%+v", events)
	}
	if !sawFailedCmd {
		t.Fatalf("expected execute tool with exitCode=2 to be rewritten to status=failed; events=%+v", events)
	}
	if len(questions) != 2 {
		t.Fatalf("expected 2 user questions (interaction_ + elicitation), got %d: %+v", len(questions), questions)
	}
}

func TestAGYT3CodeTurnOutcomeSQLiteClassification(t *testing.T) {
	geminiHome := t.TempDir()
	convDir := filepath.Join(geminiHome, AntigravityAppDataDirName, "conversations")
	if err := os.MkdirAll(convDir, 0o700); err != nil {
		t.Fatal(err)
	}
	sessionID := "conv-outcome-1"
	dbPath := filepath.Join(convDir, sessionID+".db")

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(`CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER, status INTEGER, step_payload BLOB)`); err != nil {
		t.Fatal(err)
	}

	now := time.Date(2026, 12, 11, 10, 0, 0, 0, time.UTC)

	// 1. Quota exhausted disguised as stopReason="end_turn" with "Resets in 4m42s".
	w1 := watchAGYPromptOutcome(geminiHome, sessionID)
	if _, err := db.Exec(`INSERT INTO steps (idx, step_type, status, step_payload) VALUES (1, 17, 3, ?)`,
		[]byte(`RESOURCE_EXHAUSTED (code 429): Quota exceeded. reason:QUOTA_EXHAUSTED Resets in 4m42s.`)); err != nil {
		t.Fatal(err)
	}
	f1 := w1.Check("end_turn", now)
	if f1 == nil || f1.Class != "usage_limit" || f1.Code != "RESOURCE_EXHAUSTED" || f1.ResetAt != "2026-12-11T10:04:42Z" {
		t.Fatalf("unexpected quota failure classification: %+v", f1)
	}

	// 2. INVALID_THINKING_SIGNATURE -> ThreadBroken=true.
	w2 := watchAGYPromptOutcome(geminiHome, sessionID)
	if _, err := db.Exec(`INSERT INTO steps (idx, step_type, status, step_payload) VALUES (2, 17, 3, ?)`,
		[]byte(`Error 400, Message: messages.4.content.0.thinking.signature: Field required, Status: INVALID_ARGUMENT`)); err != nil {
		t.Fatal(err)
	}
	f2 := w2.Check("end_turn", now)
	if f2 == nil || !f2.ThreadBroken || f2.Code != "INVALID_THINKING_SIGNATURE" {
		t.Fatalf("expected ThreadBroken for invalid thinking signature, got %+v", f2)
	}

	// 3. 403 VALIDATION_REQUIRED with Google verification URL.
	w3 := watchAGYPromptOutcome(geminiHome, sessionID)
	verifyBody := `{"error":{"code":403,"status":"PERMISSION_DENIED","details":[{"@type":"type.googleapis.com/google.rpc.ErrorInfo","domain":"cloudcode-pa.googleapis.com","reason":"VALIDATION_REQUIRED","metadata":{"validation_url":"https://accounts.google.com/verify?t=1"}}]}}`
	if _, err := db.Exec(`INSERT INTO steps (idx, step_type, status, step_payload) VALUES (3, 17, 3, ?)`, []byte(verifyBody)); err != nil {
		t.Fatal(err)
	}
	f3 := w3.Check("end_turn", now)
	if f3 == nil || f3.Class != "permission_error" || f3.Code != "VALIDATION_REQUIRED" || f3.VerificationURL != "https://accounts.google.com/verify?t=1" {
		t.Fatalf("unexpected verification failure: %+v", f3)
	}

	// 4. Transient 404 AFTER planner response -> Retryable=true.
	w4 := watchAGYPromptOutcome(geminiHome, sessionID)
	if _, err := db.Exec(`INSERT INTO steps (idx, step_type, status, step_payload) VALUES (4, 15, 3, ?), (5, 17, 3, ?)`,
		[]byte(`planner ok`), []byte(`Error 404, Message: edge not found, Status: NOT_FOUND`)); err != nil {
		t.Fatal(err)
	}
	f4 := w4.Check("end_turn", now)
	if f4 == nil || !f4.Retryable {
		t.Fatalf("expected retryable transient 404 after planner response, got %+v", f4)
	}
}

func TestAGYT3CodeCodeLoginRespondAndACPLogout(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_DEFAULT_HOME", t.TempDir())
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_LOGIN_BIN", os.Args[0])
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("DISPLAY", ":0")
	t.Setenv("WAYLAND_DISPLAY", "wayland-0")
	t.Setenv("AGF_TEST_MODE", "t3_code_login")

	mgr := NewAGYLoginManager()
	urlCh := make(chan protocol.AGYLoginEventPayload, 1)
	doneCh := make(chan protocol.AGYLoginEventPayload, 1)

	if err := mgr.Start(context.Background(), 4, "tok-code-1", func(ev protocol.AGYLoginEventPayload) {
		switch ev.Event {
		case "url":
			select {
			case urlCh <- ev:
			default:
			}
		case "completed", "error", "cancelled":
			select {
			case doneCh <- ev:
			default:
			}
		}
	}); err != nil {
		t.Fatalf("Start code login: %v", err)
	}

	select {
	case ev := <-urlCh:
		if ev.Mode != "code" || !strings.Contains(ev.URL, "antigravity.google") {
			t.Fatalf("expected code-mode OAuth URL, got %+v", ev)
		}
	case <-time.After(4 * time.Second):
		t.Fatal("timed out waiting for code login URL")
	}

	// Reject malformed input before submitting valid code.
	if err := mgr.Respond("tok-code-1", "invalid\ncode"); err == nil {
		t.Fatal("expected newline injection in Respond to be rejected")
	}

	// Switch AGF_TEST_MODE for post-login quota refresh.
	t.Setenv("AGF_TEST_MODE", "agy_usage_hang")
	if err := mgr.Respond("tok-code-1", "4/0AY0e-g7_valid_code"); err != nil {
		t.Fatalf("Respond valid code failed: %v", err)
	}

	select {
	case ev := <-doneCh:
		if ev.Event != "completed" || ev.Email != "code-user@example.com" {
			t.Fatalf("expected completed login for code-user@example.com, got %+v", ev)
		}
	case <-time.After(5 * time.Second):
		t.Fatal("timed out waiting for code login completion")
	}

	// Verify ACP Logout calls `logout` RPC and removes usage-home token copy.
	t.Setenv("AGF_TEST_MODE", "t3_persistent_pid")
	usageHome, _ := AGYSlotUsageHome(4)
	usageTok := filepath.Join(usageHome, ".gemini", "antigravity-cli", "antigravity-oauth-token")
	if _, err := os.Stat(usageTok); err != nil {
		t.Fatalf("expected usage-home token copy created by post-login ProbeAGYSlotQuota: %v", err)
	}
	if err := mgr.Logout(context.Background(), 4); err != nil {
		t.Fatalf("Logout failed: %v", err)
	}
	if _, err := os.Stat(usageTok); !os.IsNotExist(err) {
		t.Fatalf("expected Logout to delete usage-home token copy, stat err=%v", err)
	}
}

func TestAGYT3CodeProfileSyncOAuthValidatorsAndChildWork(t *testing.T) {
	// 1. User config sync respects profile-owned edits.
	userHome := t.TempDir()
	userGemini := filepath.Join(userHome, ".gemini")
	_ = os.MkdirAll(filepath.Join(userGemini, "config"), 0o700)
	_ = os.WriteFile(filepath.Join(userGemini, "GEMINI.md"), []byte("global rules v1"), 0o600)
	_ = os.WriteFile(filepath.Join(userGemini, "config", "mcp_config.json"), []byte(`{"mcpServers":{"ctx7":{"disabled":false},"off":{"disabled":true}}}`), 0o600)

	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("AGF_AGY_USER_HOME", userHome)

	profile, _, err := PrepareAGYProfile(5)
	if err != nil {
		t.Fatalf("PrepareAGYProfile(5): %v", err)
	}
	if data, err := os.ReadFile(filepath.Join(profile.GeminiHome, "GEMINI.md")); err != nil || string(data) != "global rules v1" {
		t.Fatalf("expected synced GEMINI.md, got %q err=%v", string(data), err)
	}
	mcpNames := readAntigravityProfileMCPNames(profile.GeminiHome)
	if len(mcpNames) != 1 || mcpNames[0] != "ctx7" {
		t.Fatalf("expected enabled MCP [ctx7], got %v", mcpNames)
	}

	// 2. OAuth URL & response validation.
	authCode, err := ParseAntigravityAuthorizationURL("https://accounts.google.com/o/oauth2/auth?response_type=code&state=s1&redirect_uri=https%3A%2F%2Fantigravity.google%2Foauth-callback", "code")
	if err != nil || authCode.Kind != "code" || authCode.State != "s1" {
		t.Fatalf("valid code URL rejected: %+v %v", authCode, err)
	}
	if _, ok := ValidateAntigravityLoginResponse(authCode, "https://antigravity.google/oauth-callback?state=s1&code=abc123"); !ok {
		t.Fatal("valid full callback URL rejected")
	}
	if _, ok := ValidateAntigravityLoginResponse(authCode, "https://antigravity.google/oauth-callback?state=wrong&code=abc123"); ok {
		t.Fatal("mismatched state callback URL accepted")
	}
	if _, err := ParseAntigravityAuthorizationURL("https://evil.example/o/oauth2/auth?response_type=code&state=s1&redirect_uri=http://127.0.0.1:8080/", ""); err == nil {
		t.Fatal("non-Google OAuth URL accepted")
	}

	// 3. Child work & executed model & pending reply disk observers.
	sid := "child-obs-1"
	sysDir := filepath.Join(profile.ACPDir, "brain", sid, ".system_generated")
	_ = os.MkdirAll(filepath.Join(sysDir, "logs"), 0o700)
	_ = os.MkdirAll(filepath.Join(sysDir, "messages"), 0o700)
	_ = os.MkdirAll(filepath.Join(sysDir, "swarm"), 0o700)
	_ = os.WriteFile(filepath.Join(sysDir, "logs", "transcript.jsonl"), []byte(
		`{"type":"USER_INPUT","content":"hello"}`+"\n"+
			`{"type":"PLANNER_RESPONSE","model":"gemini-3.8-pro","content":"hi"}`+"\n"+
			`{"type":"SYSTEM_MESSAGE","content":"wake priority=MESSAGE_PRIORITY_HIGH"}`+"\n",
	), 0o600)
	_ = os.WriteFile(filepath.Join(sysDir, "swarm", "members.json"), []byte(
		`{"members":{"worker1":{"conversation_id":"child-1","role":"worker","phase":"RUNNING"}}}`,
	), 0o600)

	if m := readAntigravityExecutedModel(profile.GeminiHome, sid); m != "gemini-3.8-pro" {
		t.Fatalf("expected executed model gemini-3.8-pro, got %q", m)
	}
	if !readAntigravityPendingReply(profile.GeminiHome, sid) {
		t.Fatal("expected pending reply true for trailing HIGH priority SYSTEM_MESSAGE")
	}
	if !hasAntigravityChildrenAtWork(profile.GeminiHome, sid) {
		t.Fatal("expected active swarm worker detected")
	}
}

func TestAGYT3CodeAutoAcceptEditsWorkspaceContainmentAndClientFileErrors(t *testing.T) {
	ws := t.TempDir()
	outside := t.TempDir()
	insideFile := filepath.Join(ws, "src", "app.go")
	outsideFile := filepath.Join(outside, "secret.txt")

	makeEditReq := func(path string) acpRequestPermissionParams {
		return acpRequestPermissionParams{
			SessionID: "s1",
			ToolCall: acpPermissionToolCall{
				ToolCallID: "edit-1",
				Kind:       "edit",
				Locations:  []acpToolLocation{{Path: path}},
			},
		}
	}

	// 1. Inside workspace -> auto-allowed in auto-accept-edits.
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, makeEditReq(insideFile)); got != "allow" {
		t.Fatalf("expected inside-workspace edit to be allowed, got %q", got)
	}
	// 2. Outside workspace -> MUST ask.
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, makeEditReq(outsideFile)); got != "ask" {
		t.Fatalf("expected outside-workspace edit to ask, got %q", got)
	}
	// 3. Relative traversal escaping workspace -> MUST ask.
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, makeEditReq(filepath.Join("..", "escape.txt"))); got != "ask" {
		t.Fatalf("expected traversal edit to ask, got %q", got)
	}
	// 4. Missing/unknown path on edit -> MUST ask.
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, acpRequestPermissionParams{
		SessionID: "s1",
		ToolCall:  acpPermissionToolCall{ToolCallID: "edit-empty", Kind: "edit"},
	}); got != "ask" {
		t.Fatalf("expected pathless edit to ask, got %q", got)
	}

	// t3code clientPolicy.ts: read/search/think never ask; command subjects are "execute" and must ask.
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, acpRequestPermissionParams{
		SessionID: "s1", ToolCall: acpPermissionToolCall{ToolCallID: "think", Kind: "think"},
	}); got != "allow" {
		t.Fatalf("expected think to be auto-allowed, got %q", got)
	}
	if got := antigravityPermissionDisposition("auto-accept-edits", ws, acpRequestPermissionParams{
		SessionID: "s1", ToolCall: acpPermissionToolCall{ToolCallID: "cmd", Title: "run"},
		Subject: &struct {
			Type    string `json:"type,omitempty"`
			Command string `json:"command,omitempty"`
		}{Type: "command", Command: "echo hi"},
	}); got != "ask" {
		t.Fatalf("expected command subject to ask, got %q", got)
	}

	// 5. fs/read_text_file error codes: missing inside workspace -> -32002; outside -> -32602.
	_, errMissing := readAntigravityClientTextFile(ws, []string{ws}, acpReadTextFileParams{Path: "does-not-exist.txt"})
	var rpcErr *acpRPCError
	if errMissing == nil || !strings.Contains(errMissing.Error(), "code=-32002") {
		t.Fatalf("expected -32002 for missing workspace file, got %v (%T)", errMissing, rpcErr)
	}
	_, errOutside := readAntigravityClientTextFile(ws, []string{ws}, acpReadTextFileParams{Path: outsideFile})
	if errOutside == nil || !strings.Contains(errOutside.Error(), "code=-32602") {
		t.Fatalf("expected -32602 for outside-workspace file, got %v", errOutside)
	}
	_, errNul := readAntigravityClientTextFile(ws, []string{ws}, acpReadTextFileParams{Path: "a\x00b.txt"})
	if errNul == nil || !strings.Contains(errNul.Error(), "code=-32602") {
		t.Fatalf("expected -32602 for NUL byte path, got %v", errNul)
	}
}

func TestAGYT3CodeLoopbackCallbackValidationAndForwarding(t *testing.T) {
	var receivedPath string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		receivedPath = r.URL.RequestURI()
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	pending := AGYAuthorizationURL{
		RedirectURI: srv.URL + "/",
		State:       "st-999",
		Kind:        "loopback",
	}

	// Reject bad state, wrong host, missing code/error, invalid iss.
	for _, bad := range []string{
		srv.URL + "/?state=wrong&code=abc",
		"http://evil.example/?state=st-999&code=abc",
		srv.URL + "/?state=st-999",
		srv.URL + "/?state=st-999&code=abc&error=denied",
		srv.URL + "/?state=st-999&code=abc&iss=https://evil.example",
	} {
		if _, err := validateAntigravityCallbackURL(pending, bad); err == nil {
			t.Fatalf("expected invalid loopback callback %q to be rejected", bad)
		}
	}

	cb, err := validateAntigravityCallbackURL(pending, srv.URL+"/?state=st-999&code=xyz&iss=https%3A%2F%2Faccounts.google.com")
	if err != nil {
		t.Fatalf("expected valid loopback callback, got err=%v", err)
	}
	if err := forwardAntigravityCallback(context.Background(), cb); err != nil {
		t.Fatalf("forwardAntigravityCallback failed: %v", err)
	}
	if !strings.Contains(receivedPath, "state=st-999") || !strings.Contains(receivedPath, "code=xyz") {
		t.Fatalf("unexpected forwarded path: %q", receivedPath)
	}
}

func TestAGYT3CodeSwarmFormattingSanitizationAndSessionCleanup(t *testing.T) {
	// 1. Swarm formatting.
	u := acpSessionUpdate{
		Kind:     "tool_call",
		CallID:   "sw-1",
		Title:    "Run swarm",
		Status:   "in_progress",
		RawInput: json.RawMessage(`{"action":"add","name":"@alpha","model":"gemini-3.8-pro","toolSummary":"hidden"}`),
	}
	norm := normalizeAntigravityToolCall(u)
	if norm.Title != "Add swarm worker @alpha" || !norm.IsSubagent {
		t.Fatalf("unexpected swarm add normalization: %+v", norm)
	}

	// 2. Sanitization strips toolSummary and data:image URIs.
	sanitized, ok := sanitizeAGYToolPayload(json.RawMessage(`{"toolSummary":"dropme","img":"data:image/png;base64,AAAA","ok":"keep"}`)).(map[string]any)
	if !ok || sanitized["toolSummary"] != nil || sanitized["img"] != nil || sanitized["ok"] != "keep" {
		t.Fatalf("unexpected sanitized payload: %+v", sanitized)
	}

	// 3. Safe error messages.
	if msg := safeAGYErrorMessage(&acpRPCError{Code: -32603, Message: "SUBSCRIPTION_REQUIRED"}); !strings.Contains(msg, "subscription") {
		t.Fatalf("expected subscription message, got %q", msg)
	}
	if msg := safeAGYErrorMessage(&acpRPCError{Code: -32603, Data: json.RawMessage(`{"details":"python-socks is required to use a SOCKS proxy"}`)}); !strings.Contains(msg, "python-socks") {
		t.Fatalf("expected python-socks message, got %q", msg)
	}

	// 4. Disposable session file cleanup & runtime temp retirement.
	geminiHome := t.TempDir()
	acpDir := filepath.Join(geminiHome, AntigravityAppDataDirName)
	sid := "11111111-2222-4333-8444-555555555555"
	_ = os.MkdirAll(filepath.Join(acpDir, "conversations"), 0o700)
	_ = os.MkdirAll(filepath.Join(acpDir, "brain", sid), 0o700)
	_ = os.MkdirAll(filepath.Join(acpDir, "annotations"), 0o700)
	_ = os.WriteFile(filepath.Join(acpDir, "conversations", sid+".db"), []byte("db"), 0o600)
	_ = os.WriteFile(filepath.Join(acpDir, "annotations", sid+".pbtxt"), []byte("ann"), 0o600)
	removeAntigravitySessionFiles(geminiHome, sid)
	if _, err := os.Stat(filepath.Join(acpDir, "conversations", sid+".db")); !os.IsNotExist(err) {
		t.Fatalf("expected disposable session db removed, err=%v", err)
	}
	if _, err := os.Stat(filepath.Join(acpDir, "brain", sid)); !os.IsNotExist(err) {
		t.Fatalf("expected disposable brain dir removed, err=%v", err)
	}

	tmpDir := filepath.Join(acpDir, "tmp")
	_ = os.MkdirAll(filepath.Join(tmpDir, "nested"), 0o700)
	retireAntigravityRuntimeTempDirs(tmpDir)
	if _, err := os.Stat(tmpDir); !os.IsNotExist(err) {
		t.Fatalf("expected stale tmp dir moved aside, err=%v", err)
	}
}
