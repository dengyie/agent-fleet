package agents

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"os/exec"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func isApprovalApproved(dec protocol.ApprovalDecisionArgs) bool {
	if dec.Approved {
		return true
	}
	switch strings.ToLower(strings.TrimSpace(dec.Reason)) {
	case "approve", "approved", "allow", "allow_once", "yes":
		return true
	case "deny", "denied", "reject", "no":
		return false
	default:
		return false
	}
}

func maybeHandleStreamApproval(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any) bool {
	if len(rawObj) == 0 {
		return false
	}
	evType := strings.ToLower(strings.TrimSpace(extractString(rawObj, "type", "event")))
	switch evType {
	case "permission_request", "approval_request", "control_request", "exec_approval_request", "approval_required":
	default:
		return false
	}
	if opts.Engine == protocol.EngineAGY {
		return false
	}
	if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" {
		reqObj, _ := rawObj["request"].(map[string]any)
		subtype := strings.ToLower(strings.TrimSpace(extractString(reqObj, "subtype")))
		if subtype == "request_user_dialog" {
			// Claude Code uses this control request for AskUserQuestion. Leave it
			// to maybeHandleStreamQuestion below instead of rejecting it as an
			// unsupported permission-control subtype.
			return false
		}
		if subtype != "can_use_tool" {
			if requestID := extractString(rawObj, "request_id", "requestId", "id"); requestID != "" && stdin != nil {
				writeClaudeControlResponse(stdin, requestID, nil, fmt.Sprintf("unsupported control request subtype %q", subtype))
				return true
			}
			return false
		}
	}
	if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" && opts.RequestApproval == nil {
		reqObj, _ := rawObj["request"].(map[string]any)
		requestID := extractString(rawObj, "request_id", "requestId", "id")
		permission := map[string]any{
			"behavior": "deny", "message": ErrApprovalDenied.Error(),
			"toolUseID": extractString(reqObj, "tool_use_id", "toolUseID"),
		}
		if requestID != "" && stdin != nil {
			writeClaudeControlResponse(stdin, requestID, permission, "")
			return true
		}
		return false
	}
	if opts.RequestApproval == nil {
		return false
	}

	reqObj := rawObj
	if nested, ok := rawObj["request"].(map[string]any); ok && nested != nil {
		reqObj = nested
	} else if nested, ok := rawObj["payload"].(map[string]any); ok && nested != nil {
		reqObj = nested
	}

	requestID := extractString(rawObj, "request_id", "requestId", "id", "call_id")
	if requestID == "" {
		requestID = extractString(reqObj, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = uuid.NewString()
	}

	tool := extractString(reqObj, "tool", "tool_name", "name")
	if tool == "" {
		tool = extractString(rawObj, "tool", "tool_name", "name")
	}
	if tool == "" {
		tool = string(opts.Engine)
	}

	command := extractString(reqObj, "command", "cmd")
	if command == "" {
		command = extractString(rawObj, "command", "cmd")
	}

	var argsRaw json.RawMessage
	for _, candidate := range []any{reqObj["args"], reqObj["input"], reqObj["arguments"], rawObj["args"], rawObj["input"], rawObj["arguments"]} {
		if candidate == nil {
			continue
		}
		if raw, merr := json.Marshal(candidate); merr == nil && len(raw) > 0 && string(raw) != "null" {
			argsRaw = protocol.RedactJSON(raw)
			if command == "" {
				if argMap, ok := candidate.(map[string]any); ok {
					command = extractString(argMap, "command", "cmd", "path", "file_path")
				}
			}
			break
		}
	}

	summary := extractString(reqObj, "summary", "message", "description", "reason")
	if summary == "" {
		summary = extractString(rawObj, "summary", "message", "description", "reason")
	}
	if summary == "" {
		if command != "" {
			summary = fmt.Sprintf("Approve %s: %s", tool, truncateTitle(command, 160))
		} else {
			summary = fmt.Sprintf("Approve %s tool execution", tool)
		}
	}

	riskLevel := strings.ToLower(strings.TrimSpace(extractString(reqObj, "risk_level", "riskLevel", "risk")))
	if riskLevel == "" {
		riskLevel = strings.ToLower(strings.TrimSpace(extractString(rawObj, "risk_level", "riskLevel", "risk")))
	}
	switch riskLevel {
	case "low", "medium", "high":
	default:
		riskLevel = "medium"
	}

	req := protocol.ApprovalRequestPayload{
		RequestID: requestID,
		SessionID: opts.SessionID,
		ToolName:  tool,
		Tool:      tool,
		Command:   protocol.RedactText(command),
		Summary:   protocol.RedactText(summary),
		RiskLevel: riskLevel,
		Input:     argsRaw,
		Args:      argsRaw,
	}

	dec, err := opts.RequestApproval(ctx, req)
	approved := err == nil && isApprovalApproved(dec)
	decision := "deny"
	if approved {
		decision = "allow"
	}

	if stdin != nil {
		var response any
		if opts.Engine == protocol.EngineClaudeCode && evType == "control_request" &&
			strings.EqualFold(extractString(reqObj, "subtype"), "can_use_tool") {
			toolUseID := extractString(reqObj, "tool_use_id", "toolUseID")
			permission := map[string]any{"behavior": "allow", "toolUseID": toolUseID}
			if !approved {
				message := strings.TrimSpace(dec.Reason)
				if err != nil {
					message = err.Error()
				}
				if message == "" {
					message = ErrApprovalDenied.Error()
				}
				permission = map[string]any{
					"behavior":  "deny",
					"message":   protocol.RedactText(message),
					"toolUseID": toolUseID,
				}
			}
			writeClaudeControlResponse(stdin, req.RequestID, permission, "")
			return true
		} else {
			response = map[string]any{
				"type":       "approval_decision",
				"request_id": req.RequestID,
				"decision":   decision,
				"approved":   approved,
				"reason":     protocol.RedactText(dec.Reason),
			}
		}
		respBytes, merr := json.Marshal(response)
		if merr == nil {
			_, _ = stdin.Write(append(respBytes, '\n'))
		}
	}
	return true
}

func writeClaudeControlResponse(stdin io.Writer, requestID string, result map[string]any, errorMessage string) {
	var response any
	if errorMessage != "" {
		response = map[string]any{
			"type": "control_response",
			"response": map[string]any{
				"subtype": "error", "request_id": requestID,
				"error": protocol.RedactText(errorMessage),
			},
		}
	} else {
		if result == nil {
			result = map[string]any{}
		}
		response = map[string]any{
			"type": "control_response",
			"response": map[string]any{
				"subtype": "success", "request_id": requestID, "response": result,
			},
		}
	}
	respBytes, err := json.Marshal(response)
	if err == nil {
		_, _ = stdin.Write(append(respBytes, '\n'))
	}
}

func maybeHandleStreamQuestion(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any) bool {
	if len(rawObj) == 0 {
		return false
	}

	evType := strings.ToLower(strings.TrimSpace(extractString(rawObj, "type", "event", "kind")))
	if opts.Engine == protocol.EngineAGY {
		return false
	}
	if opts.Engine == protocol.EngineClaudeCode {
		return maybeHandleClaudeUserDialog(ctx, opts, stdin, rawObj, evType)
	}
	isToolQuestion := false
	switch evType {
	case "question_request", "user_question", "ask_user_question", "input_request":
	case "tool_call", "tool_use":
		toolName := extractString(rawObj, "tool_name", "tool", "name")
		if !strings.EqualFold(toolName, "AskUserQuestion") && !strings.EqualFold(toolName, "ask_user_question") {
			return false
		}
		isToolQuestion = true
	default:
		return false
	}

	reqObj := rawObj
	for _, key := range []string{"request", "payload", "question", "input", "arguments"} {
		if m := coerceObjectMap(rawObj[key]); m != nil {
			reqObj = m
			break
		}
	}

	qItem := reqObj
	if questions, ok := reqObj["questions"].([]any); ok && len(questions) > 0 {
		if first, ok := questions[0].(map[string]any); ok && first != nil {
			qItem = first
		}
	}

	requestID := extractString(rawObj, "request_id", "requestId", "id", "call_id")
	if requestID == "" {
		requestID = extractString(reqObj, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = extractString(qItem, "request_id", "requestId", "id", "call_id")
	}
	if requestID == "" {
		requestID = uuid.NewString()
	}

	prompt := extractString(qItem, "prompt", "question", "text", "message")
	if prompt == "" {
		prompt = extractString(reqObj, "prompt", "question", "text", "message")
	}
	if prompt == "" {
		prompt = extractString(rawObj, "prompt", "question", "text", "message")
	}
	if isToolQuestion && prompt == "" {
		return false
	}

	header := extractString(qItem, "header", "title", "label")
	if header == "" {
		header = extractString(reqObj, "header", "title", "label")
	}
	if header == "" {
		header = extractString(rawObj, "header", "title", "label")
	}
	if prompt == "" {
		prompt = header
		if prompt == "" {
			prompt = "Input requested"
		}
	}

	options := extractQuestionOptions(qItem, reqObj, rawObj)
	multiSelect := extractBoolDefault(false, qItem, reqObj, rawObj, "multi_select", "multiSelect")
	allowFreeform, hasAllowFreeform := extractOptionalBool(qItem, reqObj, rawObj, "allow_freeform", "allowFreeform")
	if !hasAllowFreeform && len(options) == 0 {
		allowFreeform = true
	}

	req := protocol.QuestionRequestPayload{
		RequestID:     requestID,
		SessionID:     opts.SessionID,
		CommandID:     opts.CommandID,
		Header:        protocol.RedactText(header),
		Prompt:        protocol.RedactText(prompt),
		Options:       options,
		MultiSelect:   multiSelect,
		AllowFreeform: allowFreeform,
		CreatedAt:     time.Now().UTC(),
	}

	var ans protocol.QuestionAnswerArgs
	var err error
	if opts.RequestQuestion == nil {
		ans = protocol.QuestionAnswerArgs{Dismissed: true}
		err = ErrQuestionDismissed
	} else {
		ans, err = opts.RequestQuestion(ctx, req)
	}
	dismissed := ans.Dismissed || errors.Is(err, ErrQuestionDismissed) || errors.Is(err, ErrQuestionTimedOut)
	if err != nil && !errors.Is(err, ErrQuestionDismissed) && !errors.Is(err, ErrQuestionTimedOut) {
		return true
	}

	if stdin != nil {
		selected := ans.SelectedOptionIDs
		if selected == nil {
			selected = []string{}
		}
		respBytes, merr := json.Marshal(map[string]any{
			"type":                "question_answer",
			"request_id":          req.RequestID,
			"answer":              protocol.RedactText(ans.Answer),
			"selected_option_ids": selected,
			"dismissed":           dismissed,
		})
		if merr == nil {
			_, _ = stdin.Write(append(respBytes, '\n'))
		}
	}
	return true
}

func maybeHandleClaudeUserDialog(ctx context.Context, opts RunOptions, stdin io.Writer, rawObj map[string]any, evType string) bool {
	if evType != "control_request" {
		return false
	}
	reqObj, _ := rawObj["request"].(map[string]any)
	if reqObj == nil || !strings.EqualFold(extractString(reqObj, "subtype"), "request_user_dialog") {
		return false
	}
	requestID := extractString(rawObj, "request_id", "requestId", "id")
	if requestID == "" || stdin == nil {
		return true
	}
	cancel := func() {
		writeClaudeControlResponse(stdin, requestID, map[string]any{"behavior": "cancelled"}, "")
	}
	if !strings.EqualFold(extractString(reqObj, "dialog_kind"), "AskUserQuestionPermissionDialog") {
		cancel()
		return true
	}
	if opts.RequestQuestion == nil {
		cancel()
		return true
	}
	payload, _ := reqObj["payload"].(map[string]any)
	questions, _ := payload["questions"].([]any)
	if len(questions) != 1 {
		cancel()
		return true
	}
	question, _ := questions[0].(map[string]any)
	if question == nil {
		cancel()
		return true
	}
	prompt := strings.TrimSpace(extractString(question, "question"))
	header := strings.TrimSpace(extractString(question, "header"))
	if prompt == "" {
		cancel()
		return true
	}
	options := extractQuestionOptions(question)
	if len(options) == 0 || len(options) > 4 {
		cancel()
		return true
	}
	request := protocol.QuestionRequestPayload{
		RequestID:     requestID,
		SessionID:     opts.SessionID,
		CommandID:     opts.CommandID,
		Header:        protocol.RedactText(header),
		Prompt:        protocol.RedactText(prompt),
		Options:       options,
		AllowFreeform: true,
		CreatedAt:     time.Now().UTC(),
	}
	answer, err := opts.RequestQuestion(ctx, request)
	if err != nil || answer.Dismissed || ctx.Err() != nil {
		cancel()
		return true
	}
	selected := make(map[string]struct{}, len(answer.SelectedOptionIDs))
	for _, id := range answer.SelectedOptionIDs {
		selected[id] = struct{}{}
	}
	answerText := strings.TrimSpace(answer.Answer)
	if answerText == "" {
		for _, option := range options {
			if _, ok := selected[option.ID]; ok {
				answerText = option.Label
				break
			}
		}
	}
	if answerText == "" {
		cancel()
		return true
	}
	result := map[string]any{
		"behavior": "completed",
		"result": map[string]any{
			"questions": []any{map[string]any{
				"question": request.Prompt,
				"header":   request.Header,
				"options":  options,
			}},
			"answers": map[string]string{request.Prompt: protocol.RedactText(answerText)},
		},
	}
	writeClaudeControlResponse(stdin, requestID, result, "")
	return true
}

func coerceObjectMap(v any) map[string]any {
	switch x := v.(type) {
	case map[string]any:
		return x
	case string:
		trimmed := strings.TrimSpace(x)
		if strings.HasPrefix(trimmed, "{") {
			var out map[string]any
			if json.Unmarshal([]byte(trimmed), &out) == nil {
				return out
			}
		}
	}
	return nil
}

func extractQuestionOptions(sources ...map[string]any) []protocol.QuestionOption {
	var rawList []any
	for _, src := range sources {
		if src == nil {
			continue
		}
		for _, key := range []string{"options", "choices"} {
			if list, ok := src[key].([]any); ok && len(list) > 0 {
				rawList = list
				break
			}
		}
		if len(rawList) > 0 {
			break
		}
	}
	if len(rawList) == 0 {
		return nil
	}
	out := make([]protocol.QuestionOption, 0, len(rawList))
	for i, item := range rawList {
		switch x := item.(type) {
		case string:
			label := protocol.RedactText(strings.TrimSpace(x))
			if label == "" {
				continue
			}
			out = append(out, protocol.QuestionOption{
				ID:    label,
				Label: label,
			})
		case map[string]any:
			label := extractString(x, "label", "title", "name", "text", "value")
			id := extractString(x, "id", "value", "key")
			desc := extractString(x, "description", "detail", "hint")
			if label == "" && id == "" {
				continue
			}
			if label == "" {
				label = id
			}
			if id == "" {
				id = label
				if id == "" {
					id = fmt.Sprintf("opt-%d", i+1)
				}
			}
			out = append(out, protocol.QuestionOption{
				ID:          id,
				Label:       protocol.RedactText(label),
				Description: protocol.RedactText(desc),
			})
		}
	}
	return out
}

func extractOptionalBool(m1, m2, m3 map[string]any, keys ...string) (bool, bool) {
	for _, m := range []map[string]any{m1, m2, m3} {
		if m == nil {
			continue
		}
		for _, k := range keys {
			if v, ok := m[k]; ok {
				if b, isBool := v.(bool); isBool {
					return b, true
				}
			}
		}
	}
	return false, false
}

func extractBoolDefault(def bool, m1, m2, m3 map[string]any, keys ...string) bool {
	if b, ok := extractOptionalBool(m1, m2, m3, keys...); ok {
		return b
	}
	return def
}

type lockedWriter struct {
	mu sync.Mutex
	w  io.Writer
}

func (lw *lockedWriter) Write(p []byte) (int, error) {
	lw.mu.Lock()
	defer lw.mu.Unlock()
	return lw.w.Write(p)
}

// streamCLI executes a CLI binary, feeding each trimmed non-empty stdout line to onLine.
// Uses bufio.Reader so arbitrarily large JSON lines never trigger bufio.ErrTooLong.
func streamCLI(ctx context.Context, bin string, args []string, workDir string, env []string, onLine func(line []byte)) (string, error) {
	return streamCLIWithStdin(ctx, bin, args, workDir, env, false, func(line []byte, _ io.Writer) {
		if onLine != nil {
			onLine(line)
		}
	})
}

func streamCLIWithStdin(ctx context.Context, bin string, args []string, workDir string, env []string, enableStdin bool, onLine func(line []byte, stdin io.Writer)) (string, error) {
	return streamCLIWithLiveStdin(ctx, bin, args, workDir, env, enableStdin, nil, onLine)
}

func streamCLIWithLiveStdin(
	ctx context.Context,
	bin string,
	args []string,
	workDir string,
	env []string,
	enableStdin bool,
	onLiveStdin func(io.Writer),
	onLine func(line []byte, stdin io.Writer),
) (string, error) {
	return streamCLIWithLiveStdinInput(ctx, bin, args, workDir, env, enableStdin, nil, false, onLiveStdin, onLine)
}

func streamCLIWithLiveStdinInput(
	ctx context.Context,
	bin string,
	args []string,
	workDir string,
	env []string,
	enableStdin bool,
	initialInput []byte,
	closeStdinOnResult bool,
	onLiveStdin func(io.Writer),
	onLine func(line []byte, stdin io.Writer),
) (string, error) {
	cmd := exec.CommandContext(ctx, bin, args...)
	procutil.PrepareProcessGroup(cmd)
	procutil.HideConsoleWindow(cmd)
	if workDir != "" {
		cmd.Dir = workDir
	}
	if len(env) > 0 {
		cmd.Env = env
	}

	var stdinPipe io.WriteCloser
	var stdinWriter io.Writer
	if enableStdin {
		sp, err := cmd.StdinPipe()
		if err != nil {
			return "", fmt.Errorf("stdin pipe: %w", err)
		}
		stdinPipe = sp
		stdinWriter = &lockedWriter{w: sp}
	}

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		if stdinPipe != nil {
			_ = stdinPipe.Close()
		}
		return "", fmt.Errorf("stdout pipe: %w", err)
	}
	var stderrBuf cappedBuffer
	stderrBuf.limit = maxStderrBytes
	cmd.Stderr = &stderrBuf

	if err := cmd.Start(); err != nil {
		if stdinPipe != nil {
			_ = stdinPipe.Close()
		}
		return "", fmt.Errorf("start %s: %w", bin, err)
	}
	cleanupTree := procutil.AttachProcessTree(cmd)
	defer cleanupTree()

	if stdinWriter != nil && len(initialInput) > 0 {
		if _, err := stdinWriter.Write(initialInput); err != nil {
			_ = stdinPipe.Close()
			_ = cmd.Wait()
			return stderrBuf.String(), fmt.Errorf("write %s initial stdin: %w", bin, err)
		}
	}

	if stdinWriter != nil && onLiveStdin != nil {
		onLiveStdin(stdinWriter)
		defer onLiveStdin(nil)
	}

	const maxCLILineBytes = 4 << 20
	reader := bufio.NewReaderSize(stdout, 64*1024)
	for {
		var lineBuf []byte
		truncated := false
		var readErr error
		for {
			fragment, ferr := reader.ReadSlice('\n')
			if errors.Is(ferr, bufio.ErrBufferFull) {
				if len(lineBuf) < maxCLILineBytes {
					remaining := maxCLILineBytes - len(lineBuf)
					if len(fragment) > remaining {
						lineBuf = append(lineBuf, fragment[:remaining]...)
						truncated = true
					} else {
						lineBuf = append(lineBuf, fragment...)
					}
				} else {
					truncated = true
				}
				continue
			}
			if len(lineBuf) < maxCLILineBytes {
				remaining := maxCLILineBytes - len(lineBuf)
				if len(fragment) > remaining {
					lineBuf = append(lineBuf, fragment[:remaining]...)
					truncated = true
				} else {
					lineBuf = append(lineBuf, fragment...)
				}
			} else {
				truncated = true
			}
			readErr = ferr
			break
		}
		trimmed := bytes.TrimSpace(lineBuf)
		if !truncated && len(trimmed) > 0 && onLine != nil {
			onLine(trimmed, stdinWriter)
		}
		if stdinPipe != nil && closeStdinOnResult && isCLIStreamResult(trimmed) {
			// Stream-json CLIs can stay open for another stdin message after
			// emitting the completed turn. This adapter owns one Hub turn per
			// process, so close the input side at the terminal result to let the
			// CLI exit and release the active-turn handle.
			_ = stdinPipe.Close()
			stdinPipe = nil
			stdinWriter = nil
			if onLiveStdin != nil {
				onLiveStdin(nil)
			}
		}
		if readErr != nil {
			if stdinPipe != nil {
				_ = stdinPipe.Close()
			}
			if !errors.Is(readErr, io.EOF) {
				_ = cmd.Wait()
				return stderrBuf.String(), fmt.Errorf("read %s stdout: %w", bin, readErr)
			}
			break
		}
	}

	if stdinPipe != nil {
		_ = stdinPipe.Close()
	}
	if err := cmd.Wait(); err != nil {
		errText := strings.TrimSpace(stderrBuf.String())
		if errText != "" {
			return errText, fmt.Errorf("%s failed: %w: %s", bin, err, protocol.RedactText(errText))
		}
		return "", fmt.Errorf("%s failed: %w", bin, err)
	}
	return strings.TrimSpace(stderrBuf.String()), nil
}

func isCLIStreamResult(line []byte) bool {
	var event struct {
		Type string `json:"type"`
		Kind string `json:"kind"`
	}
	if json.Unmarshal(line, &event) != nil {
		return false
	}
	for _, value := range []string{event.Type, event.Kind} {
		switch strings.ToLower(strings.TrimSpace(value)) {
		case "result", "turn.completed", "turn_result":
			return true
		}
	}
	return false
}

func streamJSONUserPrompt(prompt string) []byte {
	message := map[string]any{
		"type":       "user",
		"session_id": "",
		"message": map[string]any{
			"role":    "user",
			"content": []any{map[string]any{"type": "text", "text": prompt}},
		},
		"parent_tool_use_id": nil,
	}
	data, _ := json.Marshal(message)
	return data
}

type cappedBuffer struct {
	buf   bytes.Buffer
	limit int
}

func (b *cappedBuffer) Write(p []byte) (int, error) {
	if b.limit > 0 && b.buf.Len() < b.limit {
		rem := b.limit - b.buf.Len()
		if len(p) > rem {
			b.buf.Write(p[:rem])
		} else {
			b.buf.Write(p)
		}
	}
	return len(p), nil
}

func (b *cappedBuffer) String() string {
	return b.buf.String()
}
