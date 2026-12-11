package agents

import (
	"context"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

func buildV65MockCLI(t *testing.T) string {
	t.Helper()
	srcDir := t.TempDir()
	mod := "module v65mockcli\n\ngo 1.21\n"
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte(mod), 0o600); err != nil {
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
			if v := os.Getenv("V65_VERSION_OUT"); v != "" {
				fmt.Fprintln(os.Stdout, v)
			} else {
				fmt.Fprintln(os.Stdout, "claude 2.1.42 (Claude Code)")
			}
			return
		}
	}

	mode := os.Getenv("V65_MOCK_MODE")
	switch mode {
	case "question_and_steer":
		emit(map[string]any{"type": "system", "subtype": "init", "session_id": "nat-q-1", "turn_id": "turn-q-1"})
		emit(map[string]any{
			"type":          "question_request",
			"request_id":    "q-req-1",
			"header":        "Target env sk-proj-secret1234567890abcdef",
			"prompt":        "Deploy to which environment?",
			"options":       []map[string]any{{"id": "staging", "label": "Staging"}, {"id": "prod", "label": "Production"}},
			"multi_select":  false,
			"allow_freeform": true,
		})
		sc := bufio.NewScanner(os.Stdin)
		var received []string
		if os.Getenv("V65_WAIT_STEER") == "1" {
			emit(map[string]any{"type": "status", "status": "running", "ready_for_steer": true})
			for sc.Scan() {
				line := sc.Text()
				received = append(received, line)
				if strings.Contains(line, "\"type\":\"user\"") && strings.Contains(line, "Focus on unit tests") {
					break
				}
			}
		}
		emit(map[string]any{
			"type":       "result",
			"session_id": "nat-q-1",
			"turn_id":    "turn-q-1",
			"result":     strings.Join(received, "|"),
		})

	case "ask_user_question_tool":
		emit(map[string]any{
			"type": "assistant",
			"message": map[string]any{
				"model": "claude-sonnet-4-5",
				"content": []any{
					map[string]any{
						"type": "tool_use",
						"id":   "ask-tool-1",
						"name": "AskUserQuestion",
						"input": map[string]any{
							"questions": []any{
								map[string]any{
									"header":      "Auth",
									"question":    "Pick auth mode",
									"multiSelect": false,
									"options": []any{
										map[string]any{"label": "OAuth", "description": "Use browser OAuth"},
										map[string]any{"label": "Token", "description": "Use API token"},
									},
								},
							},
						},
					},
				},
			},
		})
		emit(map[string]any{"type": "result", "session_id": "nat-ask-1", "result": "observed-only"})

	case "slow_oneshot":
		emit(map[string]any{"type": "system", "subtype": "init", "session_id": "nat-oneshot-1"})
		time.Sleep(1500 * time.Millisecond)
		emit(map[string]any{"type": "result", "session_id": "nat-oneshot-1", "result": "oneshot done"})

	case "timeline":
		emit(map[string]any{"type": "turn.started", "thread_id": "cx-t-1", "turn_id": "nat-turn-99"})
		emit(map[string]any{
			"type": "plan",
			"items": []any{
				map[string]any{"id": "p1", "label": "Inspect code", "status": "in_progress"},
				map[string]any{"id": "p2", "label": "Run tests", "status": "pending"},
			},
		})
		emit(map[string]any{
			"type": "plan_update",
			"items": []any{
				map[string]any{"id": "p1", "label": "Inspect code", "status": "completed"},
				map[string]any{"id": "p2", "label": "Run tests", "status": "completed"},
			},
		})
		emit(map[string]any{
			"type": "subagent_start",
			"id":   "sub-1",
			"name": "explorer",
			"role": "search",
		})
		emit(map[string]any{
			"type":    "subagent_result",
			"id":      "sub-1",
			"name":    "explorer",
			"status":  "completed",
			"summary": "Found 2 targets",
		})
		emit(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":                "call-ls",
				"type":              "command_execution",
				"command":           "ls -la",
				"aggregated_output": "pass.txt\nreadme.md",
				"exit_code":         0,
			},
		})
		emit(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":                "call-test",
				"type":              "command_execution",
				"command":           "go test ./...",
				"aggregated_output": "--- PASS: TestAlpha (0.01s)\n--- FAIL: TestBeta (0.02s)\n--- SKIP: TestGamma (0.00s)\nFAIL",
				"exit_code":         1,
			},
		})
		emit(map[string]any{
			"type":          "turn.completed",
			"turn_id":       "nat-turn-99",
			"prompt_tokens": 111,
			"completion_tokens": 22,
			"total_cost_usd": 0.007,
		})

	case "non_test_tool":
		emit(map[string]any{"type": "turn.started", "thread_id": "cx-nt-1", "turn_id": "nat-turn-nt"})
		emit(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":                "call-ls-only",
				"type":              "command_execution",
				"command":           "cat notes.txt",
				"aggregated_output": "1 passed check mentioned in prose",
				"exit_code":         0,
			},
		})
		emit(map[string]any{"type": "turn.completed", "turn_id": "nat-turn-nt"})

	case "agy_slot_report":
		payload := map[string]any{
			"home":        os.Getenv("HOME"),
			"userprofile": os.Getenv("USERPROFILE"),
			"xdg_config":  os.Getenv("XDG_CONFIG_HOME"),
			"xdg_data":    os.Getenv("XDG_DATA_HOME"),
			"xdg_cache":   os.Getenv("XDG_CACHE_HOME"),
			"xdg_state":   os.Getenv("XDG_STATE_HOME"),
			"gemini_home": os.Getenv("GEMINI_HOME"),
			"ssh":         os.Getenv("SSH_CONNECTION"),
			"args":        strings.Join(os.Args[1:], " "),
		}
		b, _ := json.Marshal(payload)
		dec := json.NewDecoder(os.Stdin)
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return
			}
			method, _ := req["method"].(string)
			result := "{}"
			switch method {
			case "initialize":
				result = "{\"protocolVersion\":1,\"agentInfo\":{\"name\":\"antigravity-acp\",\"version\":\"1.5.27\"},\"agentCapabilities\":{\"sessionCapabilities\":{\"resume\":{}}}}"
			case "session/new", "session/resume":
				result = "{\"sessionId\":\"agy-iso-1\"}"
			case "session/prompt":
				emit(map[string]any{
					"jsonrpc": "2.0",
					"method":  "session/update",
					"params": map[string]any{
						"sessionId": "agy-iso-1",
						"update": map[string]any{
							"sessionUpdate": "agent_message_chunk",
							"content":       map[string]any{"type": "text", "text": string(b)},
						},
					},
				})
				result = "{\"stopReason\":\"end_turn\"}"
			}
			if req["id"] != nil {
				emit(map[string]any{"jsonrpc": "2.0", "id": req["id"], "result": json.RawMessage(result)})
			}
		}
	}
}
`
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}
	binName := "v65mockcli"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(srcDir, binName)
	cmd := exec.Command("go", "build", "-o", binPath, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build v65 mock cli: %v\n%s", err, string(out))
	}
	return binPath
}

func TestV65CapabilityLedgerTruthfulnessAndVersionProbe(t *testing.T) {
	mockBin := buildV65MockCLI(t)
	missingBin := filepath.Join(t.TempDir(), "does-not-exist-cli")

	t.Setenv("AGF_CLAUDE_BIN", mockBin)
	t.Setenv("AGF_PI_BIN", missingBin)
	t.Setenv("V65_VERSION_OUT", filepath.Join(t.TempDir(), "bin")+" claude 2.1.42 sk-proj-secret1234567890abcdef "+strings.Repeat("x", 80))

	// On macOS a newly linked unsigned fixture may spend the entire production
	// probe budget in the OS first-launch check. Test its wire output on a warm
	// executable; a cold timeout correctly means installed/unknown in production.
	warmCtx, warmCancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer warmCancel()
	warmStart := time.Now()
	if out, err := exec.CommandContext(warmCtx, mockBin, "--version").Output(); err != nil || len(out) == 0 {
		t.Fatalf("fixture first launch failed: %v", err)
	}
	t.Logf("fixture first launch took %s", time.Since(warmStart))

	installed, ver := ProbeEngineVersion(context.Background(), protocol.EngineClaudeCode)
	if !installed {
		t.Fatal("expected claude_code to be detected as installed")
	}
	if ver == "" || len(ver) > capabilityMaxVersionLen {
		t.Fatalf("expected non-empty bounded version <= %d chars, got %q (len=%d)", capabilityMaxVersionLen, ver, len(ver))
	}
	if strings.Contains(ver, "sk-proj-") || strings.Contains(ver, string(filepath.Separator)) {
		t.Fatalf("version leaked secret or host path: %q", ver)
	}

	missInstalled, missVer := ProbeEngineVersion(context.Background(), protocol.EnginePi)
	if missInstalled || missVer != "" {
		t.Fatalf("expected missing pi to report (false, \"\"), got (%v, %q)", missInstalled, missVer)
	}

	// Self test binary must NOT be executed without AGF_TEST_VERSION_PROBE=1.
	t.Setenv("AGF_CODEX_BIN", os.Args[0])
	selfInstalled, selfVer := ProbeEngineVersion(context.Background(), protocol.EngineCodex)
	if !selfInstalled || selfVer != "" {
		t.Fatalf("expected self test binary probe to skip execution and return (true, \"\"), got (%v, %q)", selfInstalled, selfVer)
	}

	// Ledger truthfulness checks.
	missingEntry := BuildEngineCapabilityEntry(protocol.EnginePi, false, "")
	if len(missingEntry.Capabilities) != 17 {
		t.Fatalf("expected 17 dimensions for missing pi, got %d", len(missingEntry.Capabilities))
	}
	if missingEntry.Capabilities["streaming_text"].Status != protocol.CapUnsupported ||
		missingEntry.Capabilities["streaming_text"].Source != "binary_probe" {
		t.Fatalf("expected binary_probe unsupported for missing engine, got %+v", missingEntry.Capabilities["streaming_text"])
	}
	if missingEntry.Capabilities["file_broker"].Status != protocol.CapUnsupported ||
		missingEntry.Capabilities["file_broker"].Source != "adapter_contract" {
		t.Fatalf("expected adapter_contract unsupported for file_broker, got %+v", missingEntry.Capabilities["file_broker"])
	}

	agyEntry := BuildEngineCapabilityEntry(protocol.EngineAGY, true, "1.5.25")
	if agyEntry.Protocol != "acp" || len(agyEntry.Capabilities) != 17 {
		t.Fatalf("unexpected agy entry: %+v", agyEntry)
	}
	if agyEntry.Capabilities["slot_isolation"].Status != protocol.CapSupported {
		t.Fatalf("expected agy slot_isolation supported, got %+v", agyEntry.Capabilities["slot_isolation"])
	}
	if agyEntry.Capabilities["active_steer"].Status != protocol.CapSupported {
		t.Fatalf("expected active_steer partial, got %+v", agyEntry.Capabilities["active_steer"])
	}
	if agyEntry.Capabilities["file_broker"].Status != protocol.CapPartial || agyEntry.Capabilities["terminal_broker"].Status != protocol.CapUnsupported {
		t.Fatalf("expected file_broker and terminal_broker unsupported, got %+v", agyEntry.Capabilities)
	}

	claudeEntry := BuildEngineCapabilityEntry(protocol.EngineClaudeCode, true, ver)
	if claudeEntry.Capabilities["slot_isolation"].Status != protocol.CapUnsupported {
		t.Fatalf("expected claude slot_isolation unsupported, got %+v", claudeEntry.Capabilities["slot_isolation"])
	}
	if claudeEntry.Capabilities["generic_question"].Status != protocol.CapPartial {
		t.Fatalf("expected claude generic_question partial, got %+v", claudeEntry.Capabilities["generic_question"])
	}
	if agyEntry.Capabilities["permission_approval"].Status != protocol.CapPartial || agyEntry.Capabilities["generic_question"].Status != protocol.CapUnsupported {
		t.Fatalf("AGY capability ledger overstates unverified stream response protocols: %+v", agyEntry.Capabilities)
	}

	codexEntry := BuildEngineCapabilityEntry(protocol.EngineCodex, true, "0.98.0")
	if codexEntry.Protocol != "jsonl" ||
		codexEntry.Capabilities["exact_resume"].Status != protocol.CapSupported ||
		codexEntry.Capabilities["permission_approval"].Status != protocol.CapPartial ||
		codexEntry.Capabilities["generic_question"].Status != protocol.CapPartial {
		t.Fatalf("unexpected codex capability entry: %+v", codexEntry)
	}
}

func TestV65GenericUserQuestionAndAskUserQuestion(t *testing.T) {
	mockBin := buildV65MockCLI(t)
	projDir := t.TempDir()
	t.Setenv("AGF_CLAUDE_BIN", mockBin)

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: projDir}},
	})

	t.Run("legacy question_request is observation only", func(t *testing.T) {
		t.Setenv("V65_MOCK_MODE", "question_and_steer")
		t.Setenv("V65_WAIT_STEER", "0")

		var gotReq protocol.QuestionRequestPayload
		res, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID:                  "sess-q-1",
			Engine:                     protocol.EngineClaudeCode,
			Project:                    "proj",
			Prompt:                     "deploy",
			EnableBidirectionalControl: true,
			OnQuestionRequest: func(req protocol.QuestionRequestPayload) {
				gotReq = req
				go func() {
					_ = mgr.AnswerQuestion(context.Background(), protocol.QuestionAnswerArgs{
						SessionID:         req.SessionID,
						RequestID:         req.RequestID,
						Answer:            "Use sk-proj-secret1234567890abcdef staging",
						SelectedOptionIDs: []string{"staging"},
					})
				}()
			},
		}, nil, nil)
		if err != nil {
			t.Fatalf("RunTurn(question_request) failed: %v", err)
		}
		if gotReq.RequestID != "" {
			t.Fatalf("unverified legacy question event was treated as interactive: %+v", gotReq)
		}
		if strings.Contains(gotReq.Header, "sk-proj-") {
			t.Fatalf("secret leaked in question header: %q", gotReq.Header)
		}
		if strings.Contains(res.Summary, `question_answer`) {
			t.Fatalf("sent unverified Fleet question response to Claude: %q", res.Summary)
		}
	})

	t.Run("AskUserQuestion transcript tool_use is observation only", func(t *testing.T) {
		t.Setenv("V65_MOCK_MODE", "ask_user_question_tool")
		var gotReq protocol.QuestionRequestPayload
		res, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID:                  "sess-ask-1",
			Engine:                     protocol.EngineClaudeCode,
			Project:                    "proj",
			Prompt:                     "choose auth",
			EnableBidirectionalControl: true,
			OnQuestionRequest: func(req protocol.QuestionRequestPayload) {
				gotReq = req
				go func() {
					_ = mgr.AnswerQuestion(context.Background(), protocol.QuestionAnswerArgs{
						SessionID:         req.SessionID,
						RequestID:         req.RequestID,
						SelectedOptionIDs: []string{"OAuth"},
						Answer:            "OAuth",
					})
				}()
			},
		}, nil, nil)
		if err != nil {
			t.Fatalf("RunTurn(AskUserQuestion) failed: %v", err)
		}
		if gotReq.RequestID != "" {
			t.Fatalf("transcript tool_use was treated as interactive instead of waiting for SDK control: %+v", gotReq)
		}
		if res.Summary != "observed-only" {
			t.Fatalf("unexpected result for transcript-only question tool: %q", res.Summary)
		}
	})

	t.Run("dismiss question writes dismissed=true and cleans pending map", func(t *testing.T) {
		t.Setenv("V65_MOCK_MODE", "question_and_steer")
		t.Setenv("V65_WAIT_STEER", "0")
		res, err := mgr.RunTurn(context.Background(), RunOptions{
			SessionID:                  "sess-q-dismiss",
			Engine:                     protocol.EngineClaudeCode,
			Project:                    "proj",
			Prompt:                     "dismiss",
			EnableBidirectionalControl: true,
			OnQuestionRequest: func(req protocol.QuestionRequestPayload) {
				go func() {
					_ = mgr.AnswerQuestion(context.Background(), protocol.QuestionAnswerArgs{
						SessionID: req.SessionID,
						RequestID: req.RequestID,
						Dismissed: true,
					})
				}()
			},
		}, nil, nil)
		if err != nil {
			t.Fatalf("RunTurn(dismiss) failed: %v", err)
		}
		if strings.Contains(res.Summary, `question_answer`) {
			t.Fatalf("sent unverified Fleet dismissal response to Claude: %q", res.Summary)
		}
		mgr.mu.Lock()
		pendingCount := len(mgr.questions)
		mgr.mu.Unlock()
		if pendingCount != 0 {
			t.Fatalf("expected pending questions cleaned up, got %d", pendingCount)
		}
	})

	t.Run("question timeout cleanup", func(t *testing.T) {
		t.Setenv("V65_MOCK_MODE", "slow_oneshot")
		reqCtx, cancel := context.WithTimeout(context.Background(), 50*time.Millisecond)
		defer cancel()

		ch, cleanup := mgr.RegisterPendingQuestion("sess-timeout", "q-timeout-1")
		select {
		case <-ch:
			t.Fatal("did not expect answer")
		case <-reqCtx.Done():
			cleanup()
		}
		mgr.mu.Lock()
		_, stillPresent := mgr.questions[approvalKey("sess-timeout", "q-timeout-1")]
		mgr.mu.Unlock()
		if stillPresent {
			t.Fatal("expected pending question to be removed after cleanup")
		}
	})
}

func TestV65LiveActiveSteerAndHonestFallback(t *testing.T) {
	mockBin := buildV65MockCLI(t)
	projDir := t.TempDir()
	t.Setenv("AGF_CLAUDE_BIN", mockBin)

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj", Path: projDir}},
	})

	// 1. Not running -> mode="not_running"
	notRunning, err := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{
		SessionID: "sess-missing",
		Text:      "focus on tests",
	})
	if err != nil || notRunning.Delivered || notRunning.Mode != "not_running" {
		t.Fatalf("expected not_running steer result, got %+v (err=%v)", notRunning, err)
	}

	// 2. Live bidirectional turn -> mode="live_stdin", delivered=true, event emitted, child receives JSON
	t.Setenv("V65_MOCK_MODE", "question_and_steer")
	t.Setenv("V65_WAIT_STEER", "1")

	var mu sync.Mutex
	var events []protocol.TranscriptEvent
	readyForSteer := make(chan struct{}, 1)

	res, err := mgr.RunTurn(context.Background(), RunOptions{
		SessionID:                  "sess-live-steer",
		Engine:                     protocol.EngineClaudeCode,
		Project:                    "proj",
		Prompt:                     "run",
		EnableBidirectionalControl: true,
		OnQuestionRequest: func(req protocol.QuestionRequestPayload) {
			go func() {
				_ = mgr.AnswerQuestion(context.Background(), protocol.QuestionAnswerArgs{
					SessionID: req.SessionID,
					RequestID: req.RequestID,
					Answer:    "staging",
				})
			}()
		},
	}, func(ev protocol.TranscriptEvent) {
		mu.Lock()
		events = append(events, ev)
		mu.Unlock()
		if ev.Kind == "status" && strings.Contains(string(ev.Payload), "ready_for_steer") {
			select {
			case readyForSteer <- struct{}{}:
			default:
			}
			go func() {
				sr, serr := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{
					SessionID: "sess-live-steer",
					CommandID: "cmd-steer-1",
					Text:      "Focus on unit tests with sk-proj-secret1234567890abcdef",
				})
				if serr != nil || !sr.Delivered || sr.Mode != "live_stdin" {
					t.Errorf("expected live_stdin steer delivery, got %+v (err=%v)", sr, serr)
				}
			}()
		}
	}, nil)
	if err != nil {
		t.Fatalf("RunTurn(live steer) failed: %v", err)
	}
	select {
	case <-readyForSteer:
	case <-time.After(3 * time.Second):
		t.Fatal("child never signaled ready_for_steer")
	}
	if !strings.Contains(res.Summary, `"type":"user"`) || !strings.Contains(res.Summary, "Focus on unit tests") || strings.Contains(res.Summary, "sk-proj-") {
		t.Fatalf("expected redacted stream-json user steer on child stdin, got %q", res.Summary)
	}
	var steerMessage map[string]any
	for _, line := range strings.Split(res.Summary, "|") {
		if !strings.Contains(line, "Focus on unit tests") {
			continue
		}
		if err := json.Unmarshal([]byte(line), &steerMessage); err != nil {
			t.Fatalf("steer stdin line is not valid JSON: %v (%q)", err, line)
		}
		break
	}
	messageBody, _ := steerMessage["message"].(map[string]any)
	content, _ := messageBody["content"].([]any)
	if steerMessage["type"] != "user" || messageBody["role"] != "user" || len(content) != 1 {
		t.Fatalf("steer stdin line is not a stream-json user message: %#v", steerMessage)
	}
	textBlock, _ := content[0].(map[string]any)
	steerText, _ := textBlock["text"].(string)
	if textBlock["type"] != "text" || !strings.Contains(steerText, "Focus on unit tests") || strings.Contains(steerText, "sk-proj-") {
		t.Fatalf("steer stdin message has unexpected text block: %#v", textBlock)
	}
	mu.Lock()
	sawSteerEvent := false
	for _, ev := range events {
		if ev.Kind == "user_steer" {
			sawSteerEvent = true
			if strings.Contains(string(ev.Payload), "sk-proj-") {
				t.Fatalf("user_steer event leaked secret: %s", string(ev.Payload))
			}
		}
	}
	mu.Unlock()
	if !sawSteerEvent {
		t.Fatal("expected user_steer transcript event")
	}

	// 3. One-shot turn without live stdin -> honest queue_fallback (never fake live delivery)
	t.Setenv("V65_MOCK_MODE", "slow_oneshot")
	started := make(chan struct{}, 1)
	doneCh := make(chan error, 1)
	go func() {
		_, rerr := mgr.RunTurn(context.Background(), RunOptions{
			SessionID:                  "sess-oneshot-steer",
			Engine:                     protocol.EngineClaudeCode,
			Project:                    "proj",
			Prompt:                     "oneshot",
			EnableBidirectionalControl: false,
		}, func(ev protocol.TranscriptEvent) {
			if ev.Kind == "status" {
				select {
				case started <- struct{}{}:
				default:
				}
			}
		}, nil)
		doneCh <- rerr
	}()
	select {
	case <-started:
	case <-time.After(3 * time.Second):
		t.Fatal("oneshot turn did not start")
	}
	fbRes, fbErr := mgr.SteerSession(context.Background(), protocol.SessionSteerArgs{
		SessionID: "sess-oneshot-steer",
		Text:      "steer during oneshot",
	})
	if fbErr != nil || fbRes.Delivered || fbRes.Mode != "queue_fallback" {
		t.Fatalf("expected honest queue_fallback during oneshot turn, got %+v (err=%v)", fbRes, fbErr)
	}
	if rerr := <-doneCh; rerr != nil {
		t.Fatalf("oneshot RunTurn failed: %v", rerr)
	}
}

func TestV65PerTurnTimelineCollectorAndCaptureTurnDiffState(t *testing.T) {
	mockBin := buildV65MockCLI(t)
	t.Setenv("AGF_CODEX_BIN", mockBin)

	// 1. Real git repo with modified tracked file -> complete capture state + rich timeline.
	gitDir := initTempGitRepo(t)
	if err := os.WriteFile(filepath.Join(gitDir, "main.go"), []byte("package main\n\nfunc main() { println(\"v65\") }\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "gitproj", Path: gitDir}},
	})

	t.Setenv("V65_MOCK_MODE", "timeline")
	var gotTurn protocol.TurnDiffPayload
	var sawUsage bool
	res, err := mgr.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-timeline-1",
		Engine:    protocol.EngineCodex,
		Project:   "gitproj",
		Prompt:    "run timeline",
	}, func(ev protocol.TranscriptEvent) {
		if ev.Kind == "usage" {
			sawUsage = true
		}
	}, func(td protocol.TurnDiffPayload) {
		gotTurn = td
	})
	if err != nil {
		t.Fatalf("RunTurn(timeline) failed: %v", err)
	}
	if !sawUsage || res.TokensIn != 111 || res.TokensOut != 22 || res.CostUSD != 0.007 {
		t.Fatalf("expected normalized usage event and totals, sawUsage=%v res=%+v", sawUsage, res)
	}
	if gotTurn.NativeTurnID != "nat-turn-99" {
		t.Fatalf("NativeTurnID = %q, want nat-turn-99", gotTurn.NativeTurnID)
	}
	if gotTurn.CaptureState != "complete" {
		t.Fatalf("CaptureState = %q, want complete", gotTurn.CaptureState)
	}
	if len(gotTurn.Plan) != 2 || gotTurn.Plan[0].Status != "completed" || gotTurn.Plan[1].Status != "completed" {
		t.Fatalf("expected deduped 2-item completed plan, got %+v", gotTurn.Plan)
	}
	if len(gotTurn.Subagents) != 1 || gotTurn.Subagents[0].Status != "completed" || gotTurn.Subagents[0].Role != "search" || gotTurn.Subagents[0].Summary != "Found 2 targets" {
		t.Fatalf("expected deduped subagent item preserving role and updated summary, got %+v", gotTurn.Subagents)
	}
	if gotTurn.TestSummary == nil ||
		gotTurn.TestSummary.Command != "go test ./..." ||
		gotTurn.TestSummary.Passed != 1 ||
		gotTurn.TestSummary.Failed != 1 ||
		gotTurn.TestSummary.Skipped != 1 ||
		gotTurn.TestSummary.Status != "failed" {
		t.Fatalf("unexpected TestSummary: %+v", gotTurn.TestSummary)
	}

	// 2. Non-test command mentioning "passed" in prose MUST leave TestSummary nil, and non-git dir -> no_git_repo.
	nonGitDir := t.TempDir()
	mgr2 := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "plain", Path: nonGitDir}},
	})
	t.Setenv("V65_MOCK_MODE", "non_test_tool")
	var ntTurn protocol.TurnDiffPayload
	_, err = mgr2.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-non-test",
		Engine:    protocol.EngineCodex,
		Project:   "plain",
		Prompt:    "read notes",
	}, nil, func(td protocol.TurnDiffPayload) {
		ntTurn = td
	})
	if err != nil {
		t.Fatalf("RunTurn(non_test_tool) failed: %v", err)
	}
	if ntTurn.TestSummary != nil {
		t.Fatalf("expected nil TestSummary for non-test command, got %+v", ntTurn.TestSummary)
	}
	if ntTurn.CaptureState != "no_git_repo" {
		t.Fatalf("expected CaptureState=no_git_repo, got %q", ntTurn.CaptureState)
	}

	// 3. Large diff > 256 KiB -> CaptureState="truncated".
	huge := strings.Repeat("b", 300*1024) + "\n"
	if err := os.WriteFile(filepath.Join(gitDir, "main.go"), []byte(huge), 0o644); err != nil {
		t.Fatal(err)
	}
	_, _, _, truncState := CaptureTurnDiffWithState(context.Background(), gitDir)
	if truncState != "truncated" {
		t.Fatalf("expected CaptureState=truncated for >256KiB diff, got %q", truncState)
	}
}

func TestV65AGYIsolationHardeningAndConcurrentSlots(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)

	// 1. BuildAGYSlotEnv creates an owner-only ACL marker and accepts the secured tree on repeat calls.
	env1, home1, err := BuildAGYSlotEnv(1)
	if err != nil {
		t.Fatalf("BuildAGYSlotEnv(1) failed: %v", err)
	}
	slot1Root := filepath.Join(slotsRoot, "slot-1")
	if runtime.GOOS == "windows" {
		markerPath := filepath.Join(slot1Root, ".acl-owner-v2")
		if data, rerr := os.ReadFile(markerPath); rerr != nil || strings.TrimSpace(string(data)) == "" {
			t.Fatalf("expected non-empty %s on Windows, err=%v", markerPath, rerr)
		}
		// The current marker lets subsequent starts avoid rescanning the tree.
		if _, _, err := BuildAGYSlotEnv(1); err != nil {
			t.Fatalf("BuildAGYSlotEnv(1) repeat call failed: %v", err)
		}
	} else {
		info, serr := os.Stat(slot1Root)
		if serr != nil || info.Mode().Perm() != 0o700 {
			t.Fatalf("expected slot-1 perm 0700 on Unix, got %v (err=%v)", info, serr)
		}
	}
	_ = env1
	_ = home1

	// 2. Symlink / junction rejection in BuildAGYSlotEnv & writePrivateAtomicFile.
	targetOutside := t.TempDir()
	slot2Root := filepath.Join(slotsRoot, "slot-2")
	symlinkCreated := false
	if err := os.Symlink(targetOutside, slot2Root); err == nil {
		symlinkCreated = true
	} else if runtime.GOOS == "windows" {
		if out, jerr := exec.Command("cmd", "/c", "mklink", "/J", slot2Root, targetOutside).CombinedOutput(); jerr == nil {
			symlinkCreated = true
		} else {
			t.Logf("skipping Windows symlink/junction check (mklink /J failed: %v %s)", jerr, string(out))
		}
	}
	if symlinkCreated {
		if _, _, berr := BuildAGYSlotEnv(2); berr == nil {
			t.Fatalf("expected BuildAGYSlotEnv(2) to reject symlink/junction at %q", slot2Root)
		}
		if werr := writePrivateAtomicFile(filepath.Join(slot2Root, "quota-cache.json"), []byte("{}")); werr == nil {
			t.Fatalf("expected writePrivateAtomicFile to reject symlink/junction ancestor %q", slot2Root)
		}
		_ = os.Remove(slot2Root)
	}

	// 3. Concurrent 2-slot AGY isolation test (slot 1 and slot 2 in parallel goroutines).
	// Seed per-slot auth so the ACP runtime can start without invoking login.
	for _, sl := range []int{1, 2} {
		acpDir, aerr := AGYSlotACPDir(sl)
		if aerr != nil {
			t.Fatal(aerr)
		}
		if err := os.MkdirAll(acpDir, 0o700); err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(filepath.Join(acpDir, "antigravity-oauth-token"), []byte(`{"id_token_email":"u@example.com"}`), 0o600); err != nil {
			t.Fatal(err)
		}
	}

	mockBin := buildV65MockCLI(t)
	t.Setenv("AGF_AGY_BIN", mockBin)
	t.Setenv("V65_MOCK_MODE", "agy_slot_report")

	adapter := NewAGYAdapter()
	defer adapter.Close()
	type slotReport struct {
		Home        string `json:"home"`
		UserProfile string `json:"userprofile"`
		XDGConfig   string `json:"xdg_config"`
		XDGData     string `json:"xdg_data"`
		XDGCache    string `json:"xdg_cache"`
		XDGState    string `json:"xdg_state"`
		Args        string `json:"args"`
	}

	results := make(map[int]slotReport, 2)
	var mu sync.Mutex
	var wg sync.WaitGroup
	for _, sl := range []int{1, 2} {
		wg.Add(1)
		go func(slot int) {
			defer wg.Done()
			res, rerr := adapter.StartOrSend(context.Background(), RunOptions{
				SessionID:   fmt.Sprintf("sess-conc-%d", slot),
				AccountSlot: slot,
				Prompt:      fmt.Sprintf("run slot %d", slot),
			}, nil)
			if rerr != nil {
				t.Errorf("concurrent AGY slot %d failed: %v", slot, rerr)
				return
			}
			var rep slotReport
			if uerr := json.Unmarshal([]byte(res.Summary), &rep); uerr != nil {
				t.Errorf("unmarshal slot %d report %q: %v", slot, res.Summary, uerr)
				return
			}
			mu.Lock()
			results[slot] = rep
			mu.Unlock()
		}(sl)
	}
	wg.Wait()

	if len(results) != 2 {
		t.Fatalf("expected 2 concurrent slot reports, got %d", len(results))
	}
	for _, sl := range []int{1, 2} {
		rep := results[sl]
		wantHome, _ := agySlotHomeDir(sl)
		wantGemini, _ := AGYSlotGeminiDir(sl)
		otherTag := fmt.Sprintf("slot-%d", 3-sl)
		if rep.Home != wantHome || rep.UserProfile != wantHome {
			t.Fatalf("slot %d HOME/USERPROFILE mismatch: got (%q, %q), want %q", sl, rep.Home, rep.UserProfile, wantHome)
		}
		if !strings.HasPrefix(rep.XDGConfig, wantHome) ||
			!strings.HasPrefix(rep.XDGData, wantHome) ||
			!strings.HasPrefix(rep.XDGCache, wantHome) ||
			!strings.HasPrefix(rep.XDGState, wantHome) {
			t.Fatalf("slot %d XDG dirs leaked outside %q: %+v", sl, wantHome, rep)
		}
		if !strings.Contains(rep.Args, "--gemini-dir "+wantGemini) {
			t.Fatalf("slot %d missing isolated --gemini_dir %q: %q", sl, wantGemini, rep.Args)
		}
		if strings.Contains(rep.Home, otherTag) || strings.Contains(rep.Args, otherTag) {
			t.Fatalf("cross-slot contamination in slot %d: %+v", sl, rep)
		}
	}
}

func TestV65DiscoveryMetadataModelModeAndCaptureQuality(t *testing.T) {
	repoDir := t.TempDir()
	claudeHome := t.TempDir()
	codexHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", codexHome)
	t.Setenv("AGF_HERMES_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())

	claudeDir := filepath.Join(claudeHome, "projects", "demo")
	if err := os.MkdirAll(claudeDir, 0o755); err != nil {
		t.Fatal(err)
	}
	claudeLines := strings.Join([]string{
		mustJSONLine(map[string]any{"sessionId": "cl-v65", "cwd": repoDir, "permissionMode": "plan", "timestamp": "2026-12-09T08:00:01Z", "type": "user", "message": map[string]any{"role": "user", "content": "hi"}}),
		mustJSONLine(map[string]any{"sessionId": "cl-v65", "cwd": repoDir, "timestamp": "2026-12-09T08:00:02Z", "type": "assistant", "message": map[string]any{"role": "assistant", "model": "claude-sonnet-4-5", "content": "hello"}}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(claudeDir, "cl-v65.jsonl"), []byte(claudeLines), 0o644); err != nil {
		t.Fatal(err)
	}

	codexDir := filepath.Join(codexHome, "sessions", "2026")
	if err := os.MkdirAll(codexDir, 0o755); err != nil {
		t.Fatal(err)
	}
	codexLines := strings.Join([]string{
		mustJSONLine(map[string]any{"timestamp": "2026-12-09T08:01:00Z", "type": "session_meta", "payload": map[string]any{"id": "cx-v65", "cwd": repoDir, "model": "gpt-5-codex", "approval_policy": "on-request"}}),
		mustJSONLine(map[string]any{"timestamp": "2026-12-09T08:01:01Z", "type": "event_msg", "payload": map[string]any{"type": "user_message", "message": "check"}}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(codexDir, "rollout-cx-v65.jsonl"), []byte(codexLines), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{Projects: []config.ProjectConfig{{Name: "proj", Path: repoDir}}})
	entries := mgr.DiscoverSessions(context.Background())
	byID := make(map[string]protocol.SessionSyncEntry, len(entries))
	for _, e := range entries {
		byID[e.NativeID] = e
	}

	cl, ok := byID["cl-v65"]
	if !ok || cl.Model != "claude-sonnet-4-5" || cl.Mode != "plan" || cl.CaptureQuality != "bounded_recent" {
		t.Fatalf("unexpected claude discovery entry: %+v", cl)
	}
	cx, ok := byID["cx-v65"]
	if !ok || cx.Model != "gpt-5-codex" || cx.Mode != "on-request" || cx.CaptureQuality != "bounded_recent" {
		t.Fatalf("unexpected codex discovery entry: %+v", cx)
	}
}
