package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"path/filepath"
	"strings"
	"sync/atomic"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/sandbox"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

type workflowRunStepArgs struct {
	JobID     string   `json:"job_id"`
	StepID    string   `json:"step_id"`
	StepKey   string   `json:"step_key"`
	SessionID string   `json:"session_id,omitempty"`
	Engine    string   `json:"engine,omitempty"`
	Project   string   `json:"project,omitempty"`
	WorkDir   string   `json:"work_dir,omitempty"`
	Prompt    string   `json:"prompt,omitempty"`
	Command   string   `json:"command,omitempty"`
	Args      []string `json:"args,omitempty"`
}

func (d *Daemon) runWorkflowStep(ctx context.Context, cmd protocol.CommandPayload) protocol.CommandResult {
	var args workflowRunStepArgs
	if len(cmd.Args) > 0 {
		if err := json.Unmarshal(cmd.Args, &args); err != nil {
			return invalidArgsResult("invalid workflow.run_step args", err)
		}
	}

	stepCtx, cancelStep := context.WithCancel(ctx)
	if strings.TrimSpace(cmd.CommandID) != "" {
		d.wfMu.Lock()
		d.workflowCancels[cmd.CommandID] = cancelStep
		d.wfMu.Unlock()
		defer func() {
			d.wfMu.Lock()
			delete(d.workflowCancels, cmd.CommandID)
			d.wfMu.Unlock()
			cancelStep()
		}()
	} else {
		defer cancelStep()
	}

	sessionID := strings.TrimSpace(args.SessionID)
	if sessionID == "" {
		sessionID = strings.TrimSpace(cmd.SessionID)
	}

	if command := strings.TrimSpace(args.Command); command != "" {
		return d.runWorkflowSandboxStep(stepCtx, cmd.CommandID, args, command)
	}

	hasSessionID := sessionID != ""
	var diffStat []protocol.DiffFileStat
	var stepLogSeq atomic.Int64

	emit := func(ev protocol.TranscriptEvent) {
		if stream, text, ok := extractWorkflowStepLog(ev); ok {
			d.emitWorkflowStepLog(ctx, args, cmd.CommandID, stepLogSeq.Add(1), stream, text)
		}
		if !hasSessionID {
			return
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameStreamEvent, uuid.NewString(), ev, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
			d.logger.Warn("failed to send workflow stream_event", "session_id", sessionID, "err", err)
		}
	}
	onTurn := func(turn protocol.TurnDiffPayload) {
		diffStat = turn.Files
		if !hasSessionID {
			return
		}
		if turn.CommandID == "" {
			turn.CommandID = cmd.CommandID
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameTurnResult, uuid.NewString(), turn, true); err != nil && ctx.Err() == nil {
			d.logger.Warn("failed to send workflow turn_result", "session_id", sessionID, "err", err)
		}
	}

	res, err := d.agentMgr.RunTurn(stepCtx, agents.RunOptions{
		SessionID: sessionID,
		Engine:    protocol.Engine(strings.TrimSpace(args.Engine)),
		Project:   strings.TrimSpace(args.Project),
		WorkDir:   strings.TrimSpace(args.WorkDir),
		Prompt:    args.Prompt,
		CommandID: cmd.CommandID,
	}, emit, onTurn)

	if diffStat == nil {
		diffStat = []protocol.DiffFileStat{}
	}
	exitCode := 0
	if err != nil {
		if errors.Is(err, context.Canceled) {
			exitCode = -1
		} else {
			exitCode = 1
		}
	}

	out, _ := json.Marshal(map[string]any{
		"job_id":    args.JobID,
		"step_id":   args.StepID,
		"step_key":  args.StepKey,
		"native_id": res.NativeID,
		"work_dir":  res.WorkDir,
		"summary":   res.Summary,
		"exit_code": exitCode,
		"diff_stat": diffStat,
	})
	out = protocol.RedactJSON(out)

	if err != nil {
		if errors.Is(err, context.Canceled) {
			return protocol.CommandResult{
				Status:    "cancelled",
				ErrorCode: "cancelled",
				Message:   err.Error(),
				Output:    out,
			}
		}
		errCode := "agent_failed"
		if errors.Is(err, config.ErrProjectNotAllowed) {
			errCode = "project_not_allowed"
		} else if errors.Is(err, agents.ErrApprovalDenied) {
			errCode = "approval_denied"
		} else if errors.Is(err, agents.ErrApprovalTimedOut) {
			errCode = "approval_timed_out"
		} else if errors.Is(err, agents.ErrQuestionDismissed) {
			errCode = "question_dismissed"
		} else if errors.Is(err, agents.ErrQuestionTimedOut) {
			errCode = "question_timed_out"
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: errCode,
			Message:   err.Error(),
			Output:    out,
		}
	}

	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) runWorkflowSandboxStep(ctx context.Context, commandID string, args workflowRunStepArgs, command string) protocol.CommandResult {
	workDir, err := d.resolveWorkflowProjectDir(args.Project, args.WorkDir)
	if err != nil {
		errCode := "invalid_args"
		if errors.Is(err, config.ErrProjectNotAllowed) {
			errCode = "project_not_allowed"
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: errCode,
			Message:   err.Error(),
		}
	}

	var stepLogSeq atomic.Int64
	sbRes, runErr := sandbox.Run(ctx, sandbox.Options{
		WorkDir: workDir,
		Command: command,
		Args:    args.Args,
		OnChunk: func(stream, text string) {
			d.emitWorkflowStepLog(ctx, args, commandID, stepLogSeq.Add(1), stream, text)
		},
	})

	diffCtx, diffCancel := context.WithTimeout(context.Background(), 15*time.Second)
	diffFiles, _, _ := agents.CaptureTurnDiff(diffCtx, workDir)
	diffCancel()
	if diffFiles == nil {
		diffFiles = []protocol.DiffFileStat{}
	}

	summary := buildSandboxSummary(sbRes, runErr)
	out, _ := json.Marshal(map[string]any{
		"job_id":         args.JobID,
		"step_id":        args.StepID,
		"step_key":       args.StepKey,
		"summary":        protocol.RedactText(summary),
		"exit_code":      sbRes.ExitCode,
		"stdout":         sbRes.Stdout,
		"stderr":         sbRes.Stderr,
		"timed_out":      sbRes.TimedOut,
		"sandboxed_with": sbRes.SandboxedWith,
		"diff_stat":      diffFiles,
	})
	out = protocol.RedactJSON(out)

	if runErr != nil {
		if errors.Is(runErr, context.Canceled) {
			return protocol.CommandResult{
				Status:    "cancelled",
				ErrorCode: "cancelled",
				Message:   runErr.Error(),
				Output:    out,
			}
		}
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "sandbox_failed",
			Message:   runErr.Error(),
			Output:    out,
		}
	}
	if sbRes.TimedOut {
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "timeout",
			Message:   "command timed out",
			Output:    out,
		}
	}
	if sbRes.ExitCode != 0 {
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "exit_nonzero",
			Message:   fmt.Sprintf("command exited with code %d", sbRes.ExitCode),
			Output:    out,
		}
	}
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) resolveWorkflowProjectDir(project, workDir string) (string, error) {
	if strings.TrimSpace(project) != "" {
		projDir, err := d.cfg.ResolveProject(project)
		if err != nil {
			return "", err
		}
		canonical, err := agents.CanonicalExistingDirectory(projDir)
		if err != nil {
			return "", fmt.Errorf("%w: project %q is not a resolvable directory", config.ErrProjectNotAllowed, project)
		}
		return canonical, nil
	}
	if strings.TrimSpace(workDir) != "" {
		absWork, err := filepath.Abs(filepath.Clean(workDir))
		if err != nil {
			return "", fmt.Errorf("resolve work_dir %q: %w", workDir, err)
		}
		for _, p := range d.cfg.GetProjects() {
			projDir, err := d.cfg.ResolveProject(p.Name)
			if err != nil {
				continue
			}
			if resolved, resolveErr := agents.ResolveWorkspaceWithinRoot(projDir, absWork); resolveErr == nil {
				return resolved, nil
			}
		}
		return "", fmt.Errorf("%w: work_dir %q does not match any allowlisted project", config.ErrProjectNotAllowed, workDir)
	}
	return d.cfg.ResolveProject("")
}

func buildSandboxSummary(res sandbox.Result, runErr error) string {
	if runErr != nil {
		return runErr.Error()
	}
	if res.TimedOut {
		return "command timed out"
	}
	if res.ExitCode != 0 {
		if errOut := strings.TrimSpace(res.Stderr); errOut != "" {
			return errOut
		}
		if out := strings.TrimSpace(res.Stdout); out != "" {
			return out
		}
		return fmt.Sprintf("command exited with code %d", res.ExitCode)
	}
	if out := strings.TrimSpace(res.Stdout); out != "" {
		return out
	}
	if errOut := strings.TrimSpace(res.Stderr); errOut != "" {
		return errOut
	}
	return "command succeeded"
}

func (d *Daemon) emitWorkflowStepLog(
	ctx context.Context,
	args workflowRunStepArgs,
	commandID string,
	seq int64,
	stream string,
	text string,
) {
	redacted := protocol.RedactText(text)
	if redacted == "" {
		return
	}
	payload := protocol.WorkflowStepLogPayload{
		JobID:     args.JobID,
		StepID:    args.StepID,
		StepKey:   args.StepKey,
		CommandID: commandID,
		Seq:       seq,
		Stream:    stream,
		Text:      redacted,
		EmittedAt: time.Now().UTC(),
	}
	if _, err := d.sendActiveOrQueue(protocol.FrameWorkflowStepLog, uuid.NewString(), payload, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
		d.logger.Warn("failed to send workflow.step_log", "job_id", args.JobID, "step_id", args.StepID, "err", err)
	}
}

func extractWorkflowStepLog(ev protocol.TranscriptEvent) (stream, text string, ok bool) {
	var obj map[string]any
	if len(ev.Payload) > 0 {
		_ = json.Unmarshal(ev.Payload, &obj)
	}
	extractStr := func(keys ...string) string {
		for _, k := range keys {
			if v, exists := obj[k]; exists {
				if s, isStr := v.(string); isStr && strings.TrimSpace(s) != "" {
					return s
				}
			}
		}
		return ""
	}
	switch ev.Kind {
	case "assistant_delta", "assistant_message":
		txt := extractStr("text", "delta", "content")
		if txt == "" {
			return "", "", false
		}
		return "assistant", txt, true
	case "tool_use", "tool_call":
		toolName := extractStr("tool_name", "name", "tool")
		if toolName == "" {
			toolName = "tool"
		}
		var detail string
		for _, k := range []string{"arguments", "input", "command"} {
			if v, exists := obj[k]; exists && v != nil {
				if s, isStr := v.(string); isStr {
					detail = s
				} else if b, merr := json.Marshal(v); merr == nil {
					detail = string(b)
				}
				break
			}
		}
		if detail != "" {
			return "tool", fmt.Sprintf("%s: %s", toolName, detail), true
		}
		return "tool", toolName, true
	case "tool_result":
		var out string
		for _, k := range []string{"result", "output", "content", "error"} {
			if v, exists := obj[k]; exists && v != nil {
				if s, isStr := v.(string); isStr {
					out = s
				} else if b, merr := json.Marshal(v); merr == nil {
					out = string(b)
				}
				break
			}
		}
		if out == "" {
			out = "tool_result"
		}
		return "tool", out, true
	case "error":
		msg := extractStr("message", "error", "text")
		if msg == "" && len(ev.Payload) > 0 {
			msg = string(ev.Payload)
		}
		if msg == "" {
			return "", "", false
		}
		return "stderr", msg, true
	case "info":
		msg := extractStr("message", "text", "status")
		if msg == "" && len(ev.Payload) > 0 {
			msg = string(ev.Payload)
		}
		if msg == "" {
			return "", "", false
		}
		return "info", msg, true
	default:
		return "", "", false
	}
}
