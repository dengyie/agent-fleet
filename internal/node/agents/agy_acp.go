package agents

import (
	"context"
	"encoding/json"
	"errors"
	"io"
	"os"
	"os/exec"
	"strings"
	"sync"
	"time"
	"unicode"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

var agyACPAccountLeases [agyMaxSlot + 1]sync.Mutex

func agyACPPreviewEnabled() bool { return os.Getenv("AGF_AGY_ACP_PREVIEW") == "1" }

// runAGYACP is opt-in until the installed vendor/OS acceptance matrix passes.
// The selected native profile is never copied, rotated or retried via print.
func runAGYACP(ctx context.Context, opts RunOptions, emit EventEmitter) (res RunResult, err error) {
	res = RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir, AccountSlot: opts.AccountSlot}
	if opts.AccountSlot < 0 || opts.AccountSlot > agyMaxSlot || opts.RotationGroup != "" {
		return res, acpError("account_binding_required")
	}
	if ctx.Err() != nil {
		return res, ctx.Err()
	}
	if !agyACPAccountLeases[opts.AccountSlot].TryLock() {
		return res, acpError("account_busy")
	}
	defer agyACPAccountLeases[opts.AccountSlot].Unlock()
	var env []string
	var home, gemini string
	if opts.AccountSlot == 0 {
		env, home, err = buildAGYDefaultSlotEnv()
		if err == nil {
			gemini, err = agyDefaultGeminiDir()
		}
	} else {
		env, home, err = BuildAGYSlotEnv(opts.AccountSlot)
		if err == nil {
			gemini, err = AGYSlotGeminiDir(opts.AccountSlot)
		}
	}
	if err != nil {
		return res, acpError("profile_unavailable")
	}
	// Missing/unknown native authentication is a user action. Never initiate the
	// OAuth authenticate method here: that RPC may start a browser login flow.
	// Keyring-only default profiles remain gated until native acceptance exists.
	if logged, _ := inspectAGYSlotAuth(home); !logged {
		return res, acpError("native_auth_required")
	}
	cmd := exec.Command(ResolveAGYBinary(), "--gemini_dir", gemini, "acp")
	cmd.WaitDelay = time.Second
	cmd.Dir = opts.WorkDir
	cmd.Env = env
	prepareACPProcess(cmd)
	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return res, acpError("start_failed")
	}
	stdin, err := cmd.StdinPipe()
	if err != nil {
		_ = stdout.Close()
		return res, acpError("start_failed")
	}
	// Discard through os/exec's independent drain; never put stderr in events.
	cmd.Stderr = io.Discard
	if err = cmd.Start(); err != nil {
		_ = stdout.Close()
		_ = stdin.Close()
		return res, acpError("start_failed")
	}
	cleanup, err := ownACPProcess(cmd)
	if err != nil {
		_ = cmd.Process.Kill()
		_ = cmd.Wait()
		return res, acpError("process_ownership_failed")
	}
	tr := newACPTransport(stdout, stdin)
	defer func() { tr.Close(); cleanup(); _ = cmd.Wait() }()
	return runAGYACPTurn(ctx, tr, opts, emit)
}

func acpObject(raw json.RawMessage) bool {
	var v map[string]json.RawMessage
	return json.Unmarshal(raw, &v) == nil && v != nil
}

func validACPIdentity(id string) bool {
	if len(id) == 0 || len(id) > 256 || !utf8.ValidString(id) {
		return false
	}
	for _, r := range id {
		if unicode.IsSpace(r) || unicode.IsControl(r) {
			return false
		}
	}
	return true
}

type agyACPTurn struct {
	opts           RunOptions
	emit           EventEmitter
	sessionID      string
	seq            int64
	summary        string
	tools          map[string]string
	toolStates     map[string]string
	nativeRequests map[string]bool
}

func (t *agyACPTurn) event(kind string, payload map[string]any) {
	if t.emit == nil {
		return
	}
	t.seq++
	t.emit(newTranscriptEvent(t.opts.SessionID, t.seq, kind, payload, time.Now().UTC()))
}
func (t *agyACPTurn) text(kind, text string) {
	// Split only at UTF-8 boundaries. Tool fields are separately bounded below.
	text = protocol.RedactText(text)
	for len(text) > 0 {
		n := min(len(text), 8192)
		for n < len(text) && !utf8.RuneStart(text[n]) {
			n--
		}
		part := text[:n]
		text = text[n:]
		t.event(kind, map[string]any{"text": part})
		if kind == "assistant_delta" && len(t.summary) < 16*1024 {
			t.summary += part
			t.summary = acpBoundText(t.summary, 16*1024)
		}
	}
}
func acpBoundText(value string, limit int) string {
	if len(value) <= limit {
		return value
	}
	for limit > 0 && !utf8.RuneStart(value[limit]) {
		limit--
	}
	return value[:limit]
}
func acpVisibleValue(raw json.RawMessage) any {
	if len(raw) == 0 {
		return nil
	}
	clean := protocol.RedactJSON(raw)
	if len(clean) > 32*1024 {
		return map[string]any{"text": acpBoundText(string(clean), 8192), "truncated": true, "omitted_bytes": len(clean) - 8192}
	}
	var v any
	if json.Unmarshal(clean, &v) != nil {
		return nil
	}
	return v
}
func (t *agyACPTurn) handle(ctx context.Context, f acpFrame) (any, error) {
	if f.Method != "session/update" && f.Method != "session/request_permission" {
		return nil, nil
	}
	var p struct {
		SessionID string          `json:"sessionId"`
		Update    json.RawMessage `json:"update"`
		Options   []struct {
			ID   string `json:"optionId"`
			Name string `json:"name"`
		} `json:"options"`
		ToolCall struct {
			Title string `json:"title"`
		} `json:"toolCall"`
	}
	if json.Unmarshal(f.Params, &p) != nil || p.SessionID != t.sessionID || t.sessionID == "" {
		return nil, acpError("session_mismatch")
	}
	if f.Method == "session/request_permission" {
		if len(f.ID) == 0 || len(f.ID) > 258 || t.nativeRequests[string(f.ID)] || len(t.nativeRequests) >= 256 {
			return nil, acpError("invalid_permission")
		}
		t.nativeRequests[string(f.ID)] = true
		cancelled := map[string]any{"outcome": map[string]any{"outcome": "cancelled"}}
		if t.opts.RequestQuestion == nil || len(p.Options) == 0 || len(p.Options) > 16 {
			return cancelled, nil
		}
		req := protocol.QuestionRequestPayload{RequestID: uuid.NewString(), SessionID: t.opts.SessionID, CommandID: t.opts.CommandID, Header: "Agent permission", Prompt: protocol.RedactText(acpBoundText(p.ToolCall.Title, 512)), TimeoutSec: 300, CreatedAt: time.Now().UTC(), Delivery: "native_permission"}
		if req.Prompt == "" {
			req.Prompt = "Agent requests permission"
		}
		native := make(map[string]string)
		seenOptions := make(map[string]bool)
		for i, o := range p.Options {
			if !validACPIdentity(o.ID) || o.Name == "" || seenOptions[o.ID] {
				return nil, acpError("invalid_permission")
			}
			seenOptions[o.ID] = true
			id := string(rune('a' + i))
			native[id] = o.ID
			req.Options = append(req.Options, protocol.QuestionOption{ID: id, Label: protocol.RedactText(acpBoundText(o.Name, 160))})
		}
		answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
		defer cancel()
		ans, err := t.opts.RequestQuestion(answerCtx, req)
		if err != nil || answerCtx.Err() != nil || ans.Dismissed || ans.SessionID != req.SessionID || ans.RequestID != req.RequestID || ans.CommandID != req.CommandID || len(ans.SelectedOptionIDs) != 1 {
			return cancelled, nil
		}
		if ans.Answer != "" {
			allowedLabel := ""
			for _, o := range req.Options {
				if o.ID == ans.SelectedOptionIDs[0] {
					allowedLabel = o.Label
				}
			}
			if ans.Answer != allowedLabel {
				return cancelled, nil
			}
		}
		selected, ok := native[ans.SelectedOptionIDs[0]]
		if !ok {
			return cancelled, nil
		}
		return map[string]any{"outcome": map[string]any{"outcome": "selected", "optionId": selected}}, nil
	}
	if len(f.ID) > 0 {
		return nil, acpError("invalid_update")
	}
	var u struct {
		Kind      string          `json:"sessionUpdate"`
		Content   json.RawMessage `json:"content"`
		CallID    string          `json:"toolCallId"`
		Title     string          `json:"title"`
		Status    string          `json:"status"`
		RawInput  json.RawMessage `json:"rawInput"`
		RawOutput json.RawMessage `json:"rawOutput"`
		Entries   json.RawMessage `json:"entries"`
	}
	if json.Unmarshal(p.Update, &u) != nil {
		return nil, acpError("invalid_update")
	}
	switch u.Kind {
	case "agent_message_chunk", "agent_thought_chunk", "user_message_chunk":
		var c struct {
			Type string `json:"type"`
			Text string `json:"text"`
		}
		if json.Unmarshal(u.Content, &c) != nil {
			return nil, acpError("invalid_content")
		}
		if c.Type != "text" {
			return nil, nil
		}
		kind := "assistant_delta"
		if u.Kind == "agent_thought_chunk" {
			kind = "thinking"
		}
		if u.Kind == "user_message_chunk" {
			kind = "user_message"
		}
		t.text(kind, c.Text)
	case "tool_call", "tool_call_update":
		if !validACPIdentity(u.CallID) {
			return nil, acpError("invalid_tool")
		}
		id, known := t.tools[u.CallID]
		if !known {
			if u.Kind != "tool_call" || len(t.tools) >= 256 {
				return nil, acpError("unknown_tool")
			}
			id = uuid.NewString()
			t.tools[u.CallID] = id
		}
		switch u.Status {
		case "", "pending", "in_progress", "completed", "failed":
		default:
			return nil, acpError("invalid_tool_status")
		}
		if u.Status != "" {
			t.toolStates[u.CallID] = u.Status
		} else if !known {
			t.toolStates[u.CallID] = "pending"
		}
		kind := "tool_call"
		if u.Kind == "tool_call_update" {
			kind = "tool_update"
		}
		if u.Status == "completed" || u.Status == "failed" {
			kind = "tool_result"
		}
		payload := map[string]any{"call_id": id, "tool_name": protocol.RedactText(acpBoundText(u.Title, 256)), "status": u.Status}
		if len(u.RawInput) > 0 {
			payload["arguments"] = acpVisibleValue(u.RawInput)
		}
		if len(u.RawOutput) > 0 {
			payload["result"] = acpVisibleValue(u.RawOutput)
		} else if len(u.Content) > 0 {
			payload["result"] = acpVisibleValue(u.Content)
		}
		t.event(kind, payload)
	case "plan":
		t.event("plan_update", map[string]any{"plan": acpVisibleValue(u.Entries)})
		// Unknown extensions do not create generic questions, usage or hidden reasoning.
	}
	return nil, nil
}

func runAGYACPTurn(ctx context.Context, tr *acpTransport, opts RunOptions, emit EventEmitter) (res RunResult, err error) {
	defer func() {
		if err != nil && ctx.Err() != nil {
			err = ctx.Err()
		}
	}()
	res = RunResult{NativeID: opts.NativeID, WorkDir: opts.WorkDir, AccountSlot: opts.AccountSlot}
	if opts.AccountSlot < 0 || opts.AccountSlot > agyMaxSlot || strings.TrimSpace(opts.RotationGroup) != "" {
		return res, acpError("account_binding_required")
	}
	if opts.NativeID != "" && !validACPIdentity(opts.NativeID) {
		return res, acpError("invalid_session_identity")
	}
	turn := &agyACPTurn{opts: opts, emit: emit, sessionID: opts.NativeID, seq: opts.StartSeq, tools: make(map[string]string), toolStates: make(map[string]string), nativeRequests: make(map[string]bool)}
	runCtx, cancel := context.WithTimeout(context.WithoutCancel(ctx), 30*time.Minute)
	defer cancel()
	stopped := make(chan struct{})
	defer close(stopped)
	nativeID := make(chan string, 1)
	if opts.NativeID != "" {
		nativeID <- opts.NativeID
	}
	go func() {
		select {
		case <-ctx.Done():
			cancelCtx, stop := context.WithTimeout(context.Background(), 250*time.Millisecond)
			defer stop()
			select {
			case id := <-nativeID:
				_ = tr.Notify(cancelCtx, "session/cancel", map[string]string{"sessionId": id})
			default:
			}
			cancel()
			tr.Close()
		case <-stopped:
		}
	}()

	var earlyUpdates []acpFrame
	call := func(method string, params any, setup bool) (json.RawMessage, error) {
		callCtx := runCtx
		stop := func() {}
		if setup {
			callCtx, stop = context.WithTimeout(runCtx, 30*time.Second)
		}
		defer stop()
		return tr.Request(callCtx, method, params, func(f acpFrame) (any, error) {
			if method == "session/new" && turn.sessionID == "" && f.Method == "session/update" && len(f.ID) == 0 {
				if len(earlyUpdates) >= 8 {
					return nil, acpError("early_update_limit")
				}
				earlyUpdates = append(earlyUpdates, f)
				return nil, nil
			}
			return turn.handle(runCtx, f)
		})
	}
	raw, err := call("initialize", map[string]any{"protocolVersion": 1, "clientInfo": map[string]string{"name": "agent-fleet", "version": "6"}, "clientCapabilities": map[string]any{"fs": map[string]bool{"readTextFile": false, "writeTextFile": false}, "terminal": false}}, true)
	if err != nil {
		return res, err
	}
	var init acpInitializeResult
	if json.Unmarshal(raw, &init) != nil || init.ProtocolVersion != 1 {
		return res, acpError("protocol_version_unsupported")
	}
	params := map[string]any{"cwd": opts.WorkDir, "mcpServers": []any{}}
	method := "session/new"
	if opts.NativeID != "" {
		if !acpObject(init.AgentCapabilities.SessionCapabilities.Resume) {
			return res, acpError("resume_unsupported")
		}
		method = "session/resume"
		params["sessionId"] = opts.NativeID
	}
	raw, err = call(method, params, true)
	if err != nil {
		return res, err
	}
	var setup acpSessionSetup
	if json.Unmarshal(raw, &setup) != nil {
		return res, acpError("invalid_session")
	}
	if opts.NativeID != "" {
		if setup.SessionID != "" && setup.SessionID != opts.NativeID {
			return res, acpError("session_mismatch")
		}
		setup.SessionID = opts.NativeID
	}
	if !validACPIdentity(setup.SessionID) {
		return res, acpError("invalid_session_identity")
	}
	turn.sessionID = setup.SessionID
	for _, f := range earlyUpdates {
		if _, err = turn.handle(runCtx, f); err != nil {
			return res, err
		}
	}
	res.NativeID = setup.SessionID
	res.Model = setup.Models.Current
	if opts.NativeID == "" {
		nativeID <- setup.SessionID
	}
	for _, config := range []struct{ category, value string }{{"model", opts.Model}, {"mode", opts.Mode}, {"thought_level", opts.Effort}} {
		if config.value == "" {
			continue
		}
		method := ""
		params := map[string]any{"sessionId": turn.sessionID}
		matched := false
		for _, option := range setup.ConfigOptions {
			if option.Category != config.category || option.Type != "select" {
				continue
			}
			for _, v := range option.Options {
				if v.Value == config.value && validACPIdentity(option.ID) {
					matched = true
					method = "session/set_config_option"
					params["configId"] = option.ID
					params["value"] = config.value
					break
				}
			}
		}
		if !matched && config.category == "model" {
			for _, v := range setup.Models.Available {
				if v.ID == config.value {
					matched = true
					method = "session/set_model"
					params["modelId"] = config.value
				}
			}
		}
		if !matched && config.category == "mode" {
			for _, v := range setup.Modes.Available {
				if v.ID == config.value {
					matched = true
					method = "session/set_mode"
					params["modeId"] = config.value
				}
			}
		}
		if !matched {
			return res, acpError("configuration_unavailable")
		}
		if _, err = call(method, params, true); err != nil {
			return res, err
		}
		if config.category == "model" {
			res.Model = config.value
		}
	}
	turn.event("status", map[string]any{"status": "running", "model": res.Model})
	raw, err = call("session/prompt", map[string]any{"sessionId": turn.sessionID, "prompt": []any{map[string]string{"type": "text", "text": opts.Prompt}}}, false)
	res.Summary = protocol.RedactText(turn.summary)
	if ctx.Err() != nil {
		return res, ctx.Err()
	}
	if err != nil {
		return res, err
	}
	var result struct {
		StopReason string `json:"stopReason"`
	}
	if json.Unmarshal(raw, &result) != nil || result.StopReason != "end_turn" {
		return res, acpError("turn_incomplete")
	}
	settleCtx, stopSettle := context.WithTimeout(runCtx, 5*time.Minute)
	defer stopSettle()
	for {
		busy := false
		for _, state := range turn.toolStates {
			if state != "completed" && state != "failed" {
				busy = true
				break
			}
		}
		receiveCtx := settleCtx
		stopReceive := func() {}
		if !busy {
			receiveCtx, stopReceive = context.WithTimeout(settleCtx, 100*time.Millisecond)
		}
		receiveErr := tr.Receive(receiveCtx, func(f acpFrame) (any, error) { return turn.handle(settleCtx, f) })
		quietElapsed := errors.Is(receiveErr, context.DeadlineExceeded) && !busy && receiveCtx.Err() != nil && settleCtx.Err() == nil
		stopReceive()
		if receiveErr != nil {
			if ctx.Err() != nil {
				return res, ctx.Err()
			}
			if quietElapsed {
				break
			}
			return res, acpError("background_unsettled")
		}
	}
	res.Summary = protocol.RedactText(turn.summary)
	turn.event("status", map[string]any{"status": "idle"})
	return res, nil
}
