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

// HermesAdapter executes and inspects local Hermes CLI sessions.
type HermesAdapter struct{}

// NewHermesAdapter constructs a HermesAdapter.
func NewHermesAdapter() *HermesAdapter {
	return &HermesAdapter{}
}

func (a *HermesAdapter) Engine() protocol.Engine {
	return protocol.EngineHermes
}

func (a *HermesAdapter) Available() bool {
	return commandAvailable(resolveBinary("AGF_HERMES_BIN", "hermes"))
}

func (a *HermesAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	bin := resolveBinary("AGF_HERMES_BIN", "hermes")
	args := []string{"chat", "--json"}
	if strings.TrimSpace(opts.NativeID) != "" {
		args = append(args, "--resume", opts.NativeID)
	}
	if strings.TrimSpace(opts.Model) != "" {
		args = append(args, "--model", opts.Model)
	}
	args = append(args, "-p", opts.Prompt)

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

	_, err := streamCLIWithLiveStdin(ctx, bin, args, opts.WorkDir, nil, opts.shouldEnableStreamStdin(), opts.onLiveStdin, func(line []byte, stdin io.Writer) {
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

		evType := extractString(obj, "type", "kind")
		ts := parseTimestampAny(obj["timestamp"])
		extractAndEmitUsage(opts.SessionID, obj, ts, &res, nextSeq, emit, false)
		if maybeEmitPlanOrSubagentEvent(opts.SessionID, evType, obj, ts, nextSeq, emit) {
			return
		}
		switch evType {
		case "assistant_delta":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_delta", map[string]any{
					"text": extractString(obj, "text", "delta"),
				}, ts))
			}
		case "assistant_message", "message":
			txt := extractString(obj, "text", "content")
			if txt != "" {
				res.Summary = txt
			}
			if emit != nil && txt != "" {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
					"text": txt,
				}, ts))
			}
		case "thinking":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "thinking", map[string]any{
					"text": extractString(obj, "text", "thinking"),
				}, ts))
			}
		case "tool_call":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "tool_call", obj, ts))
			}
		case "tool_result":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "tool_result", obj, ts))
			}
		case "result":
			if summary := extractString(obj, "result", "summary", "text"); summary != "" {
				res.Summary = summary
			}
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":     string(protocol.StatusIdle),
					"session_id": res.NativeID,
				}, ts))
			}
		case "status", "error":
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

func (a *HermesAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	sessionsRoot := filepath.Join(resolveHomeDir("AGF_HERMES_HOME", ".hermes"), "sessions")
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
			return parseHermesSessionFile(path, projects)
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

func (a *HermesAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	sessionsRoot := filepath.Join(resolveHomeDir("AGF_HERMES_HOME", ".hermes"), "sessions")
	path := findJSONLByNativeID(ctx, sessionsRoot, req.NativeID, "session_id", "sessionId", "id")
	if path == "" {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("hermes session %q not found", req.NativeID)
	}

	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = req.NativeID
	}
	return readJSONLHistoryPage(path, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseGenericJSONLEventsWithReader(p, s, readFn)
	})
}

func parseHermesSessionFile(path string, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".jsonl")
	meta := parseGenericJSONLEventsMetaBounded(path, stem)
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
		title = "Hermes session " + nativeID
	}

	normalizeSyncedEventSessionIDs(events, nativeID)

	return protocol.SessionSyncEntry{
		NativeID:       nativeID,
		Engine:         protocol.EngineHermes,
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

func parseGenericJSONLEvents(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseGenericJSONLEventsWithReader(path, sessionID, readJSONLLines)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseGenericJSONLEventsBounded(path, sessionID string) (nativeID, workDir, title string, events []protocol.TranscriptEvent) {
	meta := parseGenericJSONLEventsMetaBounded(path, sessionID)
	return meta.nativeID, meta.workDir, meta.title, meta.events
}

func parseGenericJSONLEventsMetaBounded(path, sessionID string) parsedSessionMeta {
	return parseGenericJSONLEventsWithReader(path, sessionID, func(p string, fn func(int, map[string]any)) error {
		return readJSONLHeadTail(p, discoveryHeadBytes, discoveryTailBytes, fn)
	})
}

func parseGenericJSONLEventsWithReader(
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
			out.nativeID = extractString(obj, "session_id", "sessionId", "id")
		}
		if out.workDir == "" {
			out.workDir = extractString(obj, "cwd", "work_dir", "workDir", "project_path")
		}
		if out.title == "" {
			out.title = extractString(obj, "title", "summary")
		}
		if m := extractString(obj, "model"); m != "" {
			out.model = m
		}
		if mode := extractString(obj, "mode", "permission_mode", "permissionMode"); mode != "" {
			out.mode = mode
		}

		ts := parseTimestampAny(obj["timestamp"])
		if ts.IsZero() {
			ts = parseTimestampAny(obj["emitted_at"])
		}

		kind := extractString(obj, "kind", "type")
		role := extractString(obj, "role")
		txt := extractString(obj, "text", "content", "message")
		if payload, ok := obj["payload"].(map[string]any); ok {
			if txt == "" {
				txt = extractString(payload, "text", "content", "message")
			}
			if out.workDir == "" {
				out.workDir = extractString(payload, "cwd", "work_dir", "workDir")
			}
			if m := extractString(payload, "model"); m != "" {
				out.model = m
			}
			if mode := extractString(payload, "mode", "permission_mode"); mode != "" {
				out.mode = mode
			}
		}

		switch {
		case kind == "user_message" || role == "user":
			if txt != "" {
				if out.title == "" {
					out.title = txt
				}
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "user_message", map[string]any{"text": txt}, ts))
			}
		case kind == "assistant_message" || role == "assistant":
			if txt != "" {
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "assistant_message", map[string]any{"text": txt}, ts))
			}
		case kind == "thinking":
			if txt != "" {
				out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), "thinking", map[string]any{"text": txt}, ts))
			}
		case kind == "tool_call" || kind == "tool_result" || kind == "status" || kind == "error":
			out.events = append(out.events, newHistoricalEvent(sessionID, nextLineSeq(), kind, obj, ts))
		}
	})
	return out
}
