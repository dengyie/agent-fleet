package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os"
	"path/filepath"
	"runtime"
	"sort"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"gopkg.in/yaml.v3"
)

var hermesManagedHomeMu sync.Mutex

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
	args := buildHermesArgs(opts)

	var env []string
	if strings.TrimSpace(opts.WorkDir) != "" {
		var envErr error
		env, envErr = prepareHermesWorkDirEnv(opts.WorkDir)
		if envErr != nil {
			return RunResult{
				NativeID: opts.NativeID,
				WorkDir:  opts.WorkDir,
				Model:    opts.Model,
			}, fmt.Errorf("prepare hermes workdir env: %w", envErr)
		}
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

	var plainLines []string
	var sawJSONNativeID bool
	var sawAssistantMessage bool
	var sawIdleStatus bool
	var sawErrorEvent bool

	stderrText, err := streamCLIWithLiveStdin(ctx, bin, args, opts.WorkDir, env, opts.shouldEnableStreamStdin(), opts.onLiveStdin, func(line []byte, stdin io.Writer) {
		var obj map[string]any
		if uerr := json.Unmarshal(line, &obj); uerr != nil || obj == nil {
			if textLine := protocol.RedactText(string(line)); textLine != "" {
				plainLines = append(plainLines, textLine)
			}
			return
		}
		if sid := extractString(obj, "session_id", "sessionId"); sid != "" {
			res.NativeID = sid
			sawJSONNativeID = true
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
				sawAssistantMessage = true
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
			sawIdleStatus = true
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
					"status":     string(protocol.StatusIdle),
					"session_id": res.NativeID,
				}, ts))
			}
		case "status", "error":
			kind := evType
			payloadObj := obj
			if evType == "status" {
				kind, payloadObj = normalizeStatusEventPayload(obj)
				if kind == "status" && extractString(payloadObj, "status") == string(protocol.StatusIdle) {
					sawIdleStatus = true
				}
			} else {
				sawErrorEvent = true
			}
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), kind, payloadObj, ts))
			}
		}
	})

	if !sawJSONNativeID {
		if sid := extractHermesStderrSessionID(stderrText); sid != "" {
			res.NativeID = sid
		}
	}

	if !sawAssistantMessage && len(plainLines) > 0 {
		plainText := protocol.RedactText(strings.Join(plainLines, "\n"))
		if plainText != "" {
			res.Summary = plainText
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
					"text": plainText,
				}, time.Now().UTC()))
				if err == nil && !sawIdleStatus {
					statusPayload := map[string]any{
						"status": string(protocol.StatusIdle),
					}
					if res.NativeID != "" {
						statusPayload["session_id"] = res.NativeID
					}
					emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", statusPayload, time.Now().UTC()))
					sawIdleStatus = true
				}
			}
		}
	}

	if err != nil {
		if emit != nil && !sawErrorEvent {
			if errMsg := protocol.RedactText(strings.TrimSpace(stderrText)); errMsg != "" {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "error", map[string]any{
					"message": errMsg,
				}, time.Now().UTC()))
			}
		}
		return res, err
	}
	return res, nil
}

func hermesManagedHomeDir() string {
	if v := strings.TrimSpace(os.Getenv("AGF_HERMES_MANAGED_HOME")); v != "" {
		return filepath.Clean(v)
	}
	home, err := os.UserHomeDir()
	if err != nil || strings.TrimSpace(home) == "" {
		return filepath.Join(os.TempDir(), "agent-fleet-hermes-home")
	}
	return filepath.Join(home, ".local", "share", "agent-fleet", "hermes-home")
}

// prepareHermesWorkDirEnv ensures Hermes uses workDir even when the user's
// ~/.hermes/config.yaml configures terminal.cwd, by isolating an AGF-managed
// HERMES_HOME with terminal.cwd stripped while leaving ~/.hermes/config.yaml untouched.
func prepareHermesWorkDirEnv(workDir string) ([]string, error) {
	baseEnv := os.Environ()
	trimmedWorkDir := strings.TrimSpace(workDir)
	if trimmedWorkDir == "" {
		return baseEnv, nil
	}

	realHome := resolveHomeDir("AGF_HERMES_HOME", ".hermes")
	cfgPath := filepath.Join(realHome, "config.yaml")
	cfgRaw, err := os.ReadFile(cfgPath)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return upsertEnvSlice(baseEnv, map[string]string{
				"TERMINAL_CWD": trimmedWorkDir,
			}), nil
		}
		return nil, fmt.Errorf("read %s: %w", cfgPath, err)
	}

	var cfgMap map[string]any
	if err := yaml.Unmarshal(cfgRaw, &cfgMap); err != nil {
		return nil, fmt.Errorf("parse %s: %w", cfgPath, err)
	}
	renderedCfg, stripped, err := stripHermesTerminalCWD(cfgMap)
	if err != nil {
		return nil, fmt.Errorf("marshal sanitized config: %w", err)
	}
	if !stripped {
		return upsertEnvSlice(baseEnv, map[string]string{
			"TERMINAL_CWD": trimmedWorkDir,
		}), nil
	}

	managedHome := hermesManagedHomeDir()
	hermesManagedHomeMu.Lock()
	defer hermesManagedHomeMu.Unlock()

	if err := os.MkdirAll(managedHome, 0o700); err != nil {
		return nil, fmt.Errorf("create managed hermes home %s: %w", managedHome, err)
	}
	if err := syncFileIfChanged0600(filepath.Join(managedHome, "config.yaml"), renderedCfg); err != nil {
		return nil, fmt.Errorf("write managed hermes config: %w", err)
	}
	for _, credFile := range []string{".env", "auth.json"} {
		if err := syncHermesCredentialFile(realHome, managedHome, credFile); err != nil {
			return nil, fmt.Errorf("sync hermes %s: %w", credFile, err)
		}
	}
	symlinkHermesSkillsDir(realHome, managedHome)

	return upsertEnvSlice(baseEnv, map[string]string{
		"TERMINAL_CWD": trimmedWorkDir,
		"HERMES_HOME":  managedHome,
	}), nil
}

func stripHermesTerminalCWD(cfgMap map[string]any) ([]byte, bool, error) {
	if cfgMap == nil {
		return nil, false, nil
	}
	termMap, ok := cfgMap["terminal"].(map[string]any)
	if !ok || termMap == nil {
		return nil, false, nil
	}
	rawCWD, exists := termMap["cwd"]
	if !exists || rawCWD == nil || strings.TrimSpace(fmt.Sprint(rawCWD)) == "" {
		return nil, false, nil
	}
	delete(termMap, "cwd")
	out, err := yaml.Marshal(cfgMap)
	if err != nil {
		return nil, false, err
	}
	return out, true, nil
}

func syncHermesCredentialFile(realHome, managedHome, name string) error {
	srcPath := filepath.Join(realHome, name)
	info, err := os.Stat(srcPath)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}
	if info.IsDir() {
		return nil
	}
	data, err := os.ReadFile(srcPath)
	if err != nil {
		if errors.Is(err, os.ErrNotExist) {
			return nil
		}
		return err
	}
	return syncFileIfChanged0600(filepath.Join(managedHome, name), data)
}

func syncFileIfChanged0600(dstPath string, data []byte) error {
	if existing, err := os.ReadFile(dstPath); err == nil && bytes.Equal(existing, data) {
		if runtime.GOOS != "windows" {
			if info, statErr := os.Stat(dstPath); statErr == nil && info.Mode().Perm() != 0o600 {
				return os.Chmod(dstPath, 0o600)
			}
		}
		return nil
	}
	return writeFileAtomic0600(dstPath, data)
}

func writeFileAtomic0600(path string, data []byte) error {
	tmp, err := os.CreateTemp(filepath.Dir(path), "."+filepath.Base(path)+".tmp-*")
	if err != nil {
		return err
	}
	tmpPath := tmp.Name()
	cleanup := func() {
		_ = tmp.Close()
		_ = os.Remove(tmpPath)
	}
	if runtime.GOOS != "windows" {
		if err := tmp.Chmod(0o600); err != nil {
			cleanup()
			return err
		}
	}
	if _, err := tmp.Write(data); err != nil {
		cleanup()
		return err
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpPath)
		return err
	}
	if err := os.Rename(tmpPath, path); err != nil {
		_ = os.Remove(tmpPath)
		return err
	}
	return nil
}

func symlinkHermesSkillsDir(realHome, managedHome string) {
	srcSkills := filepath.Join(realHome, "skills")
	info, err := os.Stat(srcSkills)
	if err != nil || !info.IsDir() {
		return
	}
	dstSkills := filepath.Join(managedHome, "skills")
	if _, lerr := os.Lstat(dstSkills); !os.IsNotExist(lerr) {
		return
	}
	// Best-effort symlink; unprivileged Windows environments may reject symlinks.
	_ = os.Symlink(srcSkills, dstSkills)
}

func upsertEnvSlice(baseEnv []string, updates map[string]string) []string {
	out := make([]string, 0, len(baseEnv)+len(updates))
	for _, kv := range baseEnv {
		key, _, hasEq := strings.Cut(kv, "=")
		if !hasEq {
			continue
		}
		replaced := false
		for target := range updates {
			if equalEnvKey(key, target) {
				replaced = true
				break
			}
		}
		if !replaced {
			out = append(out, kv)
		}
	}
	keys := make([]string, 0, len(updates))
	for k := range updates {
		keys = append(keys, k)
	}
	sort.Strings(keys)
	for _, k := range keys {
		out = append(out, k+"="+updates[k])
	}
	return out
}

func equalEnvKey(a, b string) bool {
	if runtime.GOOS == "windows" {
		return strings.EqualFold(a, b)
	}
	return a == b
}

func buildHermesArgs(opts RunOptions) []string {
	args := []string{"chat", "-Q", "--oneshot", "--accept-hooks"}
	if !hermesSkipYoloMode(opts.Mode) {
		args = append(args, "--yolo")
	}
	if strings.TrimSpace(opts.WorkDir) != "" {
		args = append(args, "--no-restore-cwd", "--in", opts.WorkDir)
	}
	if strings.TrimSpace(opts.NativeID) != "" {
		args = append(args, "--resume", opts.NativeID)
	}
	if strings.TrimSpace(opts.Model) != "" {
		args = append(args, "--model", opts.Model)
	}
	args = append(args, "-q", opts.Prompt)
	return args
}

func hermesSkipYoloMode(mode string) bool {
	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "approval-required", "confirm", "ask", "read-only", "readonly":
		return true
	default:
		return false
	}
}

func extractHermesStderrSessionID(stderrText string) string {
	for _, rawLine := range strings.Split(stderrText, "\n") {
		trimmed := strings.TrimSpace(rawLine)
		if strings.HasPrefix(trimmed, "session_id:") {
			if sid := strings.TrimSpace(strings.TrimPrefix(trimmed, "session_id:")); sid != "" {
				return sid
			}
		}
	}
	return ""
}

func hermesSessionsRoots() []string {
	realRoot := filepath.Join(resolveHomeDir("AGF_HERMES_HOME", ".hermes"), "sessions")
	roots := []string{realRoot}
	if os.Getenv("AGF_HERMES_HOME") == "" || strings.TrimSpace(os.Getenv("AGF_HERMES_MANAGED_HOME")) != "" {
		managedRoot := filepath.Join(hermesManagedHomeDir(), "sessions")
		if !strings.EqualFold(filepath.Clean(managedRoot), filepath.Clean(realRoot)) {
			roots = append(roots, managedRoot)
		}
	}
	return roots
}

func (a *HermesAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	byNativeID := make(map[string]protocol.SessionSyncEntry)
	order := make([]string, 0)

	for _, sessionsRoot := range hermesSessionsRoots() {
		if ctx.Err() != nil {
			break
		}
		if _, err := os.Stat(sessionsRoot); err != nil {
			continue
		}
		files := collectRecentFiles(ctx, sessionsRoot, []string{".jsonl"}, nil, discoveryMaxFiles, discoveryMaxAge())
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
			if prev, dup := byNativeID[entry.NativeID]; dup {
				if entry.UpdatedAt.After(prev.UpdatedAt) {
					byNativeID[entry.NativeID] = entry
				}
				continue
			}
			byNativeID[entry.NativeID] = entry
			order = append(order, entry.NativeID)
		}
	}

	if len(order) == 0 {
		return nil, nil
	}
	entries := make([]protocol.SessionSyncEntry, 0, len(order))
	for _, id := range order {
		entries = append(entries, byNativeID[id])
	}
	return entries, nil
}

func (a *HermesAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	var path string
	for _, sessionsRoot := range hermesSessionsRoots() {
		if p := findJSONLByNativeID(ctx, sessionsRoot, req.NativeID, "session_id", "sessionId", "id"); p != "" {
			path = p
			break
		}
	}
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
