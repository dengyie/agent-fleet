package agents

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"sync/atomic"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (rt *agySessionRuntime) RunTurn(ctx context.Context, opts RunOptions, emit EventEmitter) (RunResult, *AGYTurnFailure, error) {
	rt.stopIdleTimer()

	res := RunResult{
		NativeID:    rt.nativeID,
		WorkDir:     opts.WorkDir,
		AccountSlot: rt.slot,
		Model:       rt.currentModel,
	}

	// Wait once for profile MCP servers on the first turn (cancellable).
	rt.mu.Lock()
	needMCPWait := !rt.mcpWaited && rt.logFile != ""
	rt.mu.Unlock()
	if needMCPWait {
		waitForAntigravityProfileMCPServers(ctx, rt.geminiHome, rt.logFile)
		if ctx.Err() != nil {
			return res, nil, ctx.Err()
		}
		rt.mu.Lock()
		rt.mcpWaited = true
		rt.mu.Unlock()
	}

	// Apply live model / mode / thought_level selection without restarting the process.
	if err := rt.applyTurnConfiguration(ctx, opts); err != nil {
		return res, nil, err
	}
	rt.mu.Lock()
	res.Model = rt.currentModel
	rt.mu.Unlock()

	turnState := &agyActiveTurnState{
		opts:           opts,
		emit:           emit,
		runtimeMode:    normalizeAGYRuntimeMode(opts.Mode),
		seq:            opts.StartSeq,
		tools:          make(map[string]string),
		toolStates:     make(map[string]string),
		nativeRequests: make(map[string]bool),
		updateSteps:    newAGYUpdateStepsTracker(),
		readRepair:     newAGYReadRepair(),
	}
	turnState.touch()

	rt.mu.Lock()
	rt.activeTurn = turnState
	rt.mu.Unlock()
	defer func() {
		rt.mu.Lock()
		if rt.activeTurn == turnState {
			rt.activeTurn = nil
		}
		rt.mu.Unlock()
	}()

	// Wire real mid-turn ACP active steer (agy >= 1.5.0 accepts concurrent session/prompt as steer).
	// Uses CallAsync so SteerSession proves wire delivery immediately without blocking on full turn completion.
	if opts.onLiveSteer != nil && antigravitySteersWithPrompt(rt.initResult) {
		opts.onLiveSteer(func(_ context.Context, steerText string) error {
			if !rt.IsAlive() {
				return acpError("transport_closed")
			}
			if !turnState.beginSteer() {
				return acpError("turn_complete")
			}
			turnState.touch()
			replyCh, steerErr := rt.conn.CallAsync("session/prompt", map[string]any{
				"sessionId": rt.nativeID,
				"prompt": []any{
					map[string]string{"type": "text", "text": steerText},
				},
			})
			if steerErr != nil {
				turnState.steerWG.Done()
				return steerErr
			}
			go func() {
				defer turnState.steerWG.Done()
				select {
				case <-replyCh:
					turnState.touch()
				case <-rt.conn.Closed():
				}
			}()
			return nil
		})
	}

	// Snapshot SQLite step baseline before prompt to detect silent upstream API failures (t3code TurnOutcome).
	outcomeWatcher := watchAGYPromptOutcome(rt.geminiHome, rt.nativeID)

	turnState.nextEvent("status", map[string]any{
		"status":     "running",
		"session_id": rt.nativeID,
		"model":      res.Model,
	})

	promptCtx, promptCancel := context.WithTimeout(context.WithoutCancel(ctx), agyACPPromptTimeout)
	defer promptCancel()

	promptDone := make(chan struct{})
	var inactivityTimedOut atomic.Bool
	go func() {
		select {
		case <-ctx.Done():
			notifyCtx, stopNotify := context.WithTimeout(context.Background(), 500*time.Millisecond)
			_ = rt.conn.Notify(notifyCtx, "session/cancel", map[string]string{"sessionId": rt.nativeID})
			stopNotify()
			// Give agy graceful time to answer the prompt with `cancelled` (t3code cancelBehavior: "wait-for-prompt").
			select {
			case <-promptDone:
			case <-time.After(agyACPCancelGrace):
				promptCancel()
				rt.Close()
			}
		case <-promptDone:
		}
	}()

	// Activity-aware 15-minute inactivity watchdog (mirrors t3code promptInactivityTimeout: "15 minutes").
	if inactivityLimit := agyACPPromptInactivityTimeout; inactivityLimit > 0 {
		go func() {
			checkInterval := min(inactivityLimit/4, 30*time.Second)
			if checkInterval < 10*time.Millisecond {
				checkInterval = 10 * time.Millisecond
			}
			ticker := time.NewTicker(checkInterval)
			defer ticker.Stop()
			for {
				select {
				case <-promptDone:
					return
				case <-ticker.C:
					if turnState.awaitingHuman.Load() > 0 || turnState.hasRunningTool() {
						turnState.touch()
						continue
					}
					last := time.Unix(0, turnState.lastActivity.Load())
					if time.Since(last) >= inactivityLimit {
						inactivityTimedOut.Store(true)
						notifyCtx, stopNotify := context.WithTimeout(context.Background(), 500*time.Millisecond)
						_ = rt.conn.Notify(notifyCtx, "session/cancel", map[string]string{"sessionId": rt.nativeID})
						stopNotify()
						promptCancel()
						rt.Close()
						return
					}
				}
			}
		}()
	}

	raw, callErr := rt.conn.Call(promptCtx, "session/prompt", map[string]any{
		"sessionId": rt.nativeID,
		"prompt": []any{
			map[string]string{"type": "text", "text": opts.Prompt},
		},
	})
	close(promptDone)

	// Wait briefly for any concurrent mid-turn steer prompts to settle before draining notifications.
	steerDone := make(chan struct{})
	go func() { turnState.closeSteersAndWait(); close(steerDone) }()
	select {
	case <-steerDone:
	case <-time.After(5 * time.Second):
	}

	// Drain any notifications queued before the prompt response so all deltas/tool results are emitted.
	drainCtx, drainCancel := context.WithTimeout(context.Background(), 2*time.Second)
	rt.conn.DrainNotifications(drainCtx)
	drainCancel()

	turnState.mu.Lock()
	res.Summary = protocol.RedactText(turnState.summary)
	res.TokensIn = turnState.tokensIn
	res.TokensOut = turnState.tokensOut
	res.CostUSD = turnState.costUSD
	turnState.mu.Unlock()

	if executedModel := readAntigravityExecutedModel(rt.geminiHome, rt.nativeID); executedModel != "" {
		res.Model = executedModel
	}

	if inactivityTimedOut.Load() {
		return res, nil, acpError("prompt_inactivity_timeout")
	}
	if ctx.Err() != nil {
		return res, nil, ctx.Err()
	}
	if callErr != nil {
		if isAntigravitySignInRequiredError(callErr) {
			return res, nil, acpError("native_auth_required")
		}
		if safeMsg := safeAGYErrorMessage(callErr); safeMsg != "" {
			return res, nil, errors.New(safeMsg)
		}
		return res, nil, callErr
	}

	var promptRes struct {
		StopReason string `json:"stopReason"`
	}
	if json.Unmarshal(raw, &promptRes) != nil {
		return res, nil, acpError("turn_incomplete")
	}

	// Mirror t3code's AntigravityTurnOutcome.ts: catch silent 429/QUOTA_EXHAUSTED/403/5xx disguised as end_turn.
	if failure := outcomeWatcher.Check(promptRes.StopReason, time.Now().UTC()); failure != nil {
		turnState.nextEvent("error", map[string]any{
			"class":            failure.Class,
			"code":             failure.Code,
			"message":          protocol.RedactText(failure.Message),
			"retryable":        failure.Retryable,
			"thread_broken":    failure.ThreadBroken,
			"reset_at":         failure.ResetAt,
			"verification_url": failure.VerificationURL,
		})
		return res, failure, failure
	}

	if promptRes.StopReason != "end_turn" && promptRes.StopReason != "" {
		if promptRes.StopReason == "cancelled" {
			return res, nil, context.Canceled
		}
		return res, nil, acpError("turn_incomplete")
	}

	turnState.nextEvent("status", map[string]any{
		"status":     string(protocol.StatusIdle),
		"session_id": rt.nativeID,
		"model":      res.Model,
	})
	return res, nil, nil
}

func (rt *agySessionRuntime) applyTurnConfiguration(ctx context.Context, opts RunOptions) error {
	rt.mu.Lock()
	cfgOpts := append([]acpConfigOption(nil), rt.configOptions...)
	curModel := rt.currentModel
	curMode := rt.currentMode
	availModels := rt.setup.Models.Available
	availModes := make([]string, 0, len(rt.setup.Modes.Available))
	for _, m := range rt.setup.Modes.Available {
		availModes = append(availModes, m.ID)
	}
	rt.mu.Unlock()

	callSetup := func(method string, params map[string]any) error {
		cCtx, cancel := context.WithTimeout(ctx, agyACPSetupTimeout)
		defer cancel()
		_, err := rt.conn.Call(cCtx, method, params)
		return err
	}

	// 1. Model selection (supports 1.4/1.5 configOptions, legacy 1.3 model IDs, and set_model fallback).
	if targetModel := strings.TrimSpace(opts.Model); targetModel != "" && !strings.EqualFold(targetModel, curModel) {
		applied := false
		for _, opt := range cfgOpts {
			if opt.ID != "model" && opt.Category != "model" {
				continue
			}
			choices := flattenACPConfigOptions(opt)
			listed := make([]string, 0, len(choices))
			matchedValue := ""
			for _, c := range choices {
				listed = append(listed, c.Value)
				if c.Value == targetModel {
					matchedValue = c.Value
					break
				}
			}
			if matchedValue == "" {
				for _, c := range choices {
					if strings.EqualFold(c.Value, targetModel) || strings.EqualFold(strings.TrimSpace(c.Name), targetModel) {
						matchedValue = c.Value
						break
					}
				}
			}
			if matchedValue == "" && legacyAntigravityFamily(listed, targetModel) != "" {
				matchedValue = targetModel
			}
			if matchedValue != "" {
				if !strings.EqualFold(matchedValue, curModel) {
					if err := callSetup("session/set_config_option", map[string]any{
						"sessionId": rt.nativeID,
						"configId":  opt.ID,
						"value":     matchedValue,
					}); err != nil {
						return err
					}
				}
				rt.mu.Lock()
				rt.currentModel = matchedValue
				rt.mu.Unlock()
				applied = true
				break
			}
		}
		if !applied && len(availModels) > 0 {
			matchedID := ""
			for _, m := range availModels {
				if m.ID == targetModel {
					matchedID = m.ID
					break
				}
			}
			if matchedID == "" {
				for _, m := range availModels {
					if strings.EqualFold(m.ID, targetModel) || strings.EqualFold(strings.TrimSpace(m.Name), targetModel) {
						matchedID = m.ID
						break
					}
				}
			}
			if matchedID != "" {
				if !strings.EqualFold(matchedID, curModel) {
					if err := callSetup("session/set_model", map[string]any{
						"sessionId": rt.nativeID,
						"modelId":   matchedID,
					}); err != nil {
						return err
					}
				}
				rt.mu.Lock()
				rt.currentModel = matchedID
				rt.mu.Unlock()
				applied = true
			}
		}
		if !applied && (len(cfgOpts) > 0 || len(availModels) > 0) {
			return acpError("configuration_unavailable")
		}
	}

	// 2. Session Mode selection (t3code rule: never send `yolo`/`auto_edit` directly to agy; keep in `default` and enforce client-side).
	if strings.TrimSpace(opts.Mode) != "" {
		// Collect available modes from configOptions or modes.availableModes.
		for _, opt := range cfgOpts {
			if opt.Category == "mode" {
				for _, c := range flattenACPConfigOptions(opt) {
					availModes = append(availModes, c.Value)
				}
			}
		}
		if sessionMode, shouldSet := antigravitySessionMode(opts.Mode, availModes); shouldSet && sessionMode != "" && sessionMode != curMode {
			applied := false
			for _, opt := range cfgOpts {
				if opt.Category != "mode" {
					continue
				}
				for _, c := range flattenACPConfigOptions(opt) {
					if c.Value == sessionMode && validACPIdentity(opt.ID) {
						if err := callSetup("session/set_config_option", map[string]any{
							"sessionId": rt.nativeID,
							"configId":  opt.ID,
							"value":     sessionMode,
						}); err != nil {
							return err
						}
						rt.mu.Lock()
						rt.currentMode = sessionMode
						rt.mu.Unlock()
						applied = true
						break
					}
				}
			}
			if !applied {
				for _, id := range availModes {
					if id == sessionMode {
						if err := callSetup("session/set_mode", map[string]any{
							"sessionId": rt.nativeID,
							"modeId":    sessionMode,
						}); err != nil {
							return err
						}
						rt.mu.Lock()
						rt.currentMode = sessionMode
						rt.mu.Unlock()
						applied = true
						break
					}
				}
			}
			if !applied && len(availModes) > 0 {
				return acpError("configuration_unavailable")
			}
		}
	}

	// 3. Effort / thought_level selection.
	if targetEffort := strings.TrimSpace(opts.Effort); targetEffort != "" {
		for _, opt := range cfgOpts {
			if opt.Category != "thought_level" {
				continue
			}
			for _, c := range flattenACPConfigOptions(opt) {
				if strings.EqualFold(c.Value, targetEffort) && validACPIdentity(opt.ID) {
					if err := callSetup("session/set_config_option", map[string]any{
						"sessionId": rt.nativeID,
						"configId":  opt.ID,
						"value":     c.Value,
					}); err != nil {
						return err
					}
					break
				}
			}
		}
	}
	return nil
}

func (rt *agySessionRuntime) handleNotification(f acpFrame) {
	if f.Method != "session/update" {
		return
	}
	var p acpSessionUpdateParams
	if json.Unmarshal(f.Params, &p) != nil || (rt.nativeID != "" && p.SessionID != rt.nativeID) {
		return
	}
	var u acpSessionUpdate
	if json.Unmarshal(p.Update, &u) != nil {
		return
	}

	// Keep live config/mode state updated even between turns.
	if u.Kind == "config_options_update" && len(u.ConfigOptions) > 0 {
		rt.mu.Lock()
		rt.configOptions = u.ConfigOptions
		for _, opt := range u.ConfigOptions {
			if (opt.ID == "model" || opt.Category == "model") && opt.CurrentValue != "" {
				rt.currentModel = opt.CurrentValue
			}
		}
		rt.mu.Unlock()
		return
	}
	if u.Kind == "current_mode_update" && u.CurrentModeID != "" {
		rt.mu.Lock()
		rt.currentMode = u.CurrentModeID
		rt.mu.Unlock()
		return
	}

	rt.mu.Lock()
	turn := rt.activeTurn
	rt.mu.Unlock()
	if turn == nil {
		return
	}

	rt.dispatchSessionUpdate(turn, p.SessionID, u)
}

func (rt *agySessionRuntime) dispatchSessionUpdate(turn *agyActiveTurnState, sessionID string, u acpSessionUpdate) {
	turn.touch()
	switch u.Kind {
	case "agent_message_chunk", "agent_thought_chunk", "user_message_chunk":
		var c struct {
			Type string `json:"type"`
			Text string `json:"text"`
		}
		if json.Unmarshal(u.Content, &c) != nil || c.Type != "text" {
			return
		}
		kind := "assistant_delta"
		if u.Kind == "agent_thought_chunk" {
			kind = "thinking"
		} else if u.Kind == "user_message_chunk" {
			kind = "user_message"
		}
		turn.emitText(kind, c.Text)

	case "tool_call", "tool_call_update":
		if !validACPIdentity(u.CallID) {
			return
		}
		// 1. Repair agy's subagent `client_view_file` bug.
		u = turn.readRepair.Repair(sessionID, u)

		// 2. Convert agy's `Run update_steps` tool calls into standard `plan_update` events.
		if intercepted, entries := turn.updateSteps.Intercept(sessionID, u); intercepted {
			if len(entries) > 0 {
				turn.nextEvent("plan_update", map[string]any{"plan": entries})
			}
			return
		}

		// 3. Normalize tool call fields (fix non-zero exitCode, extract command/cwd/subagent).
		norm := normalizeAntigravityToolCall(u)

		turn.mu.Lock()
		id, known := turn.tools[u.CallID]
		if !known {
			if len(turn.tools) >= 256 {
				turn.mu.Unlock()
				return
			}
			id = uuid.NewString()
			turn.tools[u.CallID] = id
		}
		if norm.Status != "" {
			turn.toolStates[u.CallID] = norm.Status
		} else if !known {
			turn.toolStates[u.CallID] = "pending"
		}
		turn.mu.Unlock()

		kind := "tool_call"
		if u.Kind == "tool_call_update" && known {
			kind = "tool_update"
		}
		if norm.Status == "completed" || norm.Status == "failed" {
			kind = "tool_result"
		}

		payload := map[string]any{
			"call_id":   id,
			"tool_name": norm.Title,
			"status":    norm.Status,
		}
		if norm.Kind != "" {
			payload["kind"] = norm.Kind
		}
		if norm.Command != "" {
			payload["command"] = norm.Command
		}
		if norm.Cwd != "" {
			payload["cwd"] = norm.Cwd
		}
		if norm.ExitCode != nil {
			payload["exit_code"] = *norm.ExitCode
		}
		if len(u.RawInput) > 0 {
			payload["arguments"] = sanitizeAGYToolPayload(u.RawInput)
		}
		if norm.Output != "" {
			payload["result"] = norm.Output
		} else if len(u.RawOutput) > 0 {
			payload["result"] = sanitizeAGYToolPayload(u.RawOutput)
		} else if len(u.Content) > 0 {
			payload["result"] = sanitizeAGYToolPayload(u.Content)
		}
		turn.nextEvent(kind, payload)

		if norm.IsSubagent && norm.Subagent != nil {
			turn.nextEvent("subagent", norm.Subagent)
		}

	case "plan":
		turn.nextEvent("plan_update", map[string]any{"plan": acpVisibleValue(u.Entries)})

	case "usage_update":
		var inTok, outTok int64
		var cost float64
		if u.InputTokens != nil {
			inTok = *u.InputTokens
		} else if u.PromptTokens != nil {
			inTok = *u.PromptTokens
		}
		if u.OutputTokens != nil {
			outTok = *u.OutputTokens
		} else if u.ResponseTokens != nil {
			outTok = *u.ResponseTokens
		}
		if len(u.Usage) > 0 {
			var um map[string]any
			if json.Unmarshal(u.Usage, &um) == nil {
				if inTok == 0 {
					inTok = extractInt64Any(um, "inputTokens", "input_tokens", "promptTokens", "prompt_tokens")
				}
				if outTok == 0 {
					outTok = extractInt64Any(um, "outputTokens", "output_tokens", "responseTokens", "response_tokens")
				}
			}
		}
		if len(u.Cost) > 0 {
			var cm struct {
				Amount float64 `json:"amount"`
			}
			if json.Unmarshal(u.Cost, &cm) == nil && cm.Amount > 0 {
				cost = cm.Amount
			}
		}
		if inTok > 0 || outTok > 0 || cost > 0 {
			turn.mu.Lock()
			turn.tokensIn += inTok
			turn.tokensOut += outTok
			turn.costUSD += cost
			turn.mu.Unlock()
			turn.nextEvent("usage", map[string]any{
				"tokens_in":  inTok,
				"tokens_out": outTok,
				"cost_usd":   cost,
			})
		}
	}
}

func (rt *agySessionRuntime) handleServerRequest(ctx context.Context, f acpFrame) (any, error) {
	rt.mu.Lock()
	turn := rt.activeTurn
	rt.mu.Unlock()

	switch f.Method {
	case "fs/read_text_file":
		var req acpReadTextFileParams
		if json.Unmarshal(f.Params, &req) != nil {
			return nil, &acpRPCError{Code: -32602, Message: "invalid fs/read_text_file params"}
		}
		allowedRoots := []string{rt.workDir}
		content, err := readAntigravityClientTextFile(rt.workDir, allowedRoots, req)
		if turn != nil {
			if sid, callID, completed := turn.readRepair.Attempted(req.Path, err == nil); completed {
				rt.dispatchSessionUpdate(turn, sid, acpSessionUpdate{
					Kind:   "tool_call_update",
					CallID: callID,
					Status: "completed",
				})
			}
		}
		if err != nil {
			return nil, err
		}
		return map[string]any{"content": content}, nil

	case "session/request_permission":
		return rt.handlePermissionRequest(ctx, turn, f)

	case "elicitation/create":
		return rt.handleElicitationRequest(ctx, turn, f)

	default:
		return nil, nil
	}
}

func (rt *agySessionRuntime) handlePermissionRequest(ctx context.Context, turn *agyActiveTurnState, f acpFrame) (any, error) {
	cancelled := map[string]any{"outcome": map[string]any{"outcome": "cancelled"}}
	var p acpRequestPermissionParams
	if json.Unmarshal(f.Params, &p) != nil || (rt.nativeID != "" && p.SessionID != rt.nativeID) {
		return nil, &acpRPCError{Code: -32602, Message: "session_mismatch"}
	}
	if turn == nil {
		return cancelled, nil
	}

	reqKey := string(f.ID)
	turn.mu.Lock()
	if len(f.ID) == 0 || len(f.ID) > 258 || turn.nativeRequests[reqKey] || len(turn.nativeRequests) >= 256 {
		turn.mu.Unlock()
		return nil, &acpRPCError{Code: -32602, Message: "invalid_permission"}
	}
	turn.nativeRequests[reqKey] = true
	turn.mu.Unlock()

	// Enforce live client permission policy (t3code pattern: yolo/auto-accept-edits with workspace containment).
	if antigravityPermissionDisposition(turn.runtimeMode, rt.workDir, p) == "allow" {
		if optID, ok := selectAllowOnceOption(p.Options); ok {
			return map[string]any{"outcome": map[string]any{"outcome": "selected", "optionId": optID}}, nil
		}
	}

	if turn.opts.RequestQuestion == nil || len(p.Options) == 0 || len(p.Options) > 16 {
		return cancelled, nil
	}

	isUserInput := isAntigravityUserInputRequest(p)
	header := "Agent permission"
	delivery := "native_permission"
	prompt := antigravityApprovalPrompt(p)
	if isUserInput {
		header = "Question"
		delivery = "native_question"
		prompt = strings.TrimSpace(p.ToolCall.Title)
		if prompt == "" {
			prompt = "Choose an option."
		}
	} else if prompt == "" {
		prompt = "Agent requests permission"
	}

	req := protocol.QuestionRequestPayload{
		RequestID:  uuid.NewString(),
		SessionID:  turn.opts.SessionID,
		CommandID:  turn.opts.CommandID,
		Header:     header,
		Prompt:     protocol.RedactText(acpBoundText(prompt, 512)),
		TimeoutSec: 300,
		CreatedAt:  time.Now().UTC(),
		Delivery:   delivery,
	}

	native := make(map[string]string, len(p.Options))
	seenOptions := make(map[string]bool, len(p.Options))
	for i, o := range p.Options {
		if !validACPIdentity(o.OptionID) || strings.TrimSpace(o.Name) == "" || seenOptions[o.OptionID] {
			return nil, &acpRPCError{Code: -32602, Message: "invalid_permission"}
		}
		seenOptions[o.OptionID] = true
		id := string(rune('a' + i))
		native[id] = o.OptionID
		qOpt := protocol.QuestionOption{
			ID:    id,
			Label: protocol.RedactText(acpBoundText(o.Name, 160)),
		}
		if warn := antigravitySecurityWarning(o); warn != "" {
			qOpt.Description = protocol.RedactText(warn)
		}
		req.Options = append(req.Options, qOpt)
	}

	answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
	defer cancel()
	turn.awaitingHuman.Add(1)
	ans, err := turn.opts.RequestQuestion(answerCtx, req)
	turn.awaitingHuman.Add(-1)
	turn.touch()
	if err != nil || answerCtx.Err() != nil || ans.Dismissed ||
		ans.SessionID != req.SessionID || ans.RequestID != req.RequestID || ans.CommandID != req.CommandID ||
		len(ans.SelectedOptionIDs) != 1 {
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

func (rt *agySessionRuntime) handleElicitationRequest(ctx context.Context, turn *agyActiveTurnState, f acpFrame) (any, error) {
	declined := map[string]any{"action": "cancel"}
	var params acpElicitationParams
	if json.Unmarshal(f.Params, &params) != nil {
		return declined, nil
	}
	if turn == nil || turn.opts.RequestQuestion == nil {
		return declined, nil
	}
	fields, ok := extractAntigravityElicitationFields(params)
	if !ok {
		return declined, nil
	}

	content := make(map[string]any, len(fields))
	for i, field := range fields {
		req := protocol.QuestionRequestPayload{
			RequestID:     uuid.NewString(),
			SessionID:     turn.opts.SessionID,
			CommandID:     turn.opts.CommandID,
			Header:        fmt.Sprintf("Question %d", i+1),
			Prompt:        protocol.RedactText(acpBoundText(field.Title, 512)),
			Options:       field.Options,
			AllowFreeform: field.AllowOther,
			TimeoutSec:    300,
			CreatedAt:     time.Now().UTC(),
			Delivery:      "native_question",
		}
		answerCtx, cancel := context.WithTimeout(ctx, 5*time.Minute)
		turn.awaitingHuman.Add(1)
		ans, err := turn.opts.RequestQuestion(answerCtx, req)
		turn.awaitingHuman.Add(-1)
		turn.touch()
		ctxErr := answerCtx.Err()
		cancel()
		if err != nil || ctxErr != nil || ans.Dismissed ||
			ans.SessionID != req.SessionID || ans.RequestID != req.RequestID {
			return declined, nil
		}
		if field.MultiSelect {
			knownVals := make(map[string]bool, len(field.Options))
			for _, o := range field.Options {
				knownVals[o.ID] = true
			}
			var selected, extra []string
			for _, id := range ans.SelectedOptionIDs {
				if knownVals[id] {
					selected = append(selected, id)
				} else if strings.TrimSpace(id) != "" {
					extra = append(extra, id)
				}
			}
			if strings.TrimSpace(ans.Answer) != "" && !knownVals[ans.Answer] {
				extra = append(extra, strings.TrimSpace(ans.Answer))
			}
			if len(selected) > 0 {
				content[field.ID] = selected
			}
			if len(extra) > 0 && field.AllowOther {
				content[field.ID+"_other"] = strings.Join(extra, "\n")
			}
		} else {
			if len(ans.SelectedOptionIDs) > 0 {
				content[field.ID] = ans.SelectedOptionIDs[0]
			} else if strings.TrimSpace(ans.Answer) != "" {
				if field.AllowOther && len(field.Options) > 0 {
					content[field.ID+"_other"] = strings.TrimSpace(ans.Answer)
				} else {
					content[field.ID] = strings.TrimSpace(ans.Answer)
				}
			}
		}
	}
	if len(content) == 0 {
		return declined, nil
	}
	return map[string]any{"action": "accept", "content": content}, nil
}

func extractInt64Any(m map[string]any, keys ...string) int64 {
	for _, k := range keys {
		if v, ok := m[k]; ok && v != nil {
			switch n := v.(type) {
			case float64:
				return int64(n)
			case int64:
				return n
			case int:
				return int64(n)
			}
		}
	}
	return 0
}

// runAGYACP executes a turn via the persistent t3code-mode AGY ACP runtime pool.
// Used directly by AGYAdapter.StartOrSend (default path).
