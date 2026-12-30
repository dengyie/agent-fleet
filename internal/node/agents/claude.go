package agents

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

// ClaudeAdapter executes and inspects local Claude Code CLI sessions.
type ClaudeAdapter struct{}

// NewClaudeAdapter constructs a ClaudeAdapter.
func NewClaudeAdapter() *ClaudeAdapter {
	return &ClaudeAdapter{}
}

func (a *ClaudeAdapter) Engine() protocol.Engine {
	return protocol.EngineClaudeCode
}

func (a *ClaudeAdapter) Available() bool {
	return commandAvailable(resolveBinary("AGF_CLAUDE_BIN", "claude"))
}

func (a *ClaudeAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	bin := resolveBinary("AGF_CLAUDE_BIN", "claude")
	args := []string{"-p", "--verbose", "--output-format", "stream-json", "--include-partial-messages"}
	if opts.shouldEnableStreamStdin() {
		args = append(args, "--input-format", "stream-json")
		if opts.RequestApproval != nil {
			args = append(args, "--permission-prompt-tool", "stdio")
		}
	}
	if strings.TrimSpace(opts.NativeID) != "" {
		args = append(args, "--resume", opts.NativeID)
	}
	if strings.TrimSpace(opts.Model) != "" {
		args = append(args, "--model", opts.Model)
	}
	args = append(args, claudeModeArgs(opts.Mode)...)
	args = append(args, claudeEffortArgs(opts.Effort)...)
	var initialInput []byte
	if opts.shouldEnableStreamStdin() {
		initialInput = append(streamJSONUserPrompt(opts.Prompt), '\n')
	} else {
		args = append(args, "--", opts.Prompt)
	}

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

	streamInput := opts.shouldEnableStreamStdin()
	_, err := streamCLIWithLiveStdinInput(ctx, bin, args, opts.WorkDir, nil, streamInput, initialInput, streamInput, opts.onLiveStdin, func(line []byte, stdin io.Writer) {
		var obj map[string]any
		if uerr := json.Unmarshal(line, &obj); uerr != nil {
			return
		}
		if sid := extractString(obj, "session_id", "sessionId"); sid != "" {
			res.NativeID = sid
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
		case "system":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":     "running",
					"subtype":    extractString(obj, "subtype"),
					"session_id": res.NativeID,
					"model":      res.Model,
				}, ts))
			}

		case "stream_event":
			a.handleStreamEvent(opts.SessionID, obj, ts, nextSeq, emit)

		case "assistant":
			a.handleAssistantMessageWithControl(ctx, opts, stdin, obj, ts, &res, nextSeq, emit)

		case "user":
			a.handleUserMessage(opts.SessionID, obj, ts, nextSeq, emit)

		case "result":
			if summary := extractString(obj, "result", "summary"); summary != "" {
				res.Summary = summary
			}
			extractAndEmitUsage(opts.SessionID, obj, ts, &res, nextSeq, emit, false)
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":   string(protocol.StatusIdle),
					"subtype":  extractString(obj, "subtype"),
					"is_error": obj["is_error"],
				}, ts))
			}

		case "assistant_delta", "assistant_message", "thinking", "tool_call", "tool_result", "status", "error":
			if evType == "assistant_message" {
				if txt := extractString(obj, "text"); txt != "" {
					res.Summary = txt
				}
			}
			extractAndEmitUsage(opts.SessionID, obj, ts, &res, nextSeq, emit, false)
			if emit != nil {
				kind := evType
				payloadObj := obj
				if evType == "status" {
					kind, payloadObj = normalizeStatusEventPayload(obj)
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), kind, payloadObj, ts))
			}
		}
	})

	if err != nil {
		return res, err
	}
	return res, nil
}

func claudeModeArgs(mode string) []string {
	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "plan", "read-only", "readonly":
		return []string{"--permission-mode", "plan"}
	case "full-access", "full_access", "yolo", "bypass", "bypasspermissions":
		return []string{"--permission-mode", "bypassPermissions"}
	case "accept-edits", "acceptedits":
		return []string{"--permission-mode", "acceptEdits"}
	default:
		return nil
	}
}

func claudeEffortArgs(effort string) []string {
	switch strings.ToLower(strings.TrimSpace(effort)) {
	case "low", "medium", "high", "max":
		return []string{"--effort", strings.ToLower(strings.TrimSpace(effort))}
	case "xhigh":
		return []string{"--effort", "max"}
	default:
		return nil
	}
}

func (a *ClaudeAdapter) handleStreamEvent(sessionID string, obj map[string]any, ts time.Time, nextSeq func() int64, emit EventEmitter) {
	if emit == nil {
		return
	}
	ev, ok := obj["event"].(map[string]any)
	if !ok {
		return
	}
	delta, ok := ev["delta"].(map[string]any)
	if !ok {
		return
	}
	switch extractString(delta, "type") {
	case "text_delta":
		if text := extractString(delta, "text"); text != "" {
			emit(newTranscriptEvent(sessionID, nextSeq(), "assistant_delta", map[string]any{"text": text}, ts))
		}
	case "thinking_delta":
		if text := extractString(delta, "thinking", "text"); text != "" {
			emit(newTranscriptEvent(sessionID, nextSeq(), "thinking", map[string]any{"text": text}, ts))
		}
	}
}

func (a *ClaudeAdapter) handleAssistantMessage(sessionID string, obj map[string]any, ts time.Time, res *RunResult, nextSeq func() int64, emit EventEmitter) {
	a.handleAssistantMessageWithControl(context.Background(), RunOptions{SessionID: sessionID}, nil, obj, ts, res, nextSeq, emit)
}

func (a *ClaudeAdapter) handleAssistantMessageWithControl(
	ctx context.Context,
	opts RunOptions,
	stdin io.Writer,
	obj map[string]any,
	ts time.Time,
	res *RunResult,
	nextSeq func() int64,
	emit EventEmitter,
) {
	sessionID := opts.SessionID
	msg, ok := obj["message"].(map[string]any)
	if !ok {
		return
	}
	if model := extractString(msg, "model"); model != "" {
		res.Model = model
	}
	extractAndEmitUsage(sessionID, msg, ts, res, nextSeq, emit, true)

	contents, ok := msg["content"].([]any)
	if !ok {
		if txt := extractString(msg, "content"); txt != "" {
			res.Summary = txt
			if emit != nil {
				emit(newTranscriptEvent(sessionID, nextSeq(), "assistant_message", map[string]any{"text": txt}, ts))
			}
		}
		return
	}

	for _, rawItem := range contents {
		item, ok := rawItem.(map[string]any)
		if !ok {
			continue
		}
		switch extractString(item, "type") {
		case "text":
			if txt := extractString(item, "text"); txt != "" {
				res.Summary = txt
				if emit != nil {
					emit(newTranscriptEvent(sessionID, nextSeq(), "assistant_message", map[string]any{"text": txt}, ts))
				}
			}
		case "thinking":
			if txt := extractString(item, "thinking", "text"); txt != "" && emit != nil {
				emit(newTranscriptEvent(sessionID, nextSeq(), "thinking", map[string]any{"text": txt}, ts))
			}
		case "tool_use":
			if emit != nil {
				emit(newTranscriptEvent(sessionID, nextSeq(), "tool_call", map[string]any{
					"call_id":   extractString(item, "id"),
					"tool_name": extractString(item, "name"),
					"arguments": item["input"],
				}, ts))
			}
			_ = maybeHandleStreamQuestion(ctx, opts, stdin, item)
		}
	}
}

func (a *ClaudeAdapter) handleUserMessage(sessionID string, obj map[string]any, ts time.Time, nextSeq func() int64, emit EventEmitter) {
	if emit == nil {
		return
	}
	msg, ok := obj["message"].(map[string]any)
	if !ok {
		return
	}
	contents, ok := msg["content"].([]any)
	if !ok {
		return
	}
	for _, rawItem := range contents {
		item, ok := rawItem.(map[string]any)
		if !ok {
			continue
		}
		if extractString(item, "type") == "tool_result" {
			emit(newTranscriptEvent(sessionID, nextSeq(), "tool_result", map[string]any{
				"call_id":  extractString(item, "tool_use_id"),
				"result":   item["content"],
				"is_error": item["is_error"],
			}, ts))
		}
	}
}

var claudeSkipDirs = map[string]bool{
	"subagents": true,
}

func (a *ClaudeAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	projectsRoot := filepath.Join(resolveHomeDir("AGF_CLAUDE_HOME", ".claude"), "projects")
	if _, err := os.Stat(projectsRoot); err != nil {
		return nil, nil
	}

	files := collectRecentFiles(ctx, projectsRoot, []string{".jsonl"}, claudeSkipDirs, discoveryMaxFiles, discoveryMaxAge())
	var entries []protocol.SessionSyncEntry
	seen := make(map[string]struct{}, len(files))

	for _, path := range files {
		if ctx.Err() != nil {
			break
		}
		entry, ok := cachedSessionParse(path, 0, projects, func() (protocol.SessionSyncEntry, bool) {
			return parseClaudeSessionFile(path, projects)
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

func (a *ClaudeAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	projectsRoot := filepath.Join(resolveHomeDir("AGF_CLAUDE_HOME", ".claude"), "projects")
	path := findJSONLByNativeID(ctx, projectsRoot, req.NativeID, "sessionId", "session_id")
	if path == "" {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("claude session %q not found", req.NativeID)
	}

	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = req.NativeID
	}
	return readJSONLHistoryPage(path, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseClaudeEventsWithReader(p, s, readFn)
	})
}

type parsedSessionMeta struct {
	clientVersion         string
	startedAt, endedAt    *time.Time
	effort, rotationGroup string

	nativeID string
	workDir  string
	title    string
	model    string
	mode     string
	events   []protocol.TranscriptEvent
}

func parseClaudeSessionFile(path string, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".jsonl")
	meta := parseClaudeEventsMetaBounded(path, stem)
	nativeID, workDir, title, events := meta.nativeID, meta.workDir, meta.title, meta.events
	if nativeID == "" {
		nativeID = stem
	}
	if nativeID == "" || len(events) == 0 && title == "" {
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
		title = "Claude session " + nativeID
	}

	normalizeSyncedEventSessionIDs(events, nativeID)

	return protocol.SessionSyncEntry{
		NativeID:       nativeID,
		Engine:         protocol.EngineClaudeCode,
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

func parseClaudeEvents(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseClaudeEventsWithReader(path, sessionID, readJSONLLines)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseClaudeEventsBounded(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseClaudeEventsMetaBounded(path, sessionID)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseClaudeEventsMetaBounded(path, sessionID string) parsedSessionMeta {
	return parseClaudeEventsWithReader(path, sessionID, func(p string, fn func(int, map[string]any)) error {
		return readJSONLHeadTail(p, discoveryHeadBytes, discoveryTailBytes, fn)
	})
}

func parseClaudeEventsWithReader(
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

		if out.nativeID == "" {
			out.nativeID = extractString(obj, "sessionId", "session_id")
		}
		if out.workDir == "" {
			out.workDir = extractString(obj, "cwd", "work_dir")
		}
		if out.title == "" {
			if s := extractString(obj, "summary"); s != "" {
				out.title = s
			}
		}
		if m := extractString(obj, "model"); m != "" {
			out.model = m
		}
		if mode := extractString(obj, "permissionMode", "permission_mode", "mode"); mode != "" {
			out.mode = mode
		}
		ts := parseTimestampAny(obj["timestamp"])
		typ := extractString(obj, "type")

		switch typ {
		case "user":
			msg, _ := obj["message"].(map[string]any)
			if msg == nil {
				return
			}
			if txt := extractString(msg, "content"); txt != "" {
				if out.title == "" {
					out.title = txt
				}
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "user_message", map[string]any{"text": txt}, ts))
				return
			}
			if contents, ok := msg["content"].([]any); ok {
				for _, raw := range contents {
					item, _ := raw.(map[string]any)
					if item == nil {
						continue
					}
					switch extractString(item, "type") {
					case "text":
						if txt := extractString(item, "text"); txt != "" {
							if out.title == "" {
								out.title = txt
							}
							out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "user_message", map[string]any{"text": txt}, ts))
						}
					case "tool_result":
						out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "tool_result", map[string]any{
							"call_id":  extractString(item, "tool_use_id"),
							"result":   item["content"],
							"is_error": item["is_error"],
						}, ts))
					}
				}
			}

		case "assistant":
			msg, _ := obj["message"].(map[string]any)
			if msg == nil {
				return
			}
			if m := extractString(msg, "model"); m != "" {
				out.model = m
			}
			if txt := extractString(msg, "content"); txt != "" {
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "assistant_message", map[string]any{"text": txt}, ts))
				return
			}
			if contents, ok := msg["content"].([]any); ok {
				for _, raw := range contents {
					item, _ := raw.(map[string]any)
					if item == nil {
						continue
					}
					switch extractString(item, "type") {
					case "text":
						if txt := extractString(item, "text"); txt != "" {
							out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "assistant_message", map[string]any{"text": txt}, ts))
						}
					case "thinking":
						if txt := extractString(item, "thinking", "text"); txt != "" {
							out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "thinking", map[string]any{"text": txt}, ts))
						}
					case "tool_use":
						out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "tool_call", map[string]any{
							"call_id":   extractString(item, "id"),
							"tool_name": extractString(item, "name"),
							"arguments": item["input"],
						}, ts))
					}
				}
			}
		}
	})
	return out
}

func findJSONLByNativeID(ctx context.Context, root, nativeID string, idKeys ...string) string {
	if _, err := os.Stat(root); err != nil {
		return ""
	}
	var exactMatch string
	var candidatePaths []string
	visited := 0
	_ = filepath.WalkDir(root, func(path string, d fs.DirEntry, err error) error {
		if err != nil || ctx.Err() != nil || exactMatch != "" {
			return nil
		}
		visited++
		if visited > maxHistoryLookupEntries {
			return fs.SkipAll
		}
		if d.IsDir() {
			base := strings.ToLower(d.Name())
			if base == ".git" || base == "node_modules" || base == "cache" || base == "tmp" {
				return filepath.SkipDir
			}
			return nil
		}
		if filepath.Ext(d.Name()) != ".jsonl" || len(candidatePaths) >= maxHistoryLookupFiles {
			return nil
		}
		stem := strings.TrimSuffix(d.Name(), ".jsonl")
		if stem == nativeID {
			exactMatch = path
			return fs.SkipAll
		}
		candidatePaths = append(candidatePaths, path)
		return nil
	})
	if exactMatch != "" {
		return exactMatch
	}
	for _, path := range candidatePaths {
		if ctx.Err() != nil {
			return ""
		}
		stem := strings.TrimSuffix(filepath.Base(path), ".jsonl")
		if strings.HasSuffix(stem, "-"+nativeID) {
			return path
		}
		var found bool
		_ = readJSONLPrefix(path, discoveryHeadBytes, func(lineNum int, obj map[string]any) {
			if found || lineNum > 10 {
				return
			}
			if extractString(obj, idKeys...) == nativeID {
				found = true
			}
			if payload, ok := obj["payload"].(map[string]any); ok {
				if extractString(payload, idKeys...) == nativeID {
					found = true
				}
			}
		})
		if found {
			return path
		}
	}
	return ""
}
