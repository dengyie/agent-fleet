package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	zcodeBridgeTimeout     = 10 * time.Second
	zcodeReceiptPollPeriod = 250 * time.Millisecond
	zcodeMaxMessagePages   = 16
)

type zcodeBridgeDescriptor struct {
	Active   bool   `json:"active"`
	Protocol int    `json:"protocol"`
	URL      string `json:"url"`
	Token    string `json:"token"`
}

// ZCodeAdapter supports both ZCode desktop bridge HTTP loopback and ZCode CLI fallback.
type ZCodeAdapter struct {
	httpClient *http.Client
}

// NewZCodeAdapter constructs a ZCodeAdapter with a proxy-free, no-redirect loopback HTTP client.
func NewZCodeAdapter() *ZCodeAdapter {
	return &ZCodeAdapter{
		httpClient: &http.Client{
			Timeout: zcodeBridgeTimeout,
			Transport: &http.Transport{
				Proxy: nil,
				DialContext: (&net.Dialer{
					Timeout: 3 * time.Second,
				}).DialContext,
			},
			CheckRedirect: func(*http.Request, []*http.Request) error {
				return http.ErrUseLastResponse
			},
		},
	}
}

func (a *ZCodeAdapter) Engine() protocol.Engine {
	return protocol.EngineZCode
}

func (a *ZCodeAdapter) Available() bool {
	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	if a.bridgeHealthy(ctx) {
		return true
	}
	return commandAvailable(resolveBinary("AGF_ZCODE_BIN", "zcode"))
}

func (a *ZCodeAdapter) StartOrSend(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	if strings.TrimSpace(opts.NativeID) != "" {
		if bridge, ok := a.loadBridge(); ok {
			if a.bridgeHasSession(ctx, bridge, opts.NativeID) {
				return a.sendViaDesktopBridge(ctx, bridge, opts, emit)
			}
		}
	}
	return a.runViaCLI(ctx, opts, emit)
}

func (a *ZCodeAdapter) runViaCLI(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, error) {
	bin := resolveBinary("AGF_ZCODE_BIN", "zcode")
	args := buildZCodeArgs(opts)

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

	var streamedDelta bool
	var emittedMessage bool
	var harvestedModel bool
	var lastUsage zcodeUsageSnapshot

	_, err := streamCLIWithLiveStdin(ctx, bin, args, opts.WorkDir, nil, opts.shouldEnableStreamStdin(), opts.onLiveStdin, func(line []byte, stdin io.Writer) {
		var obj map[string]any
		if uerr := json.Unmarshal(line, &obj); uerr != nil || obj == nil {
			return
		}
		if sid := extractString(obj, "session_id", "sessionId"); sid != "" {
			res.NativeID = sid
		}
		if ntid := extractString(obj, "native_turn_id", "turn_id", "turnId"); ntid != "" {
			res.NativeTurnID = ntid
		}
		if model := extractString(obj, "model"); model != "" {
			res.Model = model
			harvestedModel = true
		}
		if maybeHandleStreamApproval(ctx, opts, stdin, obj) {
			return
		}
		if maybeHandleStreamQuestion(ctx, opts, stdin, obj) {
			return
		}

		evType := extractString(obj, "type", "kind")
		ts := parseTimestampAny(obj["timestamp"])
		if maybeEmitPlanOrSubagentEvent(opts.SessionID, evType, obj, ts, nextSeq, emit) {
			return
		}
		payloadMap, _ := obj["payload"].(map[string]any)

		switch evType {
		case "turn.started":
			if mid := extractZCodeModelID(payloadMap); mid != "" {
				res.Model = mid
				harvestedModel = true
			}

		case "session.updated":
			if mid := extractZCodeModelID(payloadMap); mid != "" && (!harvestedModel || res.Model == "") {
				res.Model = mid
				harvestedModel = true
			}
			extractZCodeUsage(opts.SessionID, []map[string]any{payloadMap, obj}, ts, &res, nextSeq, nil, nil)

		case "model.streaming":
			if payloadMap == nil {
				return
			}
			switch strings.ToLower(strings.TrimSpace(extractString(payloadMap, "kind"))) {
			case "text_delta":
				if delta := extractRawString(payloadMap, "delta", "text"); delta != "" {
					streamedDelta = true
					if emit != nil {
						emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_delta", map[string]any{
							"text": delta,
						}, ts))
					}
				}
			case "reasoning_delta":
				if delta := extractRawString(payloadMap, "delta", "thinking", "text"); delta != "" && emit != nil {
					emit(newTranscriptEvent(opts.SessionID, nextSeq(), "thinking", map[string]any{
						"text": delta,
					}, ts))
				}
			}

		case "tool.updated":
			emitZCodeToolUpdated(opts.SessionID, payloadMap, obj, ts, nextSeq, emit)

		case "turn.failed":
			if emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "error", buildZCodeErrorPayload(obj, payloadMap), ts))
			}

		case "turn.completed":
			extractZCodeUsage(opts.SessionID, []map[string]any{payloadMap, obj}, ts, &res, nextSeq, emit, &lastUsage)
			resp := extractString(payloadMap, "response", "result", "summary", "text")
			if resp == "" {
				resp = extractString(obj, "response", "result", "summary", "text")
			}
			if resp != "" {
				res.Summary = resp
				if !streamedDelta && !emittedMessage && emit != nil {
					emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
						"text": resp,
					}, ts))
					emittedMessage = true
				}
			}

		case "assistant_delta":
			extractZCodeUsage(opts.SessionID, []map[string]any{obj, payloadMap}, ts, &res, nextSeq, emit, &lastUsage)
			if delta := extractRawString(obj, "text", "delta"); delta != "" {
				streamedDelta = true
				if emit != nil {
					emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_delta", map[string]any{
						"text": delta,
					}, ts))
				}
			}

		case "assistant_message", "message":
			extractZCodeUsage(opts.SessionID, []map[string]any{obj, payloadMap}, ts, &res, nextSeq, emit, &lastUsage)
			txt := extractString(obj, "text", "content")
			if txt != "" {
				res.Summary = txt
			}
			if emit != nil && txt != "" {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
					"text": txt,
				}, ts))
				emittedMessage = true
			}

		case "thinking":
			extractZCodeUsage(opts.SessionID, []map[string]any{obj, payloadMap}, ts, &res, nextSeq, emit, &lastUsage)
			if txt := extractRawString(obj, "text", "thinking"); txt != "" && emit != nil {
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "thinking", map[string]any{
					"text": txt,
				}, ts))
			}

		case "tool_call", "tool_result", "status", "error":
			extractZCodeUsage(opts.SessionID, []map[string]any{obj, payloadMap}, ts, &res, nextSeq, emit, &lastUsage)
			if emit != nil {
				kind := evType
				payloadObj := obj
				if evType == "status" {
					kind, payloadObj = normalizeStatusEventPayload(obj)
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), kind, payloadObj, ts))
			}

		case "result":
			extractZCodeUsage(opts.SessionID, []map[string]any{obj, payloadMap}, ts, &res, nextSeq, emit, &lastUsage)
			if summary := extractString(obj, "response", "result", "summary", "text"); summary != "" {
				res.Summary = summary
				if !streamedDelta && !emittedMessage && emit != nil {
					emit(newTranscriptEvent(opts.SessionID, nextSeq(), "assistant_message", map[string]any{
						"text": summary,
					}, ts))
					emittedMessage = true
				}
			}
			if emit != nil {
				statusPayload := map[string]any{
					"status":     string(protocol.StatusIdle),
					"session_id": res.NativeID,
				}
				if res.NativeTurnID != "" {
					statusPayload["turn_id"] = res.NativeTurnID
				}
				emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", statusPayload, ts))
			}
		}
	})

	if err != nil {
		return res, err
	}
	return res, nil
}

func buildZCodeArgs(opts RunOptions) []string {
	args := []string{"--output-format", "stream-json"}
	if wd := strings.TrimSpace(opts.WorkDir); wd != "" {
		args = append(args, "--cwd", wd)
	}
	if mode := mapZCodeMode(opts.Mode); mode != "" {
		args = append(args, "--mode", mode)
	}
	if nid := strings.TrimSpace(opts.NativeID); nid != "" {
		args = append(args, "--resume", nid)
	}
	// zcode 0.18.4 rejects --model with "Unknown option --model"; omit it.
	args = append(args, "-p", opts.Prompt)
	return args
}

func mapZCodeMode(mode string) string {
	switch strings.ToLower(strings.TrimSpace(mode)) {
	case "full-access", "full_access", "yolo":
		return "yolo"
	case "build":
		return "build"
	case "edit":
		return "edit"
	case "plan":
		return "plan"
	case "confirm", "ask", "guarded":
		return "guarded"
	default:
		return ""
	}
}

func extractZCodeModelID(payload map[string]any) string {
	if len(payload) == 0 {
		return ""
	}
	if mid := extractString(payload, "modelId", "model_id", "model"); mid != "" {
		return mid
	}
	if intent, ok := payload["intent"].(map[string]any); ok && intent != nil {
		if ms, ok := intent["modelSelection"].(map[string]any); ok && ms != nil {
			if mid := extractString(ms, "modelId", "model_id", "model"); mid != "" {
				return mid
			}
		}
	}
	return ""
}

func extractRawString(m map[string]any, keys ...string) string {
	for _, k := range keys {
		if v, ok := m[k]; ok {
			if s, ok := v.(string); ok && s != "" {
				return s
			}
		}
	}
	return ""
}

type zcodeUsageSnapshot struct {
	tokensIn  int64
	tokensOut int64
	costUSD   float64
	emitted   bool
}

func extractZCodeUsage(
	sessionID string,
	sources []map[string]any,
	ts time.Time,
	res *RunResult,
	nextSeq func() int64,
	emit EventEmitter,
	lastEmitted *zcodeUsageSnapshot,
) {
	var in, out int64
	var cost float64

	for _, src := range sources {
		if len(src) == 0 {
			continue
		}
		usageMap, _ := src["usage"].(map[string]any)
		if in == 0 && usageMap != nil {
			in = extractInt64(usageMap, "inputTokens", "input_tokens", "tokens_in", "prompt_tokens") +
				extractInt64(usageMap, "cacheReadTokens", "cache_read_input_tokens") +
				extractInt64(usageMap, "cacheWriteTokens", "cache_creation_input_tokens")
		}
		if out == 0 && usageMap != nil {
			out = extractInt64(usageMap, "outputTokens", "output_tokens", "tokens_out", "completion_tokens")
		}
		if in == 0 {
			in = extractInt64(src, "inputTokens", "input_tokens", "tokens_in", "prompt_tokens") +
				extractInt64(src, "cacheReadTokens", "cache_read_input_tokens") +
				extractInt64(src, "cacheWriteTokens", "cache_creation_input_tokens")
		}
		if out == 0 {
			out = extractInt64(src, "outputTokens", "output_tokens", "tokens_out", "completion_tokens")
		}
		if cost == 0 {
			cost = extractFloat64(src, "costUsd", "totalCostUsd", "cost_usd", "total_cost_usd")
		}
		if cost == 0 && usageMap != nil {
			cost = extractFloat64(usageMap, "costUsd", "totalCostUsd", "cost_usd", "total_cost_usd")
		}
	}

	if res != nil {
		if in > 0 {
			res.TokensIn = in
		}
		if out > 0 {
			res.TokensOut = out
		}
		if cost > 0 {
			res.CostUSD = cost
		}
	}

	if (in > 0 || out > 0 || cost > 0) && emit != nil {
		if lastEmitted != nil && lastEmitted.emitted &&
			lastEmitted.tokensIn == in &&
			lastEmitted.tokensOut == out &&
			lastEmitted.costUSD == cost {
			return
		}
		payload := map[string]any{
			"tokens_in":  in,
			"tokens_out": out,
		}
		if cost > 0 {
			payload["cost_usd"] = cost
		}
		emit(newTranscriptEvent(sessionID, nextSeq(), "usage", payload, ts))
		if lastEmitted != nil {
			*lastEmitted = zcodeUsageSnapshot{
				tokensIn:  in,
				tokensOut: out,
				costUSD:   cost,
				emitted:   true,
			}
		}
	}
}

func emitZCodeToolUpdated(
	sessionID string,
	payloadMap map[string]any,
	obj map[string]any,
	ts time.Time,
	nextSeq func() int64,
	emit EventEmitter,
) {
	if emit == nil {
		return
	}
	src := payloadMap
	if src == nil {
		src = obj
	}
	cloned := cloneAnyMap(src)
	kind := strings.ToLower(strings.TrimSpace(extractString(cloned, "kind")))

	evKind := "tool_call"
	switch kind {
	case "result", "error":
		evKind = "tool_result"
	case "scheduled", "started", "progress":
		evKind = "tool_call"
	}

	if extractString(cloned, "call_id") == "" {
		if cid := extractString(cloned, "toolCallId", "tool_call_id", "callId", "id"); cid != "" {
			cloned["call_id"] = cid
		}
	}
	if extractString(cloned, "tool_name") == "" {
		if tn := extractString(cloned, "toolName", "name", "tool"); tn != "" {
			cloned["tool_name"] = tn
		}
	}
	if rawStatus := extractString(cloned, "status"); rawStatus != "" {
		cloned["status"] = strings.ToLower(strings.TrimSpace(rawStatus))
	} else if kind != "" {
		switch kind {
		case "error":
			cloned["status"] = "error"
		case "result":
			cloned["status"] = "completed"
		default:
			cloned["status"] = kind
		}
	}
	if kind == "error" {
		if _, exists := cloned["is_error"]; !exists {
			cloned["is_error"] = true
		}
	}

	emit(newTranscriptEvent(sessionID, nextSeq(), evKind, cloned, ts))
}

func buildZCodeErrorPayload(obj, payloadMap map[string]any) map[string]any {
	out := make(map[string]any)
	var msg, code string
	if payloadMap != nil {
		msg = extractString(payloadMap, "message", "error", "reason", "detail")
		code = extractString(payloadMap, "code", "errorCode", "error_code")
		if errObj, ok := payloadMap["error"].(map[string]any); ok && errObj != nil {
			if msg == "" {
				msg = extractString(errObj, "message", "reason", "detail")
			}
			if code == "" {
				code = extractString(errObj, "code", "errorCode", "error_code")
			}
		}
	}
	if msg == "" {
		msg = extractString(obj, "message", "error", "reason", "detail")
	}
	if code == "" {
		code = extractString(obj, "code", "errorCode", "error_code")
	}
	if msg == "" {
		msg = "zcode turn failed"
	}
	out["message"] = msg
	if code != "" {
		out["code"] = code
	}
	return out
}

func (a *ZCodeAdapter) sendViaDesktopBridge(ctx context.Context, bridge zcodeBridgeDescriptor, opts RunOptions, emit EventEmitter) (RunResult, error) {
	reqID := strings.TrimSpace(opts.CommandID)
	if reqID == "" {
		reqID = uuid.NewString()
	}

	seq := opts.StartSeq
	nextSeq := func() int64 {
		seq++
		return seq
	}

	sendResp, err := a.bridgeRequest(ctx, bridge, http.MethodPost, "/send", map[string]any{
		"session_id": opts.NativeID,
		"request_id": reqID,
		"text":       opts.Prompt,
	})
	if err != nil {
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, err
	}

	status := strings.ToLower(extractString(sendResp, "status"))
	if status == "rejected" {
		reason := extractString(sendResp, "error", "reason", "message")
		if reason == "" {
			reason = "zcode desktop bridge rejected message"
		}
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, errors.New(reason)
	}
	if status != "accepted" {
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, fmt.Errorf("zcode desktop bridge uncertain admission status %q", status)
	}

	if emit != nil {
		emit(newTranscriptEvent(opts.SessionID, nextSeq(), "info", map[string]any{
			"status":     "queued",
			"request_id": reqID,
			"delivery":   extractString(sendResp, "delivery"),
			"mechanism":  "zcode_desktop_bridge",
		}, time.Now().UTC()))
	}

	receipt, err := a.pollReceipt(ctx, bridge, reqID)
	if err != nil {
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, err
	}
	rStatus := strings.ToLower(extractString(receipt, "status", "state"))
	if rStatus == "failed" || rStatus == "error" || rStatus == "rejected" || rStatus == "cancelled" {
		errMsg := extractString(receipt, "error", "message", "reason")
		if errMsg == "" {
			errMsg = "zcode desktop operation " + rStatus
		}
		return RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir}, errors.New(errMsg)
	}

	msgs, err := a.fetchBridgeMessages(ctx, bridge, opts.NativeID)
	res := RunResult{
		NativeID: opts.NativeID,
		WorkDir:  opts.WorkDir,
	}
	if err == nil && len(msgs) > 0 {
		for i := len(msgs) - 1; i >= 0; i-- {
			if msgs[i].Kind == "assistant_message" {
				var p map[string]any
				if json.Unmarshal(msgs[i].Payload, &p) == nil {
					if txt := extractString(p, "text"); txt != "" {
						res.Summary = txt
					}
				}
				if emit != nil {
					ev := msgs[i]
					ev.SessionID = opts.SessionID
					ev.Seq = nextSeq()
					emit(ev)
				}
				break
			}
		}
	}

	if emit != nil {
		emit(newTranscriptEvent(opts.SessionID, nextSeq(), "status", map[string]any{
			"status":     string(protocol.StatusIdle),
			"request_id": reqID,
			"mechanism":  "zcode_desktop_bridge",
		}, time.Now().UTC()))
	}

	return res, nil
}

func (a *ZCodeAdapter) pollReceipt(ctx context.Context, bridge zcodeBridgeDescriptor, requestID string) (map[string]any, error) {
	if _, hasDeadline := ctx.Deadline(); !hasDeadline {
		var cancel context.CancelFunc
		ctx, cancel = context.WithTimeout(ctx, 30*time.Minute)
		defer cancel()
	}
	path := "/receipts/" + url.PathEscape(requestID)
	ticker := time.NewTicker(zcodeReceiptPollPeriod)
	defer ticker.Stop()

	const maxConsecutivePollErrors = 3
	consecutiveErrors := 0
	for {
		receipt, err := a.bridgeRequest(ctx, bridge, http.MethodGet, path, nil)
		if err != nil {
			if ctx.Err() != nil {
				return nil, ctx.Err()
			}
			consecutiveErrors++
			if consecutiveErrors >= maxConsecutivePollErrors {
				return nil, err
			}
			select {
			case <-ctx.Done():
				return nil, ctx.Err()
			case <-ticker.C:
			}
			continue
		}
		consecutiveErrors = 0
		status := strings.ToLower(extractString(receipt, "status", "state"))
		if status == "" {
			if op, ok := receipt["operation"].(map[string]any); ok {
				status = strings.ToLower(extractString(op, "status", "state"))
			}
		}
		switch status {
		case "completed", "succeeded", "failed", "error", "rejected", "cancelled":
			return receipt, nil
		}

		select {
		case <-ctx.Done():
			return nil, ctx.Err()
		case <-ticker.C:
		}
	}
}

func (a *ZCodeAdapter) DiscoverSessions(ctx context.Context, projects []config.ProjectConfig) ([]protocol.SessionSyncEntry, error) {
	byID := make(map[string]protocol.SessionSyncEntry)

	if bridge, ok := a.loadBridge(); ok {
		if resp, err := a.bridgeRequest(ctx, bridge, http.MethodGet, "/sessions", nil); err == nil {
			for _, entry := range parseBridgeSessions(resp, projects) {
				byID[entry.NativeID] = entry
			}
		}
	}

	rolloutRoot := filepath.Join(resolveHomeDir("AGF_ZCODE_HOME", ".zcode"), "cli", "rollout")
	files := collectRecentFiles(ctx, rolloutRoot, []string{".jsonl"}, nil, discoveryMaxFiles, discoveryMaxAge())
	for _, path := range files {
		if ctx.Err() != nil {
			break
		}
		entry, ok := cachedSessionParse(path, 0, projects, func() (protocol.SessionSyncEntry, bool) {
			return parseZCodeRolloutFile(path, projects)
		})
		if !ok {
			continue
		}
		if _, exists := byID[entry.NativeID]; !exists {
			byID[entry.NativeID] = entry
		}
	}

	out := make([]protocol.SessionSyncEntry, 0, len(byID))
	for _, e := range byID {
		out = append(out, e)
	}
	return out, nil
}

func (a *ZCodeAdapter) ReadHistory(ctx context.Context, req protocol.ReadHistoryRequest, projectDir string) (protocol.ReadHistoryResponse, error) {
	if strings.TrimSpace(req.NativeID) == "" {
		return protocol.ReadHistoryResponse{SessionID: req.SessionID, Events: []protocol.TranscriptEvent{}}, nil
	}
	sessionID := req.SessionID
	if sessionID == "" {
		sessionID = req.NativeID
	}
	rolloutRoot := filepath.Join(resolveHomeDir("AGF_ZCODE_HOME", ".zcode"), "cli", "rollout")
	path := findJSONLByNativeID(ctx, rolloutRoot, req.NativeID, "session_id", "sessionId", "id")
	if path != "" && (req.SourceBeforeCursor == "" || strings.HasPrefix(req.SourceBeforeCursor, "j1.")) {
		return readJSONLHistoryPage(path, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
			return parseGenericJSONLEventsWithReader(p, s, readFn)
		})
	}

	if bridge, ok := a.loadBridge(); ok && a.bridgeHasSession(ctx, bridge, req.NativeID) {
		// The bridge currently exposes a forward cursor but no stable reverse
		// continuation contract. Do not walk its whole history to imitate paging.
		return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HistoryQuality: protocol.HistoryQualityPartial}, nil
	}

	if path == "" {
		return protocol.ReadHistoryResponse{}, fmt.Errorf("zcode session %q not found", req.NativeID)
	}
	return readJSONLHistoryPage(path, sessionID, req, func(p, s string, readFn func(string, func(int, map[string]any)) error) parsedSessionMeta {
		return parseGenericJSONLEventsWithReader(p, s, readFn)
	})
}

func (a *ZCodeAdapter) bridgeFilePath() string {
	if v := strings.TrimSpace(os.Getenv("AGF_ZCODE_BRIDGE_FILE")); v != "" {
		return filepath.Clean(v)
	}
	return filepath.Join(resolveHomeDir("AGF_ZCODE_HOME", ".zcode"), "cli", "plugins", "data", "agent-fleet-bridge@agent-fleet", "bridge.json")
}

func (a *ZCodeAdapter) loadBridge() (zcodeBridgeDescriptor, bool) {
	path := a.bridgeFilePath()
	f, err := os.Open(path)
	if err != nil {
		return zcodeBridgeDescriptor{}, false
	}
	defer f.Close()

	if runtime.GOOS != "windows" {
		info, serr := f.Stat()
		if serr != nil || info.Mode().Perm()&0o077 != 0 {
			return zcodeBridgeDescriptor{}, false
		}
	}

	data, err := io.ReadAll(io.LimitReader(f, 64*1024))
	if err != nil {
		return zcodeBridgeDescriptor{}, false
	}
	var desc zcodeBridgeDescriptor
	if err := json.Unmarshal(data, &desc); err != nil {
		return zcodeBridgeDescriptor{}, false
	}
	if !desc.Active || desc.Protocol != 1 || strings.TrimSpace(desc.Token) == "" {
		return zcodeBridgeDescriptor{}, false
	}
	u, err := url.Parse(desc.URL)
	if err != nil || u.Scheme != "http" || u.Hostname() != "127.0.0.1" || u.Port() == "" || u.User != nil || u.Path != "" || u.RawQuery != "" || u.Fragment != "" {
		return zcodeBridgeDescriptor{}, false
	}
	return desc, true
}

func (a *ZCodeAdapter) bridgeHealthy(ctx context.Context) bool {
	bridge, ok := a.loadBridge()
	if !ok {
		return false
	}
	resp, err := a.bridgeRequest(ctx, bridge, http.MethodGet, "/health", nil)
	if err != nil {
		return false
	}
	if okVal, exists := resp["ok"].(bool); exists {
		return okVal
	}
	status := strings.ToLower(extractString(resp, "status"))
	return status == "" || status == "ok" || status == "healthy"
}

func (a *ZCodeAdapter) bridgeHasSession(ctx context.Context, bridge zcodeBridgeDescriptor, nativeID string) bool {
	resp, err := a.bridgeRequest(ctx, bridge, http.MethodGet, "/sessions", nil)
	if err != nil {
		return false
	}
	for _, entry := range parseBridgeSessions(resp, nil) {
		if entry.NativeID == nativeID {
			return true
		}
	}
	return false
}

func (a *ZCodeAdapter) bridgeRequest(ctx context.Context, bridge zcodeBridgeDescriptor, method, reqPath string, payload any) (map[string]any, error) {
	if !strings.HasPrefix(reqPath, "/") || strings.HasPrefix(reqPath, "//") {
		return nil, errors.New("invalid zcode bridge path")
	}
	var body io.Reader
	if payload != nil {
		raw, err := json.Marshal(payload)
		if err != nil {
			return nil, err
		}
		body = bytes.NewReader(raw)
	}
	req, err := http.NewRequestWithContext(ctx, method, bridge.URL+reqPath, body)
	if err != nil {
		return nil, err
	}
	req.Header.Set("Authorization", "Bearer "+bridge.Token)
	req.Header.Set("Content-Type", "application/json")

	resp, err := a.httpClient.Do(req)
	if err != nil {
		return nil, fmt.Errorf("zcode bridge %s %s: %w", method, reqPath, err)
	}
	defer resp.Body.Close()

	rawBody, err := io.ReadAll(io.LimitReader(resp.Body, 4*1024*1024))
	if err != nil {
		return nil, fmt.Errorf("read zcode bridge response: %w", err)
	}
	var out map[string]any
	if len(bytes.TrimSpace(rawBody)) > 0 {
		if uerr := json.Unmarshal(rawBody, &out); uerr != nil {
			var arr []any
			if aerr := json.Unmarshal(rawBody, &arr); aerr == nil {
				out = map[string]any{"sessions": arr}
			} else {
				return nil, fmt.Errorf("decode zcode bridge JSON: %w", uerr)
			}
		}
	}
	if resp.StatusCode >= 400 {
		errMsg := extractString(out, "error", "message")
		if errMsg == "" {
			errMsg = fmt.Sprintf("HTTP %d", resp.StatusCode)
		}
		return nil, fmt.Errorf("zcode bridge error: %s", errMsg)
	}
	if out == nil {
		out = map[string]any{}
	}
	return out, nil
}

func (a *ZCodeAdapter) fetchBridgeMessages(ctx context.Context, bridge zcodeBridgeDescriptor, nativeID string) ([]protocol.TranscriptEvent, error) {
	var all []protocol.TranscriptEvent
	cursor := ""
	var seq int64

	for page := 0; page < zcodeMaxMessagePages; page++ {
		q := url.Values{}
		q.Set("session_id", nativeID)
		if cursor != "" {
			q.Set("cursor", cursor)
		}
		resp, err := a.bridgeRequest(ctx, bridge, http.MethodGet, "/messages?"+q.Encode(), nil)
		if err != nil {
			return nil, err
		}

		rawItems, _ := resp["messages"].([]any)
		if len(rawItems) == 0 {
			rawItems, _ = resp["items"].([]any)
		}
		for _, r := range rawItems {
			m, ok := r.(map[string]any)
			if !ok {
				continue
			}
			role := strings.ToLower(extractString(m, "role", "sender", "type"))
			kind := "assistant_message"
			switch role {
			case "user", "human", "user_message":
				kind = "user_message"
			case "thinking", "reasoning":
				kind = "thinking"
			case "tool_call":
				kind = "tool_call"
			case "tool_result":
				kind = "tool_result"
			}
			txt := extractString(m, "text", "content", "message")
			ts := parseTimestampAny(m["timestamp"])
			if ts.IsZero() {
				ts = parseTimestampAny(m["createdAt"])
			}
			seq++
			if kind == "tool_call" || kind == "tool_result" {
				all = append(all, newHistoricalEvent(nativeID, seq, kind, m, ts))
			} else if txt != "" {
				all = append(all, newHistoricalEvent(nativeID, seq, kind, map[string]any{"text": txt}, ts))
			}
		}

		next := extractString(resp, "nextCursor", "next_cursor")
		if next == "" || next == cursor {
			break
		}
		cursor = next
	}
	return all, nil
}

func parseBridgeSessions(resp map[string]any, projects []config.ProjectConfig) []protocol.SessionSyncEntry {
	rawList, _ := resp["sessions"].([]any)
	var out []protocol.SessionSyncEntry
	for _, r := range rawList {
		m, ok := r.(map[string]any)
		if !ok {
			continue
		}
		sid := extractString(m, "sessionId", "session_id", "id")
		if sid == "" {
			continue
		}
		workDir := extractString(m, "cwd", "workDir", "work_dir", "projectPath")
		title := extractString(m, "title", "name")
		if title == "" {
			title = "ZCode desktop " + sid
		}
		status := protocol.StatusIdle
		switch strings.ToLower(extractString(m, "status", "state")) {
		case "running", "busy", "streaming":
			status = protocol.StatusRunning
		case "error", "failed":
			status = protocol.StatusError
		}
		updatedAt := parseTimestampAny(m["updatedAt"])
		if updatedAt.IsZero() {
			updatedAt = parseTimestampAny(m["updated_at"])
		}
		if updatedAt.IsZero() {
			updatedAt = time.Now().UTC()
		}
		out = append(out, protocol.SessionSyncEntry{
			NativeID:       sid,
			Engine:         protocol.EngineZCode,
			Project:        matchProjectForWorkDir(workDir, projects),
			Title:          truncateTitle(protocol.RedactText(title), 120),
			Status:         status,
			Model:          extractString(m, "model"),
			Mode:           extractString(m, "mode", "permissionMode", "permission_mode"),
			CaptureQuality: "partial",
			WorkDir:        workDir,
			Capabilities: protocol.SessionCapabilities{
				Send:       true,
				Queue:      true,
				DiffReview: true,
			},
			UpdatedAt: updatedAt,
		})
	}
	return out
}

func parseZCodeRolloutFile(path string, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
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
		title = "ZCode session " + nativeID
	}
	normalizeSyncedEventSessionIDs(events, nativeID)

	return protocol.SessionSyncEntry{
		NativeID:       nativeID,
		Engine:         protocol.EngineZCode,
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
