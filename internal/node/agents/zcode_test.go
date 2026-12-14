package agents

import (
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"runtime"
	"strings"
	"testing"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

func buildZCodeMockCLI(t *testing.T) string {
	t.Helper()
	srcDir := t.TempDir()
	mod := "module zcodemockcli\n\ngo 1.21\n"
	if err := os.WriteFile(filepath.Join(srcDir, "go.mod"), []byte(mod), 0o600); err != nil {
		t.Fatal(err)
	}

	src := `package main

import (
	"encoding/json"
	"fmt"
	"os"
	"strings"
)

func main() {
	if argsOut := os.Getenv("AGF_ZCODE_ARGS_OUT"); argsOut != "" {
		raw, _ := json.Marshal(os.Args[1:])
		if err := os.WriteFile(argsOut, raw, 0o600); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
	}
	if fixturePath := os.Getenv("AGF_ZCODE_FIXTURE_FILE"); fixturePath != "" {
		data, err := os.ReadFile(fixturePath)
		if err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(2)
		}
		_, _ = os.Stdout.Write(data)
		if len(data) > 0 && data[len(data)-1] != '\n' {
			_, _ = os.Stdout.Write([]byte{'\n'})
		}
	}
	if exitCode := strings.TrimSpace(os.Getenv("AGF_ZCODE_EXIT_CODE")); exitCode != "" && exitCode != "0" {
		if stderrMsg := os.Getenv("AGF_ZCODE_STDERR"); stderrMsg != "" {
			fmt.Fprintln(os.Stderr, stderrMsg)
		}
		os.Exit(1)
	}
}
`
	if err := os.WriteFile(filepath.Join(srcDir, "main.go"), []byte(src), 0o600); err != nil {
		t.Fatal(err)
	}

	binName := "zcode-mock"
	if runtime.GOOS == "windows" {
		binName += ".exe"
	}
	binPath := filepath.Join(t.TempDir(), binName)
	cmd := exec.Command("go", "build", "-o", binPath, ".")
	cmd.Dir = srcDir
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("build zcode mock cli: %v\n%s", err, string(out))
	}
	return binPath
}

func runZCodeFixture(
	t *testing.T,
	mockBin string,
	opts RunOptions,
	lines []string,
	exitCode string,
) (RunResult, []protocol.TranscriptEvent, []string, error) {
	t.Helper()
	tmpDir := t.TempDir()
	fixturePath := filepath.Join(tmpDir, "fixture.ndjson")
	argsPath := filepath.Join(tmpDir, "args.json")

	content := strings.Join(lines, "\n") + "\n"
	if err := os.WriteFile(fixturePath, []byte(content), 0o600); err != nil {
		t.Fatal(err)
	}

	t.Setenv("AGF_ZCODE_BRIDGE_FILE", filepath.Join(tmpDir, "missing-bridge.json"))
	t.Setenv("AGF_ZCODE_BIN", mockBin)
	t.Setenv("AGF_ZCODE_FIXTURE_FILE", fixturePath)
	t.Setenv("AGF_ZCODE_ARGS_OUT", argsPath)
	t.Setenv("AGF_ZCODE_EXIT_CODE", exitCode)
	t.Setenv("AGF_ZCODE_STDERR", "")

	var events []protocol.TranscriptEvent
	res, err := NewZCodeAdapter().StartOrSend(context.Background(), opts, func(ev protocol.TranscriptEvent) {
		events = append(events, ev)
	})

	var recordedArgs []string
	if rawArgs, rerr := os.ReadFile(argsPath); rerr == nil {
		if uerr := json.Unmarshal(rawArgs, &recordedArgs); uerr != nil {
			t.Fatalf("decode recorded args: %v", uerr)
		}
	}
	return res, events, recordedArgs, err
}

func mustZCodeLine(t *testing.T, v any) string {
	t.Helper()
	b, err := json.Marshal(v)
	if err != nil {
		t.Fatalf("marshal fixture line: %v", err)
	}
	return string(b)
}

func decodePayloadMap(t *testing.T, ev protocol.TranscriptEvent) map[string]any {
	t.Helper()
	var m map[string]any
	if err := json.Unmarshal(ev.Payload, &m); err != nil {
		t.Fatalf("unmarshal payload for %q: %v (%s)", ev.Kind, err, string(ev.Payload))
	}
	return m
}

func TestMapZCodeModeAndBuildArgs(t *testing.T) {
	modeCases := []struct {
		in   string
		want string
	}{
		{"full-access", "yolo"},
		{"full_access", "yolo"},
		{"yolo", "yolo"},
		{"YOLO", "yolo"},
		{"build", "build"},
		{"edit", "edit"},
		{"plan", "plan"},
		{"confirm", "guarded"},
		{"ask", "guarded"},
		{"guarded", "guarded"},
		{"  Ask  ", "guarded"},
		{"", ""},
		{"unknown-mode", ""},
	}
	for _, tc := range modeCases {
		if got := mapZCodeMode(tc.in); got != tc.want {
			t.Fatalf("mapZCodeMode(%q) = %q, want %q", tc.in, got, tc.want)
		}
	}

	mockBin := buildZCodeMockCLI(t)
	workDir := t.TempDir()

	for _, tc := range []struct {
		name     string
		opts     RunOptions
		wantArgs []string
	}{
		{
			name: "full_options_omits_model",
			opts: RunOptions{
				SessionID: "sess-z-1",
				NativeID:  "zcode-sess-abc",
				WorkDir:   workDir,
				Mode:      "full-access",
				Model:     "glm-5-should-not-be-passed",
				Prompt:    "inspect repo",
			},
			wantArgs: []string{
				"--output-format", "stream-json",
				"--cwd", workDir,
				"--mode", "yolo",
				"--resume", "zcode-sess-abc",
				"-p", "inspect repo",
			},
		},
		{
			name: "confirm_maps_to_guarded_without_resume",
			opts: RunOptions{
				SessionID: "sess-z-2",
				WorkDir:   workDir,
				Mode:      "confirm",
				Model:     "ignored-model",
				Prompt:    "check tests",
			},
			wantArgs: []string{
				"--output-format", "stream-json",
				"--cwd", workDir,
				"--mode", "guarded",
				"-p", "check tests",
			},
		},
		{
			name: "plan_and_minimal_options",
			opts: RunOptions{
				SessionID: "sess-z-3",
				Mode:      "plan",
				Prompt:    "make plan",
			},
			wantArgs: []string{
				"--output-format", "stream-json",
				"--mode", "plan",
				"-p", "make plan",
			},
		},
		{
			name: "empty_and_unknown_mode_omits_mode_flag",
			opts: RunOptions{
				SessionID: "sess-z-4",
				Mode:      "unsupported",
				Prompt:    "hello",
			},
			wantArgs: []string{
				"--output-format", "stream-json",
				"-p", "hello",
			},
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			lines := []string{
				mustZCodeLine(t, map[string]any{
					"type":      "result",
					"sessionId": "zcode-sess-out",
					"turnId":    "turn-out-1",
					"response":  "ok",
				}),
			}
			_, _, gotArgs, err := runZCodeFixture(t, mockBin, tc.opts, lines, "")
			if err != nil {
				t.Fatalf("StartOrSend failed: %v", err)
			}
			if !reflect.DeepEqual(gotArgs, tc.wantArgs) {
				t.Fatalf("CLI args = %#v, want %#v", gotArgs, tc.wantArgs)
			}
			for _, a := range gotArgs {
				if a == "--model" || a == "--json" {
					t.Fatalf("forbidden flag %q passed to zcode: %#v", a, gotArgs)
				}
			}
		})
	}
}

func TestZCodeStreamJSONParsing(t *testing.T) {
	mockBin := buildZCodeMockCLI(t)
	workDir := t.TempDir()

	t.Run("full_streamed_turn_no_duplicate_message_or_usage", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-1",
				"seq":       1,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:00Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "session.updated",
				"payload": map[string]any{
					"hookEventName": "SessionStart",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-2",
				"seq":       2,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:01Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "turn.started",
				"payload": map[string]any{
					"intent": map[string]any{
						"modelSelection": map[string]any{
							"modelId": "zai/glm-4.7",
						},
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-3",
				"seq":       3,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:02Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "session.updated",
				"payload": map[string]any{
					"type":    "model_request_started",
					"modelId": "zai/glm-4.7-secondary",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-4",
				"seq":       4,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:03Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "start",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-5",
				"seq":       5,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:04Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "reasoning_delta",
					"delta":              "checking files",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-6",
				"seq":       6,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:05Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "tool.updated",
				"payload": map[string]any{
					"kind":       "scheduled",
					"toolCallId": "tc-1",
					"toolName":   "bash",
					"arguments":  map[string]any{"command": "go test ./..."},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-7",
				"seq":       7,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:06Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "tool.updated",
				"payload": map[string]any{
					"kind":       "progress",
					"toolCallId": "tc-1",
					"toolName":   "bash",
					"status":     "Running",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-8",
				"seq":       8,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:07Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "tool.updated",
				"payload": map[string]any{
					"kind":       "result",
					"toolCallId": "tc-1",
					"toolName":   "bash",
					"output":     "ok",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-9",
				"seq":       9,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:08Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "tool.updated",
				"payload": map[string]any{
					"kind":       "error",
					"toolCallId": "tc-2",
					"toolName":   "read_file",
					"error":      "file not found",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-10",
				"seq":       10,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:09Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "text_start",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-11",
				"seq":       11,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:10Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "text_delta",
					"delta":              "Hello",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-12",
				"seq":       12,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:11Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "text_delta",
					"delta":              " ",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-13",
				"seq":       13,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:12Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "text_delta",
					"delta":              "world!",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-14",
				"seq":       14,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:13Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "model.streaming",
				"payload": map[string]any{
					"assistantMessageId": "msg-1",
					"kind":               "text_end",
					"done":               false,
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-15",
				"seq":       15,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:14Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "session.updated",
				"payload": map[string]any{
					"type": "model_request_completed",
					"usage": map[string]any{
						"inputTokens":      100,
						"cacheReadTokens":  20,
						"cacheWriteTokens": 10,
						"outputTokens":     30,
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"eventId":   "evt-16",
				"seq":       16,
				"sessionId": "zc-native-01",
				"timestamp": "2026-12-14T10:00:15Z",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"type":      "turn.completed",
				"payload": map[string]any{
					"duration":      1500,
					"response":      "Hello world!",
					"resultType":    "success",
					"tokenCount":    160,
					"toolCallCount": 2,
					"usage": map[string]any{
						"inputTokens":      100,
						"cacheReadTokens":  20,
						"cacheWriteTokens": 10,
						"outputTokens":     30,
						"reasoningTokens":  15,
						"totalTokens":      175,
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"type":      "result",
				"sessionId": "zc-native-01",
				"traceId":   "trace-01",
				"turnId":    "turn-01",
				"response":  "Hello world!",
				"usage": map[string]any{
					"inputTokens":      100,
					"cacheReadTokens":  20,
					"cacheWriteTokens": 10,
					"outputTokens":     30,
				},
				"projection": map[string]any{
					"status":          "idle",
					"turnCount":       1,
					"totalTokenCount": 175,
				},
			}),
		}

		res, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-stream-1",
			WorkDir:   workDir,
			Mode:      "build",
			Prompt:    "say hello",
		}, lines, "")
		if err != nil {
			t.Fatalf("StartOrSend failed: %v", err)
		}

		if res.NativeID != "zc-native-01" {
			t.Fatalf("NativeID = %q, want zc-native-01", res.NativeID)
		}
		if res.NativeTurnID != "turn-01" {
			t.Fatalf("NativeTurnID = %q, want turn-01", res.NativeTurnID)
		}
		if res.Model != "zai/glm-4.7" {
			t.Fatalf("Model = %q, want zai/glm-4.7", res.Model)
		}
		if res.Summary != "Hello world!" {
			t.Fatalf("Summary = %q, want Hello world!", res.Summary)
		}
		if res.TokensIn != 130 || res.TokensOut != 30 {
			t.Fatalf("usage = (%d, %d), want (130, 30)", res.TokensIn, res.TokensOut)
		}

		var kinds []string
		var deltaText strings.Builder
		var assistantMessages int
		var usageEvents int
		var sawToolCallScheduled, sawToolCallProgress, sawToolResultOK, sawToolResultErr bool
		var sawIdle bool

		for _, ev := range events {
			kinds = append(kinds, ev.Kind)
			p := decodePayloadMap(t, ev)
			switch ev.Kind {
			case "assistant_delta":
				txt, _ := p["text"].(string)
				deltaText.WriteString(txt)
			case "assistant_message":
				assistantMessages++
			case "usage":
				usageEvents++
				if int64(p["tokens_in"].(float64)) != 130 || int64(p["tokens_out"].(float64)) != 30 {
					t.Fatalf("unexpected usage payload: %+v", p)
				}
			case "tool_call":
				if p["tool_name"] != "bash" || p["call_id"] != "tc-1" {
					t.Fatalf("unexpected tool_call normalization: %+v", p)
				}
				switch p["status"] {
				case "scheduled":
					sawToolCallScheduled = true
				case "running":
					sawToolCallProgress = true
				}
			case "tool_result":
				switch p["call_id"] {
				case "tc-1":
					if p["tool_name"] == "bash" && p["status"] == "completed" {
						sawToolResultOK = true
					}
				case "tc-2":
					if p["tool_name"] == "read_file" && p["status"] == "error" && p["is_error"] == true {
						sawToolResultErr = true
					}
				}
			case "status":
				if p["status"] == string(protocol.StatusIdle) && p["session_id"] == "zc-native-01" && p["turn_id"] == "turn-01" {
					sawIdle = true
				}
			}
		}

		if deltaText.String() != "Hello world!" {
			t.Fatalf("streamed delta text = %q, want %q", deltaText.String(), "Hello world!")
		}
		if assistantMessages != 0 {
			t.Fatalf("expected 0 fallback assistant_message events when text_delta streamed, got %d (%v)", assistantMessages, kinds)
		}
		if usageEvents != 1 {
			t.Fatalf("expected exactly 1 deduplicated usage event, got %d (%v)", usageEvents, kinds)
		}
		if !sawToolCallScheduled || !sawToolCallProgress || !sawToolResultOK || !sawToolResultErr {
			t.Fatalf("missing tool_updated assertions: scheduled=%v progress=%v ok=%v err=%v",
				sawToolCallScheduled, sawToolCallProgress, sawToolResultOK, sawToolResultErr)
		}
		if !sawIdle {
			t.Fatalf("expected final idle status event, got kinds=%v", kinds)
		}
		wantKinds := []string{
			"thinking",
			"tool_call",
			"tool_call",
			"tool_result",
			"tool_result",
			"assistant_delta",
			"assistant_delta",
			"assistant_delta",
			"usage",
			"status",
		}
		if !reflect.DeepEqual(kinds, wantKinds) {
			t.Fatalf("event kinds = %v, want %v", kinds, wantKinds)
		}
	})

	t.Run("turn_completed_fallback_message_when_no_text_delta_streamed", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fallback-1",
				"turnId":    "turn-fb-1",
				"type":      "session.updated",
				"payload": map[string]any{
					"modelId": "zai/glm-4.6",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fallback-1",
				"turnId":    "turn-fb-1",
				"type":      "model.streaming",
				"payload": map[string]any{
					"kind":  "reasoning_delta",
					"delta": "only thinking streamed",
				},
			}),
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fallback-1",
				"turnId":    "turn-fb-1",
				"type":      "turn.completed",
				"payload": map[string]any{
					"response": "Completed via turn.completed",
					"usage": map[string]any{
						"inputTokens":  40,
						"outputTokens": 12,
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"type":      "result",
				"sessionId": "zc-fallback-1",
				"turnId":    "turn-fb-1",
				"response":  "Completed via turn.completed",
				"usage": map[string]any{
					"inputTokens":  40,
					"outputTokens": 12,
					"costUsd":      0.012,
				},
			}),
		}

		res, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-fb-1",
			WorkDir:   workDir,
			Prompt:    "hi",
		}, lines, "")
		if err != nil {
			t.Fatalf("StartOrSend failed: %v", err)
		}
		if res.Model != "zai/glm-4.6" || res.Summary != "Completed via turn.completed" || res.CostUSD != 0.012 {
			t.Fatalf("unexpected RunResult: %+v", res)
		}

		var msgCount int
		var gotMsg string
		for _, ev := range events {
			if ev.Kind == "assistant_message" {
				msgCount++
				gotMsg, _ = decodePayloadMap(t, ev)["text"].(string)
			}
		}
		if msgCount != 1 || gotMsg != "Completed via turn.completed" {
			t.Fatalf("expected 1 fallback assistant_message, got count=%d text=%q", msgCount, gotMsg)
		}
	})

	t.Run("result_fallback_message_when_turn_completed_absent", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"type":      "result",
				"sessionId": "zc-res-only",
				"turnId":    "turn-res-only",
				"response":  "Direct result response",
				"usage": map[string]any{
					"inputTokens":      15,
					"cacheReadTokens":  5,
					"cacheWriteTokens": 3,
					"outputTokens":     9,
					"totalCostUsd":     0.007,
				},
			}),
		}

		res, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-res-only",
			Prompt:    "direct",
		}, lines, "")
		if err != nil {
			t.Fatalf("StartOrSend failed: %v", err)
		}
		if res.Summary != "Direct result response" || res.TokensIn != 23 || res.TokensOut != 9 || res.CostUSD != 0.007 {
			t.Fatalf("unexpected RunResult: %+v", res)
		}
		var kinds []string
		for _, ev := range events {
			kinds = append(kinds, ev.Kind)
		}
		want := []string{"usage", "assistant_message", "status"}
		if !reflect.DeepEqual(kinds, want) {
			t.Fatalf("event kinds = %v, want %v", kinds, want)
		}
	})

	t.Run("turn_failed_emits_error_and_preserves_silent_usage", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fail-1",
				"turnId":    "turn-fail-1",
				"type":      "turn.started",
				"payload": map[string]any{
					"intent": map[string]any{
						"modelSelection": map[string]any{"modelId": "zai/glm-4.7"},
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fail-1",
				"turnId":    "turn-fail-1",
				"type":      "session.updated",
				"payload": map[string]any{
					"type": "model_request_completed",
					"usage": map[string]any{
						"inputTokens":  50,
						"outputTokens": 10,
					},
				},
			}),
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fail-1",
				"turnId":    "turn-fail-1",
				"type":      "turn.failed",
				"payload": map[string]any{
					"code":    "rate_limit",
					"message": "upstream rate limit exceeded",
				},
			}),
		}

		res, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-fail-1",
			Prompt:    "fail",
		}, lines, "1")
		if err == nil {
			t.Fatal("expected non-zero exit error on failed turn")
		}
		if res.NativeID != "zc-fail-1" || res.NativeTurnID != "turn-fail-1" || res.Model != "zai/glm-4.7" {
			t.Fatalf("expected metadata harvested before failure, got %+v", res)
		}
		if res.TokensIn != 50 || res.TokensOut != 10 {
			t.Fatalf("expected silent session.updated usage harvested, got (%d, %d)", res.TokensIn, res.TokensOut)
		}
		if len(events) != 1 || events[0].Kind != "error" {
			t.Fatalf("expected single error event (no noisy session.updated events), got %+v", events)
		}
		errPayload := decodePayloadMap(t, events[0])
		if errPayload["message"] != "upstream rate limit exceeded" || errPayload["code"] != "rate_limit" {
			t.Fatalf("unexpected error payload: %+v", errPayload)
		}
	})

	t.Run("turn_failed_nested_error_object", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"sessionId": "zc-fail-2",
				"turnId":    "turn-fail-2",
				"type":      "turn.failed",
				"payload": map[string]any{
					"error": map[string]any{
						"code":    "auth_error",
						"message": "credentials expired",
					},
				},
			}),
		}
		_, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-fail-2",
			Prompt:    "fail nested",
		}, lines, "1")
		if err == nil {
			t.Fatal("expected error for non-zero exit")
		}
		if len(events) != 1 || events[0].Kind != "error" {
			t.Fatalf("expected 1 error event, got %+v", events)
		}
		errPayload := decodePayloadMap(t, events[0])
		if errPayload["message"] != "credentials expired" || errPayload["code"] != "auth_error" {
			t.Fatalf("unexpected nested error payload: %+v", errPayload)
		}
	})

	t.Run("legacy_jsonl_compatibility", func(t *testing.T) {
		lines := []string{
			mustZCodeLine(t, map[string]any{
				"type":       "thinking",
				"session_id": "zc-legacy-1",
				"thinking":   "legacy thought",
			}),
			mustZCodeLine(t, map[string]any{
				"type":       "tool_call",
				"session_id": "zc-legacy-1",
				"call_id":    "legacy-tc-1",
				"tool_name":  "bash",
			}),
			mustZCodeLine(t, map[string]any{
				"type":       "tool_result",
				"session_id": "zc-legacy-1",
				"call_id":    "legacy-tc-1",
				"output":     "done",
			}),
			mustZCodeLine(t, map[string]any{
				"type":       "message",
				"session_id": "zc-legacy-1",
				"model":      "glm-4.6",
				"content":    "legacy reply",
			}),
			mustZCodeLine(t, map[string]any{
				"type":       "status",
				"session_id": "zc-legacy-1",
				"status":     "completed",
			}),
			mustZCodeLine(t, map[string]any{
				"type":       "result",
				"session_id": "zc-legacy-1",
				"result":     "legacy summary",
				"usage":      map[string]any{"input_tokens": 11, "output_tokens": 7},
				"cost_usd":   0.002,
			}),
		}

		res, events, _, err := runZCodeFixture(t, mockBin, RunOptions{
			SessionID: "sess-legacy-1",
			Prompt:    "legacy",
		}, lines, "")
		if err != nil {
			t.Fatalf("StartOrSend failed: %v", err)
		}
		if res.NativeID != "zc-legacy-1" || res.Model != "glm-4.6" || res.Summary != "legacy summary" || res.TokensIn != 11 || res.TokensOut != 7 || res.CostUSD != 0.002 {
			t.Fatalf("unexpected legacy RunResult: %+v", res)
		}
		var kinds []string
		for _, ev := range events {
			kinds = append(kinds, ev.Kind)
		}
		want := []string{"thinking", "tool_call", "tool_result", "assistant_message", "status", "usage", "status"}
		if !reflect.DeepEqual(kinds, want) {
			t.Fatalf("legacy event kinds = %v, want %v", kinds, want)
		}
	})
}
