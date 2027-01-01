package daemon

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/agents"
	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/node/updater"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (d *Daemon) dispatchCommand(ctx context.Context, cmd protocol.CommandPayload) protocol.CommandResult {
	switch cmd.Action {
	case "ping":
		out, _ := json.Marshal(map[string]any{
			"pong":    true,
			"node_id": d.cfg.NodeID,
			"ts":      time.Now().UTC(),
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "echo":
		out := cmd.Args
		if len(out) == 0 {
			out = json.RawMessage(`{}`)
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.start":
		var args protocol.SessionStartArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.start args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		return d.runAgentTurn(ctx, cmd.CommandID, agents.RunOptions{
			SessionID:                  args.SessionID,
			NativeID:                   args.NativeID,
			Engine:                     args.Engine,
			Project:                    args.Project,
			WorkDir:                    args.WorkDir,
			Prompt:                     args.Prompt,
			UseWorktree:                args.UseWorktree,
			AccountSlot:                args.AccountSlot,
			AccountSlotExplicit:        args.AccountSlotExplicit,
			RotationGroup:              args.RotationGroup,
			Model:                      args.Model,
			Effort:                     args.Effort,
			Mode:                       args.Mode,
			StartSeq:                   args.StartSeq,
			CommandID:                  cmd.CommandID,
			EnableBidirectionalControl: args.EnableBidirectionalControl,
		})
	case "session.send":
		var args protocol.SessionSendArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.send args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		prompt := args.Text
		if strings.TrimSpace(prompt) == "" {
			prompt = args.Prompt
		}
		return d.runAgentTurn(ctx, cmd.CommandID, agents.RunOptions{
			SessionID:                  args.SessionID,
			NativeID:                   args.NativeID,
			Engine:                     args.Engine,
			Project:                    args.Project,
			WorkDir:                    args.WorkDir,
			Prompt:                     prompt,
			AccountSlot:                args.AccountSlot,
			AccountSlotExplicit:        args.AccountSlotExplicit,
			RotationGroup:              args.RotationGroup,
			Model:                      args.Model,
			Effort:                     args.Effort,
			Mode:                       args.Mode,
			StartSeq:                   args.StartSeq,
			CommandID:                  cmd.CommandID,
			EnableBidirectionalControl: args.EnableBidirectionalControl,
		})
	case "session.stop":
		var args protocol.SessionStopArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.stop args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		stopped := d.agentMgr.StopSession(args.SessionID)
		out, _ := json.Marshal(map[string]any{"stopped": stopped})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.approve":
		var args protocol.ApprovalDecisionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.approve args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if err := d.agentMgr.ApproveSession(ctx, args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "approval_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{"ok": true})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.answer":
		var args protocol.QuestionAnswerArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.answer args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if err := d.agentMgr.AnswerQuestion(ctx, args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "question_answer_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{"ok": true})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.steer":
		var args protocol.SessionSteerArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid session.steer args", err)
			}
		}
		if args.SessionID == "" {
			args.SessionID = cmd.SessionID
		}
		if args.CommandID == "" {
			args.CommandID = cmd.CommandID
		}
		steerRes, err := d.agentMgr.SteerSession(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "steer_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(steerRes)
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "session.read_history":
		resp, err := d.readHistory(ctx, cmd.Args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(resp)
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "node.update_projects":
		return d.handleUpdateProjects(ctx, cmd.Args)
	case "node.upgrade":
		var args struct {
			Target      string `json:"target"`
			ManifestURL string `json:"manifest_url"`
		}
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid node.upgrade args", err)
			}
		}
		target := strings.TrimSpace(args.Target)
		if target == "" {
			target = updater.DefaultTarget()
		}
		exePath, err := os.Executable()
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "upgrade_failed",
				Message:   fmt.Sprintf("resolve executable: %v", err),
			}
		}
		updated, manifest, err := updater.ApplyTarget(
			ctx,
			d.transport.DownloadHTTPClient(5*time.Minute),
			d.cfg.HubURL,
			d.hubPubKey,
			target,
			d.agentVersion,
			exePath,
		)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "upgrade_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"updated": updated,
			"version": manifest.Version,
			"target":  manifest.Target,
			"sha256":  manifest.SHA256,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "workflow.run_step":
		return d.runWorkflowStep(ctx, cmd)
	case "workflow.cancel_step":
		var args protocol.WorkflowCancelStepArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid workflow.cancel_step args", err)
			}
		}
		targetCmdID := strings.TrimSpace(args.CommandID)
		if targetCmdID == "" {
			return invalidArgsResult("invalid workflow.cancel_step args", errors.New("command_id is required"))
		}
		d.wfMu.Lock()
		cancelFn, ok := d.workflowCancels[targetCmdID]
		d.wfMu.Unlock()
		cancelled := false
		if ok && cancelFn != nil {
			cancelFn()
			cancelled = true
		}
		out, _ := json.Marshal(map[string]any{
			"cancelled":  cancelled,
			"command_id": targetCmdID,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "service.inspect":
		var args ServiceActionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid service.inspect args", err)
			}
		}
		out, err := InspectService(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "service_inspect_failed",
				Message:   err.Error(),
			}
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "service.restart":
		var args ServiceActionArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid service.restart args", err)
			}
		}
		out, err := RestartService(ctx, args)
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "service_restart_failed",
				Message:   err.Error(),
			}
		}
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.refresh_quota":
		var args protocol.AGYRefreshQuotaArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.refresh_quota args", err)
			}
		}
		var (
			slots []protocol.AGYSlotSummary
			err   error
		)
		if args.SlotExplicit || args.Slot != 0 {
			slots, err = agents.RefreshAGYQuotaSlot(ctx, args.Slot)
		} else {
			slots, err = agents.RefreshAGYQuotaAuto(ctx, agents.GetAGYQuotaProbeJitterSeconds())
		}
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_quota_failed",
				Message:   err.Error(),
			}
		}
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{"agy_slots": slots})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_group":
		var args protocol.AGYSetGroupArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.set_group args", err)
			}
		}
		var setErr error
		if strings.TrimSpace(args.Group) == "" {
			setErr = agents.ClearSlotRotationGroup(args.Slot)
		} else {
			setErr = agents.SetSlotRotationGroup(args.Slot, args.Group)
		}
		if setErr != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   setErr.Error(),
			}
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{"agy_slots": slots})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.start":
		var args protocol.AGYLoginStartArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.start args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		err := d.agyLogin.Start(ctx, args.Slot, args.SessionToken, func(ev protocol.AGYLoginEventPayload) {
			if ev.NodeID == "" {
				ev.NodeID = d.cfg.NodeID
			}
			ev.Email = protocol.RedactText(ev.Email)
			ev.Message = protocol.RedactText(ev.Message)
			for i := range ev.AGYSlots {
				ev.AGYSlots[i].AccountHint = protocol.RedactText(ev.AGYSlots[i].AccountHint)
			}
			if _, sendErr := d.sendActiveOrQueue(protocol.FrameAGYLoginEvent, uuid.NewString(), ev, true); sendErr != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send agy.login.event", "slot", ev.Slot, "event", ev.Event, "err", sendErr)
			}
			if ev.Event == "completed" && len(ev.AGYSlots) > 0 {
				d.publishAGYSlotSync(ctx, ev.AGYSlots)
			}
		})
		if err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"started":       true,
			"slot":          args.Slot,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.respond":
		var args protocol.AGYLoginRespondArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.respond args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		if err := d.agyLogin.Respond(args.SessionToken, args.Response); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_login_failed",
				Message:   err.Error(),
			}
		}
		out, _ := json.Marshal(map[string]any{
			"submitted":     true,
			"slot":          args.Slot,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.login.cancel":
		var args protocol.AGYLoginCancelArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.login.cancel args", err)
			}
		}
		cancelled := false
		if d.agyLogin != nil {
			cancelled = d.agyLogin.Cancel(args.SessionToken)
		}
		out, _ := json.Marshal(map[string]any{
			"cancelled":     cancelled,
			"session_token": args.SessionToken,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.logout":
		var args protocol.AGYLogoutArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.logout args", err)
			}
		}
		if d.agyLogin == nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_logout_failed",
				Message:   "AGY login manager not initialized",
			}
		}
		if err := d.agyLogin.Logout(ctx, args.Slot); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "agy_logout_failed",
				Message:   err.Error(),
			}
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		out, _ := json.Marshal(map[string]any{
			"logged_out": true,
			"slot":       args.Slot,
			"agy_slots":  slots,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_slot_config":
		var args protocol.AGYSetSlotConfigArgs
		if len(cmd.Args) > 0 {
			if err := json.Unmarshal(cmd.Args, &args); err != nil {
				return invalidArgsResult("invalid agy.set_slot_config args", err)
			}
		}
		if err := agents.ApplyAGYSlotConfig(args); err != nil {
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "invalid_args",
				Message:   protocol.RedactText(err.Error()),
			}
		}
		if d.agentMgr != nil {
			d.agentMgr.EvictAGYSlot(args.Slot)
		}
		slots := agents.ListAGYSlots()
		d.publishAGYSlotSync(ctx, slots)
		var slotSummary *protocol.AGYSlotSummary
		for i := range slots {
			if slots[i].Slot == args.Slot {
				s := slots[i]
				s.AccountHint = protocol.RedactText(s.AccountHint)
				slotSummary = &s
				break
			}
		}
		out, _ := json.Marshal(map[string]any{
			"slot":      args.Slot,
			"slot_info": slotSummary,
			"agy_slots": slots,
		})
		return protocol.CommandResult{
			Status: "succeeded",
			Output: out,
		}
	case "agy.set_policy":
		return d.handleAGYSetPolicy(ctx, cmd.Args)
	default:
		return protocol.CommandResult{
			Status:    "failed",
			ErrorCode: "unsupported_action",
			Message:   fmt.Sprintf("unsupported action %q", cmd.Action),
		}
	}
}

func (d *Daemon) runAgentTurn(ctx context.Context, commandID string, opts agents.RunOptions) protocol.CommandResult {
	if opts.OnApprovalRequest == nil {
		opts.OnApprovalRequest = func(req protocol.ApprovalRequestPayload) {
			if req.NodeID == "" {
				req.NodeID = d.cfg.NodeID
			}
			if req.SessionID == "" {
				req.SessionID = opts.SessionID
			}
			if _, err := d.sendActiveOrQueue(protocol.FrameApprovalRequest, uuid.NewString(), req, true); err != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send approval_request", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			}
		}
	}
	if opts.OnQuestionRequest == nil {
		opts.OnQuestionRequest = func(req protocol.QuestionRequestPayload) {
			if req.NodeID == "" {
				req.NodeID = d.cfg.NodeID
			}
			if req.SessionID == "" {
				req.SessionID = opts.SessionID
			}
			if req.CommandID == "" {
				req.CommandID = commandID
			}
			if _, err := d.sendActiveOrQueue(protocol.FrameQuestionRequest, uuid.NewString(), req, true); err != nil && ctx.Err() == nil {
				d.logger.Warn("failed to send question_request", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			}
		}
	}
	emit := func(ev protocol.TranscriptEvent) {
		if _, err := d.sendActiveOrQueue(protocol.FrameStreamEvent, uuid.NewString(), ev, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
			d.logger.Warn("failed to send stream_event", "session_id", opts.SessionID, "err", err)
		}
	}
	onTurn := func(turn protocol.TurnDiffPayload) {
		if turn.CommandID == "" {
			turn.CommandID = commandID
		}
		if _, err := d.sendActiveOrQueue(protocol.FrameTurnResult, uuid.NewString(), turn, true); err != nil && ctx.Err() == nil {
			d.logger.Warn("failed to send turn_result", "session_id", opts.SessionID, "err", err)
		}
	}

	res, err := d.agentMgr.RunTurn(ctx, opts, emit, onTurn)
	if opts.Engine == protocol.EngineAGY && d.syncer != nil {
		slot := res.AccountSlot
		if slot == 0 && opts.AccountSlot > 0 {
			slot = opts.AccountSlot
		}
		d.syncer.TriggerPostTurnAGYQuotaRefresh(slot)
	}
	out, _ := json.Marshal(map[string]any{
		"native_id":    res.NativeID,
		"work_dir":     res.WorkDir,
		"summary":      res.Summary,
		"account_slot": res.AccountSlot,
	})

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

func invalidArgsResult(prefix string, err error) protocol.CommandResult {
	return protocol.CommandResult{
		Status:    "failed",
		ErrorCode: "invalid_args",
		Message:   fmt.Sprintf("%s: %v", prefix, err),
	}
}

func (d *Daemon) handleUpdateProjects(ctx context.Context, rawArgs json.RawMessage) protocol.CommandResult {
	var args protocol.NodeProjectsUpdateArgs
	if len(rawArgs) > 0 {
		if err := json.Unmarshal(rawArgs, &args); err != nil {
			return invalidArgsResult("invalid node.update_projects args", err)
		}
	}

	nextProjects, err := validateAndResolveProjectUpdates(args.Projects)
	if err != nil {
		return invalidArgsResult("invalid node.update_projects args", err)
	}

	d.cfgMu.Lock()
	prevProjects := d.cfg.GetProjects()
	if err := d.cfg.SetProjects(nextProjects); err != nil {
		d.cfgMu.Unlock()
		return invalidArgsResult("invalid projects", err)
	}
	if cfgPath := strings.TrimSpace(d.configPath); cfgPath != "" {
		if err := config.Save(cfgPath, d.cfg); err != nil {
			_ = d.cfg.SetProjects(prevProjects)
			d.cfgMu.Unlock()
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "config_save_failed",
				Message:   fmt.Sprintf("save node config: %v", err),
			}
		}
	}
	projects := d.cfg.ProjectNames()
	roots := CollectProjectRoots(d.cfg)
	d.cfgMu.Unlock()

	d.emitActiveHeartbeat(ctx, "node.update_projects")

	if projects == nil {
		projects = []string{}
	}
	if roots == nil {
		roots = []protocol.ProjectRoot{}
	}
	out, _ := json.Marshal(map[string]any{
		"projects":      projects,
		"project_roots": roots,
	})
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func validateAndResolveProjectUpdates(in []protocol.ProjectRoot) ([]config.ProjectConfig, error) {
	if len(in) == 0 {
		return nil, nil
	}
	next := make([]config.ProjectConfig, 0, len(in))
	seen := make(map[string]struct{}, len(in))
	for _, item := range in {
		name := strings.TrimSpace(item.Name)
		if name == "" {
			return nil, errors.New("project name must not be empty")
		}
		if strings.ContainsAny(name, `/\`) || name == "." || name == ".." {
			return nil, fmt.Errorf("invalid project name %q", item.Name)
		}
		if _, exists := seen[name]; exists {
			return nil, fmt.Errorf("duplicate project %q", name)
		}
		seen[name] = struct{}{}

		rawPath := strings.TrimSpace(item.Path)
		if rawPath == "" {
			return nil, fmt.Errorf("project %q path must not be empty", name)
		}
		expanded := config.ExpandTilde(rawPath)
		absPath, err := filepath.Abs(filepath.Clean(expanded))
		if err != nil {
			return nil, fmt.Errorf("resolve project %q path: %w", name, err)
		}
		if agents.IsSensitivePath(absPath) {
			return nil, fmt.Errorf("project %q path %q is sensitive and denied", name, item.Path)
		}
		if evalPath, evalErr := filepath.EvalSymlinks(absPath); evalErr == nil && agents.IsSensitivePath(evalPath) {
			return nil, fmt.Errorf("project %q path %q is sensitive and denied", name, item.Path)
		}
		info, err := os.Stat(absPath)
		if err != nil {
			return nil, fmt.Errorf("stat project %q path %q: %w", name, absPath, err)
		}
		if !info.IsDir() {
			return nil, fmt.Errorf("project %q path %q is not a directory", name, absPath)
		}
		next = append(next, config.ProjectConfig{
			Name: name,
			Path: absPath,
		})
	}
	return next, nil
}

func (d *Daemon) publishAGYSlotSync(ctx context.Context, slots []protocol.AGYSlotSummary) {
	if d.syncer != nil && d.syncer.SyncOnce(ctx) {
		return
	}
	var sessions []protocol.SessionSyncEntry
	if d.agentMgr != nil {
		sessions = d.agentMgr.DiscoverSessions(ctx)
	}
	for i := range slots {
		slots[i].AccountHint = protocol.RedactText(slots[i].AccountHint)
	}
	_ = d.emitSessionSync(protocol.SessionSyncPayload{
		NodeID:   d.cfg.NodeID,
		Sessions: sessions,
		AGYSlots: slots,
	})
}

func (d *Daemon) handleAGYSetPolicy(ctx context.Context, rawArgs json.RawMessage) protocol.CommandResult {
	var args protocol.AGYSetPolicyArgs
	if len(rawArgs) > 0 {
		if err := json.Unmarshal(rawArgs, &args); err != nil {
			return invalidArgsResult("invalid agy.set_policy args", err)
		}
	}

	d.cfgMu.Lock()
	prevPolicy := d.cfg.GetAGYPolicy()
	if err := d.cfg.SetAGYPolicy(args); err != nil {
		d.cfgMu.Unlock()
		return invalidArgsResult("invalid agy.set_policy args", err)
	}
	if cfgPath := strings.TrimSpace(d.configPath); cfgPath != "" {
		if err := config.Save(cfgPath, d.cfg); err != nil {
			auto := prevPolicy.AutoQuotaProbe
			interval := prevPolicy.QuotaProbeIntervalMinutes
			jitter := prevPolicy.QuotaProbeJitterSeconds
			maxSlots := prevPolicy.MaxConcurrentActiveSlots
			_ = d.cfg.SetAGYPolicy(protocol.AGYSetPolicyArgs{
				AutoQuotaProbe:            &auto,
				QuotaProbeIntervalMinutes: &interval,
				QuotaProbeJitterSeconds:   &jitter,
				MaxConcurrentActiveSlots:  &maxSlots,
			})
			d.cfgMu.Unlock()
			return protocol.CommandResult{
				Status:    "failed",
				ErrorCode: "config_save_failed",
				Message:   fmt.Sprintf("save node config: %v", err),
			}
		}
	}
	policy := d.cfg.GetAGYPolicy()
	d.cfgMu.Unlock()

	agents.SetAGYMaxConcurrentActiveSlots(policy.MaxConcurrentActiveSlots)
	agents.SetAGYQuotaProbeJitterSeconds(policy.QuotaProbeJitterSeconds)

	d.emitActiveHeartbeat(ctx, "agy.set_policy")

	out, _ := json.Marshal(map[string]any{
		"agy_policy": policy,
	})
	return protocol.CommandResult{
		Status: "succeeded",
		Output: out,
	}
}

func (d *Daemon) emitActiveHeartbeat(ctx context.Context, source string) {
	hb := d.buildHeartbeatPayload(ctx)
	if _, err := d.sendActiveOrQueue(protocol.FrameHeartbeat, uuid.NewString(), hb, false); err != nil && ctx.Err() == nil && !errors.Is(err, context.Canceled) {
		d.logger.Warn("failed to send heartbeat after "+source, "err", err)
	}
}
