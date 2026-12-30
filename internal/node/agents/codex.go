package agents

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// CodexAdapter executes and inspects local Codex CLI sessions.
type CodexAdapter struct{}

// NewCodexAdapter constructs a CodexAdapter.
func NewCodexAdapter() *CodexAdapter {
	return &CodexAdapter{}
}

func (a *CodexAdapter) Engine() protocol.Engine {
	return protocol.EngineCodex
}

func (a *CodexAdapter) Available() bool {
	return commandAvailable(resolveBinary("AGF_CODEX_BIN", "codex"))
}

func (a *CodexAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	bin := resolveBinary("AGF_CODEX_BIN", "codex")
	isResume := strings.TrimSpace(opts.NativeID) != ""
	var args []string
	if isResume {
		args = []string{"exec", "resume", opts.NativeID, "--json"}
	} else {
		args = []string{"exec", "--json"}
	}
	args = append(args, codexExecModeArgs(opts.Mode, isResume)...)
	if strings.TrimSpace(opts.Model) != "" {
		args = append(args, "--model", opts.Model)
	}
	args = append(args, codexEffortArgs(opts.Effort)...)
	args = append(args, "--", opts.Prompt)

	res := RunResult{
		NativeID: opts.NativeID,
		WorkDir:  opts.WorkDir,
		Model:    opts.Model,
	}

	seq := opts.StartSeq
	nextSeq := func() int64 {
		seq++
		return seq
	}

	var startedToolCalls map[string]bool
	_, err := streamCLIWithLiveStdin(ctx, bin, args, opts.WorkDir, nil, opts.shouldEnableStreamStdin(), opts.onLiveStdin, func(line []byte, stdin io.Writer) {
		var obj map[string]any
		if uerr := json.Unmarshal(line, &obj); uerr != nil {
			return
		}
		if tid := extractString(obj, "thread_id", "session_id"); tid != "" {
			res.NativeID = tid
		}
		if ntid := extractString(obj, "native_turn_id", "turn_id"); ntid != "" {
			res.NativeTurnID = ntid
		}
		if model := extractString(obj, "model"); model != "" {
			res.Model = model
		}
		if maybeHandleStreamApproval(ctx, opts, stdin, obj) {
			return
		}
		if maybeHandleStreamQuestion(ctx, opts, stdin, obj) {
			return
		}

		evType := extractString(obj, "type")
		ts := parseTimestampAny(obj["timestamp"])
		if maybeEmitPlanOrSubagentEvent(opts.SessionID, evType, obj, ts, nextSeq, emit) {
			return
		}

		switch evType {
		case "thread.started":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":    "running",
					"thread_id": res.NativeID,
				}, ts))
			}

		case "turn.started":
			if emit != nil {
				payload := map[string]any{
					"status": "running",
				}
				if res.NativeTurnID != "" {
					payload["turn_id"] = res.NativeTurnID
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", payload, ts))
			}

		case "item.started", "item.updated", "item.completed":
			if startedToolCalls == nil {
				startedToolCalls = make(map[string]bool)
			}
			a.handleCodexItem(opts.SessionID, evType, obj, ts, &res, nextSeq, emit, startedToolCalls)

		case "turn.completed":
			extractAndEmitUsage(opts.SessionID, obj, ts, &res, nextSeq, emit, true)
			if emit != nil {
				payload := map[string]any{
					"status":     string(protocol.StatusIdle),
					"tokens_in":  res.TokensIn,
					"tokens_out": res.TokensOut,
				}
				if res.NativeTurnID != "" {
					payload["turn_id"] = res.NativeTurnID
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", payload, ts))
			}

		case "turn.failed", "error":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "error", obj, ts))
			}
		}
	})

	if err != nil {
		return res, err
	}
	return res, nil
}

func codexExecModeArgs(mode string, isResume bool) []string {
	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "full-access", "full_access", "yolo", "danger-full-access", "bypass":
		return []string{"--dangerously-bypass-approvals-and-sandbox"}
	case "read-only", "readonly", "plan":
		if isResume {
			return []string{"-c", `sandbox_mode="read-only"`}
		}
		return []string{"--sandbox", "read-only"}
	default:
		if isResume {
			return []string{"-c", `sandbox_mode="workspace-write"`}
		}
		return []string{"--sandbox", "workspace-write"}
	}
}

func codexEffortArgs(effort string) []string {
	switch norm := strings.ToLower(strings.TrimSpace(effort)); norm {
	case "minimal", "low", "medium", "high", "xhigh":
		return []string{"-c", fmt.Sprintf("model_reasoning_effort=%q", norm)}
	default:
		return nil
	}
}

func (a *CodexAdapter) handleCodexItem(sessionID, evType string, obj map[string]any, ts time.Time, res *RunResult, nextSeq func() int64, emit EventEmitter, startedToolCalls map[string]bool) {
	item, ok := obj["item"].(map[string]any)
	if !ok {
		return
	}
	itemType := extractString(item, "type")
	itemID := extractString(item, "id")

	switch itemType {
	case "agent_message", "assistant_message", "message":
		txt := extractCodexItemText(item)
		if txt == "" {
			return
		}
		if evType == "item.updated" {
			if emit != nil {
				emit(newTranscriptEvent(sessionID, nextSeq(), "assistant_delta", map[string]any{"text": txt}, ts))
			}
			return
		}
		res.Summary = txt
		if emit != nil {
			emit(newTranscriptEvent(sessionID, nextSeq(), "assistant_message", map[string]any{"text": txt}, ts))
		}

	case "reasoning":
		if txt := extractCodexItemText(item); txt != "" && emit != nil {
			emit(newTranscriptEvent(sessionID, nextSeq(), "thinking", map[string]any{"text": txt}, ts))
		}

	case "command_execution", "mcp_tool_call", "function_call", "tool_call", "file_change":
		if emit == nil {
			return
		}
		toolName := extractString(item, "name", "tool")
		if toolName == "" {
			toolName = itemType
		}
		if evType == "item.started" {
			if itemID != "" {
				startedToolCalls[itemID] = true
			}
			args := item["arguments"]
			if args == nil {
				args = item["command"]
			}
			if args == nil {
				args = item["changes"]
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "tool_call", map[string]any{
				"call_id":   itemID,
				"tool_name": toolName,
				"arguments": args,
			}, ts))
		} else if evType == "item.completed" && (itemID == "" || !startedToolCalls[itemID]) {
			args := item["arguments"]
			if args == nil {
				args = item["command"]
			}
			if args == nil {
				args = item["changes"]
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "tool_call", map[string]any{
				"call_id":   itemID,
				"tool_name": toolName,
				"arguments": args,
			}, ts))
		}
		if evType == "item.completed" {
			out := item["aggregated_output"]
			if out == nil {
				out = item["output"]
			}
			if out == nil {
				out = item["result"]
			}
			emit(newTranscriptEvent(sessionID, nextSeq(), "tool_result", map[string]any{
				"call_id":   itemID,
				"tool_name": toolName,
				"result":    out,
				"exit_code": item["exit_code"],
				"status":    extractString(item, "status"),
			}, ts))
		}
	}
}

func extractCodexItemText(item map[string]any) string {
	if s := extractString(item, "text", "message", "summary"); s != "" {
		return s
	}
	if contents, ok := item["content"].([]any); ok {
		var parts []string
		for _, raw := range contents {
			c, _ := raw.(map[string]any)
			if c == nil {
				continue
			}
			if txt := extractString(c, "text"); txt != "" {
				parts = append(parts, txt)
			}
		}
		return strings.Join(parts, "\n")
	}
	return ""
}

func (a *CodexAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	sessionsRoot := filepath.Join(resolveHomeDir("AGF_CODEX_HOME", ".codex"), "sessions")
	if _, err := os.Stat(sessionsRoot); err != nil {
		return nil, nil
	}

	files := collectRecentFiles(ctx, sessionsRoot, []string{".jsonl"}, nil, discoveryMaxFiles, discoveryMaxAge())
	var entries []protocol.SessionSyncEntry
	seen := make(map[string]struct{}, len(files))

	for _, path := range files {
		if ctx.Err() != nil {
			break
		}
		entry, ok := cachedSessionParse(path, 0, projects, func() (protocol.SessionSyncEntry, bool) {
			return parseCodexSessionFile(path, projects)
		})
		if !ok {
			continue
		}
		if _, dup := seen[entry.NativeID]; dup {
			continue
		}
		seen[entry.NativeID] = struct{}{}
		entries = append(entries, entry)
	}

	return entries, nil
}

func (a *CodexAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	sessionsRoot := filepath.Join(resolveHomeDir("AGF_CODEX_HOME", ".codex"), "sessions")
	path := findJSONLByNativeID(ctx, sessionsRoot, req.NativeID, "id", "thread_id", "session_id")
	if path == "" {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("codex session %q not found", req.NativeID)
	}

	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = req.NativeID
	}
	return readJSONLHistoryPage(path, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseCodexEventsWithReader(p, s, readFn)
	})
}

func parseCodexSessionFile(path string, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".jsonl")
	meta := parseCodexEventsMetaBounded(path, stem)
	nativeID, workDir, title, events := meta.nativeID, meta.workDir, meta.title, meta.events
	if nativeID == "" {
		nativeID = stem
	}
	if nativeID == "" || (len(events) == 0 && title == "") {
		return protocol.SessionSyncEntry{}, false
	}

	var updatedAt time.Time
	if len(events) > 0 {
		updatedAt = events[len(events)-1].EmittedAt
	}
	if updatedAt.IsZero() {
		if info, err := os.Stat(path); err == nil {
			updatedAt = info.ModTime().UTC()
		}
	}
	if title == "" {
		title = "Codex session " + nativeID
	}

	normalizeSyncedEventSessionIDs(events, nativeID)

	return protocol.SessionSyncEntry{
		NativeID:       nativeID,
		Engine:         protocol.EngineCodex,
		Project:        matchProjectForWorkDir(workDir, projects),
		Title:          truncateTitle(protocol.RedactText(title), 120),
		Status:         protocol.StatusIdle,
		Model:          meta.model,
		Mode:           meta.mode,
		CaptureQuality: "bounded_recent",
		ClientVersion:  meta.clientVersion, StartedAt: meta.startedAt, EndedAt: meta.endedAt, Effort: meta.effort, RotationGroup: meta.rotationGroup, Evidence: meta.observationEvidence(),
		WorkDir: workDir,
		Capabilities: protocol.SessionCapabilities{
			Send:       true,
			Stop:       true,
			DiffReview: true,
		},
		UpdatedAt:    updatedAt,
		RecentEvents: tailEvents(events, 10),
	}, true
}

func parseCodexEvents(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseCodexEventsWithReader(path, sessionID, readJSONLLines)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseCodexEventsBounded(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseCodexEventsMetaBounded(path, sessionID)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseCodexEventsMetaBounded(path, sessionID string) parsedSessionMeta {
	return parseCodexEventsWithReader(path, sessionID, func(p string, fn func(int, map[string]any)) error {
		return readJSONLHeadTail(p, discoveryHeadBytes, discoveryTailBytes, fn)
	})
}

func parseCodexEventsWithReader(
	path, sessionID string,
	readFn func(string, func(int, map[string]any)) error,
) parsedSessionMeta {
	var out parsedSessionMeta
	var fallbackSeq int64
	_ = readFn(path, func(lineNum int, obj map[string]any) {
		observeNativeMetadata(&out, obj)
		var lineOffset int64
		nextLineSeq := func() int64 {
			if lineNum <= 0 {
				fallbackSeq++
				return fallbackSeq
			}
			lineOffset++
			return int64(lineNum)*1000 + lineOffset
		}

		if m := extractString(obj, "model"); m != "" {
			out.model = m
		}
		if mode := extractString(obj, "mode"); mode != "" {
			out.mode = mode
		}

		ts := parseTimestampAny(obj["timestamp"])
		typ := extractString(obj, "type")
		payload, _ := obj["payload"].(map[string]any)
		if payload != nil {
			if m := extractString(payload, "model"); m != "" {
				out.model = m
			}
			if mode := extractString(payload, "mode", "approval_policy"); mode != "" {
				out.mode = mode
			}
		}

		switch typ {
		case "session_meta":
			if payload != nil {
				observeNativeMetadata(&out, payload)
				if out.startedAt == nil && !ts.IsZero() {
					value := ts
					out.startedAt = &value
				}
				if out.nativeID == "" {
					out.nativeID = extractString(payload, "id", "thread_id", "session_id")
				}
				if out.workDir == "" {
					out.workDir = extractString(payload, "cwd", "work_dir")
				}
			}

		case "turn_context":
			if payload != nil && out.workDir == "" {
				out.workDir = extractString(payload, "cwd")
			}

		case "event_msg":
			if payload == nil {
				return
			}
			pType := extractString(payload, "type")
			txt := extractString(payload, "message", "text")
			switch pType {
			case "user_message":
				if txt != "" {
					if out.title == "" {
						out.title = txt
					}
					out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "user_message", map[string]any{"text": txt}, ts))
				}
			case "agent_message":
				if txt != "" {
					out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "assistant_message", map[string]any{"text": txt}, ts))
				}
			case "agent_reasoning":
				if txt != "" {
					out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "thinking", map[string]any{"text": txt}, ts))
				}
			}

		case "response_item":
			if payload == nil {
				return
			}
			switch extractString(payload, "type") {
			case "message":
				role := extractString(payload, "role")
				txt := extractCodexItemText(payload)
				if txt == "" {
					return
				}
				kind := "assistant_message"
				if role == "user" {
					kind = "user_message"
					if out.title == "" {
						out.title = txt
					}
				}
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), kind, map[string]any{"text": txt}, ts))
			case "reasoning":
				if txt := extractCodexItemText(payload); txt != "" {
					out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "thinking", map[string]any{"text": txt}, ts))
				}
			case "function_call":
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "tool_call", map[string]any{
					"call_id":   extractString(payload, "call_id"),
					"tool_name": extractString(payload, "name"),
					"arguments": payload["arguments"],
				}, ts))
			case "function_call_output":
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "tool_result", map[string]any{
					"call_id": extractString(payload, "call_id"),
					"result":  payload["output"],
				}, ts))
			}
		}
	})
	return out
}
