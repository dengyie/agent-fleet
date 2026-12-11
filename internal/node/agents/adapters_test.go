package agents

import (
	"bufio"
	"context"
	"database/sql"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
	_ "modernc.org/sqlite"
)

func TestMain(m *testing.M) {
	if os.Getenv("GO_WANT_HELPER_PROCESS") == "1" {
		runHelperProcess()
		return
	}
	os.Exit(m.Run())
}

// TestHelperProcess documents the cross-platform CLI mock entrypoint handled in TestMain.
func TestHelperProcess(t *testing.T) {
	if os.Getenv("GO_WANT_HELPER_PROCESS") != "1" {
		return
	}
	runHelperProcess()
}

func runHelperProcess() {
	mode := os.Getenv("AGF_TEST_MODE")
	args := os.Args[1:]

	if runAGYT3CodeHelper(mode, args) {
		return
	}

	switch mode {
	case "acp_process_tree":
		runACPProcessTreeFixture()
		return
	case "acp_peer":
		_ = acpFixturePeer(os.Stdin, os.Stdout, os.Getenv("AGF_ACP_SCENARIO"))
		return
	case "slow":
		fmtJSONLine(map[string]any{
			"type":       "system",
			"subtype":    "init",
			"session_id": "slow-native-1",
		})
		time.Sleep(15 * time.Second)

	case "claude":
		fmtJSONLine(map[string]any{
			"type":       "system",
			"subtype":    "init",
			"session_id": "claude-native-123",
			"model":      "claude-sonnet-4-5",
		})
		fmtJSONLine(map[string]any{
			"type": "stream_event",
			"event": map[string]any{
				"delta": map[string]any{
					"type": "text_delta",
					"text": "Working on it ",
				},
			},
		})
		fmtJSONLine(map[string]any{
			"type": "assistant",
			"message": map[string]any{
				"model": "claude-sonnet-4-5",
				"content": []any{
					map[string]any{"type": "thinking", "thinking": "checking files"},
					map[string]any{"type": "tool_use", "id": "call-1", "name": "read_file", "input": map[string]any{"path": "README.md"}},
					map[string]any{"type": "text", "text": "Done with token sk-ant-api03-secretvalue1234567890! Args: " + strings.Join(args, " ")},
				},
				"usage": map[string]any{"input_tokens": 120, "output_tokens": 45},
			},
		})
		fmtJSONLine(map[string]any{
			"type": "user",
			"message": map[string]any{
				"content": []any{
					map[string]any{"type": "tool_result", "tool_use_id": "call-1", "content": "ok"},
				},
			},
		})
		fmtJSONLine(map[string]any{
			"type":           "result",
			"subtype":        "success",
			"session_id":     "claude-native-123",
			"result":         "Completed task with key sk-ant-api03-secretvalue1234567890",
			"total_cost_usd": 0.015,
			"usage":          map[string]any{"input_tokens": 120, "output_tokens": 45},
		})

	case "claude_args":
		fmtJSONLine(map[string]any{
			"type": "assistant",
			"message": map[string]any{
				"model":   "claude-sonnet-4-5",
				"content": []any{map[string]any{"type": "text", "text": "args=" + strings.Join(args, " ")}},
			},
		})
		fmtJSONLine(map[string]any{"type": "result", "subtype": "success", "result": "done"})

	case "stream_json_input":
		line, err := bufio.NewReader(os.Stdin).ReadString('\n')
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmtJSONLine(map[string]any{
			"type": "assistant",
			"message": map[string]any{
				"model": "fixture-model",
				"content": []any{map[string]any{
					"type": "text",
					"text": "args=" + strings.Join(args, " ") + " stdin=" + strings.TrimSpace(line),
				}},
			},
		})
		fmtJSONLine(map[string]any{"type": "result", "subtype": "success", "result": "done"})

	case "stream_json_result_waits_for_eof":
		if _, err := bufio.NewReader(os.Stdin).ReadString('\n'); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmtJSONLine(map[string]any{"type": "result", "subtype": "success", "result": "done"})
		if _, err := io.ReadAll(os.Stdin); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}

	case "claude_sdk_permission":
		scanner := bufio.NewScanner(os.Stdin)
		if !scanner.Scan() {
			fmt.Fprintln(os.Stderr, "missing initial stream-json prompt")
			os.Exit(1)
		}
		fmtJSONLine(map[string]any{
			"type":       "control_request",
			"request_id": "sdk-request-42",
			"request": map[string]any{
				"subtype":     "can_use_tool",
				"tool_name":   "Bash",
				"input":       map[string]any{"command": "echo sdk-compatible"},
				"tool_use_id": "tool-use-99",
			},
		})
		responseLine := ""
		if scanner.Scan() {
			responseLine = scanner.Text()
		}
		fmtJSONLine(map[string]any{
			"type": "assistant",
			"message": map[string]any{
				"content": []any{map[string]any{
					"type": "text",
					"text": "args=" + strings.Join(args, " ") + " response=" + responseLine,
				}},
			},
		})
		fmtJSONLine(map[string]any{"type": "result", "subtype": "success", "result": "done"})

	case "stdin_eof":
		if _, err := io.ReadAll(os.Stdin); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		fmtJSONLine(map[string]any{"type": "thread.started", "thread_id": "stdin-eof"})
		fmtJSONLine(map[string]any{"type": "turn.completed", "usage": map[string]any{}})

	case "codex":
		fmtJSONLine(map[string]any{
			"type":      "thread.started",
			"thread_id": "codex-thread-456",
		})
		fmtJSONLine(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":   "item-reason",
				"type": "reasoning",
				"text": "analyzing diff",
			},
		})
		fmtJSONLine(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":                "item-cmd",
				"type":              "command_execution",
				"command":           "go test ./...",
				"aggregated_output": "PASS",
				"exit_code":         0,
			},
		})
		fmtJSONLine(map[string]any{
			"type": "item.completed",
			"item": map[string]any{
				"id":   "item-msg",
				"type": "agent_message",
				"text": "Codex reply args=" + strings.Join(args, " "),
			},
		})
		fmtJSONLine(map[string]any{
			"type": "turn.completed",
			"usage": map[string]any{
				"input_tokens":  210,
				"output_tokens": 88,
			},
		})

	case "zcode":
		fmtJSONLine(map[string]any{
			"type":       "assistant_message",
			"session_id": "zcode-cli-789",
			"model":      "glm-4.6",
			"text":       "ZCode CLI response args=" + strings.Join(args, " "),
		})
		fmtJSONLine(map[string]any{
			"type":       "result",
			"session_id": "zcode-cli-789",
			"result":     "ZCode CLI completed",
			"usage":      map[string]any{"input_tokens": 55, "output_tokens": 22},
			"cost_usd":   0.004,
		})

	case "hermes":
		fmtJSONLine(map[string]any{
			"type":       "thinking",
			"session_id": "hermes-101",
			"text":       "planning",
		})
		fmtJSONLine(map[string]any{
			"type":       "assistant_message",
			"session_id": "hermes-101",
			"model":      "hermes-pro",
			"text":       "Hermes reply args=" + strings.Join(args, " "),
		})
		fmtJSONLine(map[string]any{
			"type":       "result",
			"session_id": "hermes-101",
			"result":     "Hermes done",
			"usage":      map[string]any{"input_tokens": 70, "output_tokens": 30},
			"cost_usd":   0.005,
		})

	case "agy_env_check":
		var leaked []string
		for _, kv := range os.Environ() {
			k, _, _ := strings.Cut(kv, "=")
			uk := strings.ToUpper(k)
			if uk == "GEMINI_HOME" {
				continue // t3code contract explicitly sets isolated GEMINI_HOME
			}
			if strings.HasPrefix(uk, "GOOGLE_") || strings.HasPrefix(uk, "GEMINI_") || strings.HasPrefix(uk, "ANTIGRAVITY_") {
				leaked = append(leaked, k)
			}
		}
		dec := json.NewDecoder(os.Stdin)
		sid := "agy-native-1"
		for {
			var req map[string]any
			if dec.Decode(&req) != nil {
				return
			}
			method, _ := req["method"].(string)
			result := `{}`
			switch method {
			case "initialize":
				result = `{"protocolVersion":1,"agentInfo":{"name":"antigravity-acp","version":"1.5.27"},"agentCapabilities":{"sessionCapabilities":{"resume":{}}}}`
			case "session/new", "session/resume":
				if p, ok := req["params"].(map[string]any); ok {
					if s, ok := p["sessionId"].(string); ok && s != "" {
						sid = s
					}
				}
				result = `{"sessionId":"` + sid + `","models":{"currentModelId":"gemini-2.5-pro","availableModels":[{"modelId":"gemini-2.5-pro"}]},"modes":{"availableModes":[{"id":"default"},{"id":"auto"},{"id":"plan"}]}}`
			case "session/prompt":
				txt := "home=" + os.Getenv("HOME") + " gemini_home=" + os.Getenv("GEMINI_HOME") + " ssh=" + os.Getenv("SSH_CONNECTION") + " leaked=" + strings.Join(leaked, ",") + " args=" + strings.Join(args, " ")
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
	case "claude_permission":
		fmtJSONLine(map[string]any{
			"type":       "system",
			"subtype":    "init",
			"session_id": "claude-perm-1",
			"model":      "claude-sonnet-4-5",
		})
		fmtJSONLine(map[string]any{
			"type":       "permission_request",
			"request_id": "perm-req-1",
			"tool_name":  "Bash",
			"command":    "rm -rf /tmp/demo sk-proj-secret1234567890abcdef",
			"summary":    "Execute shell command",
			"risk_level": "high",
			"input":      map[string]any{"command": "echo ok"},
		})
		scanner := bufio.NewScanner(os.Stdin)
		decisionLine := "{}"
		for scanner.Scan() {
			line := scanner.Text()
			if strings.Contains(line, `"type":"approval_decision"`) {
				decisionLine = line
				break
			}
		}
		fmtJSONLine(map[string]any{
			"type": "assistant_message",
			"text": "decision=" + decisionLine,
		})
		fmtJSONLine(map[string]any{
			"type":       "result",
			"subtype":    "success",
			"session_id": "claude-perm-1",
			"result":     "done:" + decisionLine,
		})
	default:
		runAGYControlHelper(mode, args)
	}
	os.Exit(0)
}

func fmtJSONLine(v any) {
	b, _ := json.Marshal(v)
	os.Stdout.Write(append(b, '\n'))
}

func initTempGitRepo(t *testing.T) string {
	t.Helper()
	if _, err := exec.LookPath("git"); err != nil {
		t.Skip("git binary not available")
	}
	dir := filepath.Join(t.TempDir(), "sample-repo")
	if err := os.MkdirAll(dir, 0o755); err != nil {
		t.Fatal(err)
	}
	runGit := func(args ...string) {
		t.Helper()
		cmd := exec.Command("git", append([]string{"-C", dir}, args...)...)
		out, err := cmd.CombinedOutput()
		if err != nil {
			t.Fatalf("git %v failed: %v\n%s", args, err, string(out))
		}
	}
	runGit("init")
	runGit("config", "user.name", "AgentFleet Test")
	runGit("config", "user.email", "test@example.com")
	if err := os.WriteFile(filepath.Join(dir, "main.go"), []byte("package main\n\nfunc main() {}\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	runGit("add", "main.go")
	runGit("commit", "-m", "initial commit")
	return dir
}

func TestClaudeCodexHermesStartOrSendAndRedaction(t *testing.T) {
	repoDir := t.TempDir()
	cfg := &config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "proj-a", Path: repoDir}},
	}
	mgr := NewManager(cfg)

	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_CODEX_BIN", os.Args[0])
	t.Setenv("AGF_HERMES_BIN", os.Args[0])

	avail := mgr.AvailableEngines()
	if !avail[protocol.EngineClaudeCode] || !avail[protocol.EngineCodex] || !avail[protocol.EngineHermes] {
		t.Fatalf("expected claude, codex, hermes available, got %+v", avail)
	}

	// Claude test + redaction
	t.Setenv("AGF_TEST_MODE", "claude")
	var claudeEvents []protocol.TranscriptEvent
	var claudeTurn protocol.TurnDiffPayload
	res, err := mgr.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-c1",
		NativeID:  "prev-claude",
		Engine:    protocol.EngineClaudeCode,
		Project:   "proj-a",
		Prompt:    "fix bug",
	}, func(ev protocol.TranscriptEvent) {
		claudeEvents = append(claudeEvents, ev)
	}, func(td protocol.TurnDiffPayload) {
		claudeTurn = td
	})
	if err != nil {
		t.Fatalf("claude RunTurn failed: %v", err)
	}
	if res.NativeID != "claude-native-123" || res.TokensIn != 120 || res.TokensOut != 45 || res.CostUSD != 0.015 {
		t.Fatalf("unexpected claude RunResult: %+v", res)
	}
	if strings.Contains(res.Summary, "sk-ant-api03-secretvalue1234567890") {
		t.Fatalf("secret leaked in claude Summary: %s", res.Summary)
	}
	if !strings.Contains(claudeTurn.Summary, "[REDACTED]") {
		t.Fatalf("expected [REDACTED] in turn summary, got %q", claudeTurn.Summary)
	}
	if len(claudeEvents) < 5 {
		t.Fatalf("expected >=5 claude events, got %d", len(claudeEvents))
	}
	for _, ev := range claudeEvents {
		if strings.Contains(string(ev.Payload), "sk-ant-api03-secretvalue1234567890") {
			t.Fatalf("secret leaked in event payload: %s", string(ev.Payload))
		}
	}

	// Codex resume test
	t.Setenv("AGF_TEST_MODE", "codex")
	var codexEvents []protocol.TranscriptEvent
	res, err = mgr.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-x1",
		NativeID:  "thread-prev",
		Engine:    protocol.EngineCodex,
		Project:   "proj-a",
		Prompt:    "run tests",
	}, func(ev protocol.TranscriptEvent) {
		codexEvents = append(codexEvents, ev)
	}, nil)
	if err != nil {
		t.Fatalf("codex RunTurn failed: %v", err)
	}
	if res.NativeID != "codex-thread-456" || res.TokensIn != 210 || res.TokensOut != 88 {
		t.Fatalf("unexpected codex RunResult: %+v", res)
	}
	if !strings.Contains(res.Summary, "exec resume thread-prev --json") {
		t.Fatalf("expected codex resume args in summary, got %q", res.Summary)
	}

	// Hermes test
	t.Setenv("AGF_TEST_MODE", "hermes")
	res, err = mgr.RunTurn(context.Background(), RunOptions{
		SessionID: "sess-h1",
		Engine:    protocol.EngineHermes,
		Project:   "proj-a",
		Prompt:    "hello hermes",
	}, nil, nil)
	if err != nil {
		t.Fatalf("hermes RunTurn failed: %v", err)
	}
	if res.NativeID != "hermes-101" || res.Model != "hermes-pro" || res.CostUSD != 0.005 {
		t.Fatalf("unexpected hermes RunResult: %+v", res)
	}
}

func TestManagerAllowlistConcurrencyStopAndApprove(t *testing.T) {
	repoDir := t.TempDir()
	cfg := &config.NodeConfig{
		Projects:            []config.ProjectConfig{{Name: "allowed-proj", Path: repoDir}},
		MaxParallelSessions: 2,
	}
	mgr := NewManager(cfg)

	// Allowlist rejections
	_, err := mgr.RunTurn(context.Background(), RunOptions{
		Engine:  protocol.EngineClaudeCode,
		Project: "unknown-proj",
		Prompt:  "hi",
	}, nil, nil)
	if !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("expected ErrProjectNotAllowed for unknown project, got %v", err)
	}
	_, err = mgr.RunTurn(context.Background(), RunOptions{
		Engine:  protocol.EngineClaudeCode,
		WorkDir: t.TempDir(),
		Prompt:  "hi",
	}, nil, nil)
	if !errors.Is(err, config.ErrProjectNotAllowed) {
		t.Fatalf("expected ErrProjectNotAllowed for unallowlisted workdir, got %v", err)
	}

	// Concurrency semaphore + per-session mutex
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_CLAUDE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "claude")

	var wg sync.WaitGroup
	for i := 0; i < 4; i++ {
		wg.Add(1)
		go func(idx int) {
			defer wg.Done()
			_, rerr := mgr.RunTurn(context.Background(), RunOptions{
				SessionID: "sess-same",
				Engine:    protocol.EngineClaudeCode,
				Project:   "allowed-proj",
				Prompt:    "concurrent",
			}, nil, nil)
			if rerr != nil {
				t.Errorf("concurrent RunTurn %d failed: %v", idx, rerr)
			}
		}(i)
	}
	wg.Wait()

	// StopSession test
	t.Setenv("AGF_TEST_MODE", "slow")
	var turnStatus atomic.Value
	doneCh := make(chan error, 1)
	go func() {
		_, rerr := mgr.RunTurn(context.Background(), RunOptions{
			SessionID: "sess-slow",
			Engine:    protocol.EngineClaudeCode,
			Project:   "allowed-proj",
			Prompt:    "wait",
		}, nil, func(td protocol.TurnDiffPayload) {
			turnStatus.Store(td.Status)
		})
		doneCh <- rerr
	}()

	deadline := time.Now().Add(3 * time.Second)
	stopped := false
	for time.Now().Before(deadline) {
		if mgr.StopSession("sess-slow") {
			stopped = true
			break
		}
		time.Sleep(20 * time.Millisecond)
	}
	if !stopped {
		t.Fatal("expected StopSession to cancel active slow session")
	}
	if mgr.StopSession("nonexistent") {
		t.Fatal("expected StopSession on nonexistent session to return false")
	}
	if rerr := <-doneCh; rerr == nil {
		t.Fatal("expected cancelled slow session to return error")
	}
	if st, _ := turnStatus.Load().(string); st != "cancelled" {
		t.Fatalf("expected turn status cancelled, got %q", st)
	}

	// ApproveSession test
	if err := mgr.ApproveSession(context.Background(), protocol.ApprovalDecisionArgs{
		SessionID: "missing",
		RequestID: "req-1",
		Approved:  true,
	}); err == nil {
		t.Fatal("expected error for missing pending approval")
	}

	ch, cleanup := mgr.RegisterPendingApproval("sess-app", "req-42")
	defer cleanup()
	if err := mgr.ApproveSession(context.Background(), protocol.ApprovalDecisionArgs{
		SessionID: "sess-app",
		RequestID: "req-42",
		Approved:  true,
		Reason:    "looks safe",
	}); err != nil {
		t.Fatalf("ApproveSession failed: %v", err)
	}
	got := <-ch
	if !got.Approved || got.Reason != "looks safe" {
		t.Fatalf("unexpected approval decision: %+v", got)
	}
}

func TestWorktreeAndCaptureTurnDiff(t *testing.T) {
	repoDir := initTempGitRepo(t)
	wtRoot := filepath.Join(t.TempDir(), "worktrees")
	t.Setenv("AGF_WORKTREES_DIR", wtRoot)

	ctx := context.Background()
	wt1, err := EnsureWorktree(ctx, repoDir, "session-abc-123456")
	if err != nil {
		t.Fatalf("EnsureWorktree failed: %v", err)
	}
	if !isSubpathOrEqual(wtRoot, wt1) {
		t.Fatalf("expected worktree %q inside %q", wt1, wtRoot)
	}

	// Idempotent reuse
	wt2, err := EnsureWorktree(ctx, repoDir, "session-abc-123456")
	if err != nil || wt2 != wt1 {
		t.Fatalf("expected idempotent worktree %q, got %q (err=%v)", wt1, wt2, err)
	}

	// Verify repoDir itself stays clean
	statusOut, err := gitOutput(ctx, repoDir, "status", "--porcelain")
	if err != nil || strings.TrimSpace(statusOut) != "" {
		t.Fatalf("expected original repoDir to remain clean, got %q (err=%v)", statusOut, err)
	}

	// Modify tracked file + add untracked file with secret inside worktree
	if err := os.WriteFile(filepath.Join(wt1, "main.go"), []byte("package main\n\nfunc main() { println(\"hi\") }\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(wt1, "secret.txt"), []byte("API_KEY=ghp_1234567890abcdefghijklmnop\n"), 0o644); err != nil {
		t.Fatal(err)
	}

	files, patch, summary := CaptureTurnDiff(ctx, wt1)
	if len(files) != 2 {
		t.Fatalf("expected 2 changed files (1 modified, 1 untracked), got %+v", files)
	}
	if strings.Contains(patch, "ghp_1234567890abcdefghijklmnop") {
		t.Fatalf("secret leaked in diff patch: %s", patch)
	}
	if !strings.Contains(patch, "[REDACTED]") {
		t.Fatalf("expected [REDACTED] in diff patch: %s", patch)
	}
	if summary == "" {
		t.Fatal("expected non-empty diff summary")
	}

	// Verify 256 KiB cap
	huge := strings.Repeat("a", 300*1024) + "\n"
	if err := os.WriteFile(filepath.Join(wt1, "main.go"), []byte(huge), 0o644); err != nil {
		t.Fatal(err)
	}
	_, cappedPatch, _ := CaptureTurnDiff(ctx, wt1)
	if len(cappedPatch) > MaxDiffPatchBytes {
		t.Fatalf("expected diff patch <= %d bytes, got %d", MaxDiffPatchBytes, len(cappedPatch))
	}
}

func TestZCodeDesktopBridgeAndCLIFallback(t *testing.T) {
	const testToken = "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"
	var receiptPolls atomic.Int32

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("Authorization") != "Bearer "+testToken {
			http.Error(w, `{"error":"unauthorized"}`, http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		switch r.URL.Path {
		case "/health":
			_, _ = w.Write([]byte(`{"ok":true,"status":"healthy"}`))
		case "/sessions":
			_, _ = w.Write([]byte(`{"sessions":[{"sessionId":"zcode-desk-1","title":"Desktop Session","cwd":"/proj/z","status":"idle","updatedAt":"2026-12-07T08:00:00Z"}]}`))
		case "/send":
			_, _ = w.Write([]byte(`{"status":"accepted","delivery":"queued","operation":{"commandId":"cmd-z1"}}`))
		case "/receipts/cmd-z1":
			if receiptPolls.Add(1) == 1 {
				_, _ = w.Write([]byte(`{"status":"queued"}`))
				return
			}
			_, _ = w.Write([]byte(`{"status":"completed"}`))
		case "/messages":
			cursor := r.URL.Query().Get("cursor")
			if cursor == "" {
				_, _ = w.Write([]byte(`{"messages":[{"role":"user","text":"hi desktop"},{"role":"assistant","text":"reply 1"}],"nextCursor":"c2"}`))
				return
			}
			_, _ = w.Write([]byte(`{"messages":[{"role":"assistant","text":"final desktop reply"}],"nextCursor":""}`))
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	bridgeFile := filepath.Join(t.TempDir(), "bridge.json")
	bridgeBytes, _ := json.Marshal(map[string]any{
		"active":   true,
		"protocol": 1,
		"url":      srv.URL,
		"token":    testToken,
	})
	if err := os.WriteFile(bridgeFile, bridgeBytes, 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", bridgeFile)

	adapter := NewZCodeAdapter()
	if !adapter.Available() {
		t.Fatal("expected ZCodeAdapter to report available when desktop bridge is healthy")
	}

	discovered, err := adapter.DiscoverSessions(context.Background(), nil)
	if err != nil || len(discovered) != 1 || discovered[0].NativeID != "zcode-desk-1" {
		t.Fatalf("unexpected ZCode desktop sessions: %+v (err=%v)", discovered, err)
	}

	var events []protocol.TranscriptEvent
	res, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID: "sess-zd",
		NativeID:  "zcode-desk-1",
		Prompt:    "ping desktop",
		CommandID: "cmd-z1",
	}, func(ev protocol.TranscriptEvent) {
		events = append(events, ev)
	})
	if err != nil {
		t.Fatalf("ZCode desktop StartOrSend failed: %v", err)
	}
	if res.Summary != "final desktop reply" {
		t.Fatalf("expected final desktop reply, got %q", res.Summary)
	}
	if len(events) < 2 {
		t.Fatalf("expected desktop bridge events, got %d", len(events))
	}

	// The bridge has no reverse-cursor contract, so cursor-mode history must not
	// walk every forward page and pretend its result is a complete tail.
	hist, err := adapter.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID: "sess-zd",
		NativeID:  "zcode-desk-1",
		Engine:    protocol.EngineZCode,
		Limit:     2,
	}, "")
	if err != nil || len(hist.Events) != 0 || hist.HistoryQuality != "partial" || hist.NextSourceCursor != "" {
		t.Fatalf("unexpected ZCode bridge history page: %+v (err=%v)", hist, err)
	}

	// CLI fallback when bridge file is missing
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "missing-bridge.json"))
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_ZCODE_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "zcode")

	res, err = adapter.StartOrSend(context.Background(), RunOptions{
		SessionID: "sess-zc",
		Prompt:    "hello cli",
	}, nil)
	if err != nil {
		t.Fatalf("ZCode CLI fallback failed: %v", err)
	}
	if res.NativeID != "zcode-cli-789" {
		t.Fatalf("expected zcode-cli-789, got %+v", res)
	}
}

func TestAGYSlotEnvListSlotsAndSQLiteProtobuf(t *testing.T) {
	slotsRoot := filepath.Join(t.TempDir(), "agy-slots")
	t.Setenv("AGF_AGY_SLOTS_DIR", slotsRoot)
	t.Setenv("GOOGLE_API_KEY", "should-be-stripped")
	t.Setenv("GEMINI_API_KEY", "should-be-stripped")
	t.Setenv("ANTIGRAVITY_TOKEN", "should-be-stripped")

	if _, _, err := BuildAGYSlotEnv(0); err == nil {
		t.Fatal("expected slot 0 to return error")
	}
	if _, _, err := BuildAGYSlotEnv(11); err == nil {
		t.Fatal("expected slot 11 to return error")
	}

	env, homeDir, err := BuildAGYSlotEnv(3)
	if err != nil {
		t.Fatalf("BuildAGYSlotEnv(3) failed: %v", err)
	}
	envMap := make(map[string]string)
	for _, kv := range env {
		k, v, _ := strings.Cut(kv, "=")
		envMap[k] = v
	}
	for _, stripped := range []string{"GOOGLE_API_KEY", "GEMINI_API_KEY", "ANTIGRAVITY_TOKEN"} {
		if _, exists := envMap[stripped]; exists {
			t.Fatalf("expected %s to be stripped from AGY env", stripped)
		}
	}
	if envMap["HOME"] != homeDir || envMap["USERPROFILE"] != homeDir {
		t.Fatalf("expected isolated HOME/USERPROFILE=%q, got HOME=%q USERPROFILE=%q", homeDir, envMap["HOME"], envMap["USERPROFILE"])
	}

	// Mark slot 3 logged in via google_accounts.json
	if err := os.MkdirAll(filepath.Join(homeDir, ".gemini"), 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(homeDir, ".gemini", "google_accounts.json"), []byte(`{"active":"alice@example.com"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	slots := ListAGYSlots()
	if len(slots) != 11 {
		t.Fatalf("expected 11 AGY slots (0..10), got %d", len(slots))
	}
	if slots[0].Slot != 0 {
		t.Fatalf("expected first slot to be 0, got %+v", slots[0])
	}
	if !slots[3].LoggedIn || slots[3].AccountHint != "alice@example.com" {
		t.Fatalf("expected slot 3 logged in as alice@example.com, got %+v", slots[3])
	}

	// Verify AGY StartOrSend executes via persistent t3code ACP with scrubbed env and canonical flags.
	t.Setenv("GO_WANT_HELPER_PROCESS", "1")
	t.Setenv("AGF_AGY_BIN", os.Args[0])
	t.Setenv("AGF_TEST_MODE", "agy_env_check")
	adapter := NewAGYAdapter()
	defer adapter.Close()
	var agyEvents []protocol.TranscriptEvent
	res, err := adapter.StartOrSend(context.Background(), RunOptions{
		SessionID:   "sess-agy",
		NativeID:    "agy-prev",
		AccountSlot: 3,
		Model:       "gemini-2.5-pro",
		Effort:      "high",
		Mode:        "code",
		Prompt:      "inspect",
	}, func(ev protocol.TranscriptEvent) {
		agyEvents = append(agyEvents, ev)
	})
	if err != nil {
		t.Fatalf("AGY StartOrSend failed: %v", err)
	}
	if len(agyEvents) == 0 {
		t.Fatal("expected AGY events")
	}
	if !strings.Contains(res.Summary, "leaked= args=acp --gemini-dir ") {
		t.Fatalf("unexpected leaked env vars or ACP args in AGY summary: %s", res.Summary)
	}
	if !strings.Contains(res.Summary, "--app-data-dir antigravity-acp") || !strings.Contains(res.Summary, "ssh=") {
		t.Fatalf("expected t3code --app-data-dir and SSH_CONNECTION in AGY summary, got %s", res.Summary)
	}
	if res.NativeID != "agy-prev" {
		t.Fatalf("expected exact resumed NativeID agy-prev, got %+v", res)
	}

	// Build temporary AGY native SQLite fixture with bounded protobuf varints
	nativeHome := filepath.Join(t.TempDir(), "agy-native")
	t.Setenv("AGF_AGY_NATIVE_HOME", nativeHome)
	convDir := filepath.Join(nativeHome, "conversations")
	if err := os.MkdirAll(convDir, 0o755); err != nil {
		t.Fatal(err)
	}
	convID := uuid.NewString()
	dbPath := filepath.Join(convDir, convID+".db")
	createAGYSQLiteFixture(t, dbPath, filepath.Join(nativeHome, "conversation_summaries.db"), convID)

	entries, err := adapter.DiscoverSessions(context.Background(), nil)
	if err != nil || len(entries) != 1 {
		t.Fatalf("expected 1 discovered AGY SQLite session, got %+v (err=%v)", entries, err)
	}
	if entries[0].NativeID != convID || entries[0].Title != "AGY SQLite Title" {
		t.Fatalf("unexpected AGY entry: %+v", entries[0])
	}

	hist, err := adapter.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID: "sess-agy-db",
		NativeID:  convID,
		Engine:    protocol.EngineAGY,
		Limit:     10,
	}, "")
	if err != nil {
		t.Fatalf("AGY ReadHistory SQLite failed: %v", err)
	}
	if len(hist.Events) < 4 {
		t.Fatalf("expected >=4 projected AGY events, got %d", len(hist.Events))
	}
	for _, ev := range hist.Events {
		if strings.Contains(string(ev.Payload), "ghp_secretAGYtoken1234567890abcd") {
			t.Fatalf("secret leaked in AGY SQLite history: %s", string(ev.Payload))
		}
	}
}

func TestClaudeCodexHermesHistoryPaginationAndSyncerFingerprint(t *testing.T) {
	repoDir := t.TempDir()
	claudeHome := t.TempDir()
	codexHome := t.TempDir()
	hermesHome := t.TempDir()
	t.Setenv("AGF_CLAUDE_HOME", claudeHome)
	t.Setenv("AGF_CODEX_HOME", codexHome)
	t.Setenv("AGF_HERMES_HOME", hermesHome)
	t.Setenv("AGF_AGY_NATIVE_HOME", t.TempDir())
	t.Setenv("AGF_AGY_SLOTS_DIR", t.TempDir())
	t.Setenv("AGF_ZCODE_HOME", t.TempDir())
	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(t.TempDir(), "no-bridge.json"))

	// Claude JSONL fixture (5 events)
	claudeProjDir := filepath.Join(claudeHome, "projects", "demo")
	if err := os.MkdirAll(claudeProjDir, 0o755); err != nil {
		t.Fatal(err)
	}
	claudeLines := strings.Join([]string{
		mustJSONLine(map[string]any{"sessionId": "cl-1", "cwd": repoDir, "timestamp": "2026-12-07T08:00:01Z", "type": "user", "message": map[string]any{"role": "user", "content": "q1"}}),
		mustJSONLine(map[string]any{"sessionId": "cl-1", "cwd": repoDir, "timestamp": "2026-12-07T08:00:02Z", "type": "assistant", "message": map[string]any{"role": "assistant", "content": "a1"}}),
		mustJSONLine(map[string]any{"sessionId": "cl-1", "cwd": repoDir, "timestamp": "2026-12-07T08:00:03Z", "type": "user", "message": map[string]any{"role": "user", "content": "q2"}}),
		mustJSONLine(map[string]any{"sessionId": "cl-1", "cwd": repoDir, "timestamp": "2026-12-07T08:00:04Z", "type": "assistant", "message": map[string]any{"role": "assistant", "content": "a2 with Bearer superSecretBearer123"}}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(claudeProjDir, "cl-1.jsonl"), []byte(claudeLines), 0o644); err != nil {
		t.Fatal(err)
	}

	// Codex JSONL fixture
	codexSessDir := filepath.Join(codexHome, "sessions", "2026")
	if err := os.MkdirAll(codexSessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	codexLines := strings.Join([]string{
		mustJSONLine(map[string]any{"timestamp": "2026-12-07T08:01:00Z", "type": "session_meta", "payload": map[string]any{"id": "cx-1", "cwd": repoDir}}),
		mustJSONLine(map[string]any{"timestamp": "2026-12-07T08:01:01Z", "type": "event_msg", "payload": map[string]any{"type": "user_message", "message": "codex task"}}),
		mustJSONLine(map[string]any{"timestamp": "2026-12-07T08:01:02Z", "type": "event_msg", "payload": map[string]any{"type": "agent_message", "message": "codex done"}}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(codexSessDir, "rollout-cx-1.jsonl"), []byte(codexLines), 0o644); err != nil {
		t.Fatal(err)
	}

	// Hermes JSONL fixture
	hermesSessDir := filepath.Join(hermesHome, "sessions")
	if err := os.MkdirAll(hermesSessDir, 0o755); err != nil {
		t.Fatal(err)
	}
	hermesLines := strings.Join([]string{
		mustJSONLine(map[string]any{"session_id": "hm-1", "cwd": repoDir, "timestamp": "2026-12-07T08:02:00Z", "kind": "user_message", "text": "hermes q"}),
		mustJSONLine(map[string]any{"session_id": "hm-1", "cwd": repoDir, "timestamp": "2026-12-07T08:02:01Z", "kind": "assistant_message", "text": "hermes a"}),
	}, "\n") + "\n"
	if err := os.WriteFile(filepath.Join(hermesSessDir, "hm-1.jsonl"), []byte(hermesLines), 0o644); err != nil {
		t.Fatal(err)
	}

	mgr := NewManager(&config.NodeConfig{
		Projects: []config.ProjectConfig{{Name: "my-proj", Path: repoDir}},
	})

	// Pagination test on Claude
	page1, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID: "s1",
		NativeID:  "cl-1",
		Engine:    protocol.EngineClaudeCode,
		Limit:     2,
	})
	if err != nil || len(page1.Events) != 2 || !page1.HasMore {
		t.Fatalf("unexpected page1: %+v (err=%v)", page1, err)
	}
	if strings.Contains(string(page1.Events[1].Payload), "superSecretBearer123") {
		t.Fatalf("bearer token leaked in history: %s", string(page1.Events[1].Payload))
	}
	page2, err := mgr.ReadHistory(context.Background(), protocol.ReadHistoryRequest{
		SessionID:          "s1",
		NativeID:           "cl-1",
		Engine:             protocol.EngineClaudeCode,
		SourceBeforeCursor: page1.NextSourceCursor,
		Limit:              2,
	})
	if err != nil || len(page2.Events) != 2 || page2.HasMore {
		t.Fatalf("unexpected page2: %+v (err=%v)", page2, err)
	}

	// Syncer fingerprinting test
	var emitted []protocol.SessionSyncPayload
	syncer := NewSyncer(mgr, "node-1", func(p protocol.SessionSyncPayload) {
		emitted = append(emitted, p)
	})
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected initial SyncOnce to emit")
	}
	if syncer.SyncOnce(context.Background()) {
		t.Fatal("expected second unchanged SyncOnce to suppress redundant emit")
	}
	if len(emitted) != 1 || len(emitted[0].Sessions) != 3 {
		t.Fatalf("expected 1 emitted payload with 3 sessions, got %+v", emitted)
	}

	// Mutate Claude JSONL -> SyncOnce must detect change and emit again
	if err := os.WriteFile(filepath.Join(claudeProjDir, "cl-1.jsonl"), []byte(claudeLines+mustJSONLine(map[string]any{"sessionId": "cl-1", "cwd": repoDir, "timestamp": "2026-12-07T08:05:00Z", "type": "assistant", "message": map[string]any{"role": "assistant", "content": "a3"}})+"\n"), 0o644); err != nil {
		t.Fatal(err)
	}
	if !syncer.SyncOnce(context.Background()) {
		t.Fatal("expected SyncOnce after file update to emit")
	}
	if len(emitted) != 2 {
		t.Fatalf("expected 2 emitted payloads, got %d", len(emitted))
	}
}

func mustJSONLine(v any) string {
	b, _ := json.Marshal(v)
	return string(b)
}

// --- Protobuf test fixture encoders for AGY SQLite ---

func pbVarintField(num uint64, val uint64) []byte {
	var buf [binary.MaxVarintLen64 * 2]byte
	n := binary.PutUvarint(buf[:], (num<<3)|0)
	n += binary.PutUvarint(buf[n:], val)
	return buf[:n]
}

func pbBytesField(num uint64, data []byte) []byte {
	var buf [binary.MaxVarintLen64 * 2]byte
	n := binary.PutUvarint(buf[:], (num<<3)|2)
	n += binary.PutUvarint(buf[n:], uint64(len(data)))
	out := make([]byte, 0, n+len(data))
	out = append(out, buf[:n]...)
	out = append(out, data...)
	return out
}

func pbJoin(parts ...[]byte) []byte {
	var out []byte
	for _, p := range parts {
		out = append(out, p...)
	}
	return out
}

func createAGYSQLiteFixture(t *testing.T, dbPath, sumPath, convID string) {
	t.Helper()

	sumDB, err := sql.Open("sqlite", sumPath)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := sumDB.Exec(`CREATE TABLE conversation_summaries (conversation_id TEXT PRIMARY KEY, title TEXT, preview TEXT);`); err != nil {
		sumDB.Close()
		t.Fatal(err)
	}
	if _, err := sumDB.Exec(`INSERT INTO conversation_summaries (conversation_id, title, preview) VALUES (?, ?, ?)`, convID, "AGY SQLite Title", "preview"); err != nil {
		sumDB.Close()
		t.Fatal(err)
	}
	sumDB.Close()

	db, err := sql.Open("sqlite", dbPath)
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()

	_, err = db.Exec(`
		CREATE TABLE trajectory_meta (cascade_id TEXT PRIMARY KEY);
		CREATE TABLE steps (
			idx INTEGER PRIMARY KEY,
			step_type INTEGER NOT NULL,
			status INTEGER NOT NULL,
			step_payload BLOB NOT NULL,
			metadata BLOB NOT NULL,
			step_format INTEGER NOT NULL
		);
	`)
	if err != nil {
		t.Fatal(err)
	}
	if _, err := db.Exec(`INSERT INTO trajectory_meta (cascade_id) VALUES (?)`, convID); err != nil {
		t.Fatal(err)
	}

	tsMeta := pbBytesField(1, pbJoin(pbVarintField(1, 1796630400), pbVarintField(2, 0)))

	// idx 0: kind 14 (user_message), status 3 (terminal)
	step0 := pbJoin(
		pbVarintField(1, 14),
		pbVarintField(4, 3),
		pbBytesField(19, pbBytesField(2, []byte("hello agy sqlite"))),
	)
	// idx 1: kind 21 (run_command), status 3
	step1 := pbJoin(
		pbVarintField(1, 21),
		pbVarintField(4, 3),
		pbBytesField(28, pbBytesField(26, pbBytesField(1, []byte("command ok")))),
	)
	meta1 := pbJoin(
		tsMeta,
		pbBytesField(4, pbJoin(pbBytesField(2, []byte("run_command")), pbBytesField(3, []byte(`{"cmd":"ls"}`)))),
	)
	// idx 2: kind 15 (assistant_message), status 3 with fake secret
	step2 := pbJoin(
		pbVarintField(1, 15),
		pbVarintField(4, 3),
		pbBytesField(20, pbBytesField(8, []byte("done with token ghp_secretAGYtoken1234567890abcd"))),
	)

	for _, row := range []struct {
		idx      int
		stepType int
		status   int
		payload  []byte
		meta     []byte
	}{
		{0, 14, 3, step0, tsMeta},
		{1, 21, 3, step1, meta1},
		{2, 15, 3, step2, tsMeta},
	} {
		if _, err := db.Exec(
			`INSERT INTO steps (idx, step_type, status, step_payload, metadata, step_format) VALUES (?, ?, ?, ?, ?, 0)`,
			row.idx, row.stepType, row.status, row.payload, row.meta,
		); err != nil {
			t.Fatal(err)
		}
	}
}
