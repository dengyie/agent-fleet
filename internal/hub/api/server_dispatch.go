package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/hub/workflow"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

func (s *Server) DispatchStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	return s.DispatchWorkflowStep(ctx, job, step, promptWithContext)
}

// CancelStep implements workflow.Dispatcher by dispatching a signed workflow.cancel_step command.
func (s *Server) CancelStep(ctx context.Context, nodeID, commandID, jobID, stepID string) error {
	nodeID = strings.TrimSpace(nodeID)
	commandID = strings.TrimSpace(commandID)
	if nodeID == "" || commandID == "" {
		return nil
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return fmt.Errorf("target node %q: %w", nodeID, err)
	}

	argsBytes, err := json.Marshal(protocol.WorkflowCancelStepArgs{
		CommandID: commandID,
		JobID:     jobID,
		StepID:    stepID,
	})
	if err != nil {
		return fmt.Errorf("marshal workflow.cancel_step args: %w", err)
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "wf-cancel-" + stepID + "-" + uuid.NewString(),
		NodeID:      nodeID,
		Action:      "workflow.cancel_step",
		Args:        argsBytes,
		Status:      "pending",
	})
	if err != nil {
		return err
	}

	s.tryDispatchCommandCtx(ctx, cmdRec)
	return nil
}

// DispatchWorkflowStep persists and dispatches a signed workflow.run_step command to the target node.
func (s *Server) DispatchWorkflowStep(ctx context.Context, job store.JobRecord, step store.JobStepRecord, promptWithContext string) (string, error) {
	nodeID := strings.TrimSpace(step.NodeID)
	if nodeID == "" {
		nodeID = strings.TrimSpace(job.NodeID)
	}
	if nodeID == "" {
		return "", errors.New("workflow step requires target node_id")
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return "", fmt.Errorf("target node %q: %w", nodeID, err)
	}

	stepArgs := map[string]any{
		"job_id":   job.ID,
		"step_id":  step.ID,
		"step_key": step.StepKey,
		"engine":   step.Engine,
		"project":  step.Project,
		"prompt":   promptWithContext,
	}
	if job.SessionID != "" {
		stepArgs["session_id"] = job.SessionID
	}
	argsBytes, err := json.Marshal(stepArgs)
	if err != nil {
		return "", fmt.Errorf("marshal workflow.run_step args: %w", err)
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ID:          strings.TrimSpace(step.CommandID),
		ClientToken: "wf-step-" + step.ID + "-" + uuid.NewString(),
		NodeID:      nodeID,
		SessionID:   job.SessionID,
		Action:      "workflow.run_step",
		Args:        argsBytes,
		Status:      "pending",
		CreatedBy:   job.CreatedBy,
	})
	if err != nil {
		return "", err
	}

	if !s.tryDispatchCommandCtx(ctx, cmdRec) {
		return cmdRec.ID, fmt.Errorf("failed to dispatch workflow step to node %q: %w", nodeID, realtime.ErrNodeOffline)
	}
	return cmdRec.ID, nil
}

// CreateQuickJob implements assistant.WorkflowCreator by creating and starting a single-task workflow job.
func (s *Server) CreateQuickJob(ctx context.Context, title, nodeID, engine, project, prompt string) (string, error) {
	if s.workflow == nil {
		return "", errors.New("workflow engine is not configured")
	}
	job, _, err := s.workflow.CreateAndStartJob(ctx, workflow.CreateJobRequest{
		Title:   title,
		Kind:    workflow.KindTask,
		NodeID:  nodeID,
		Engine:  engine,
		Project: project,
		Prompt:  prompt,
	})
	if err != nil {
		return "", err
	}
	return job.ID, nil
}

// DispatchSessionMessage implements assistant.CommandDispatcher by sending or queueing an instruction to an agent session.
func (s *Server) DispatchSessionMessage(ctx context.Context, sessionID, text string) (string, error) {
	sessionID = strings.TrimSpace(sessionID)
	text = strings.TrimSpace(text)
	if sessionID == "" {
		return "", errors.New("session_id is required")
	}
	if text == "" {
		return "", errors.New("text is required")
	}

	sess, err := s.store.GetSession(ctx, sessionID)
	if err != nil {
		return "", err
	}
	if sess.Status == protocol.StatusRunning {
		item, err := s.store.EnqueuePrompt(ctx, store.PromptQueueItem{
			SessionID: sess.ID,
			Prompt:    text,
			Status:    "queued",
		})
		if err != nil {
			return "", err
		}
		s.broker.Publish("session.updated", toSessionDTO(sess))
		s.broker.Publish("queue.updated", map[string]any{
			"session_id": sess.ID,
			"item":       item,
		})
		return "queued:" + item.ID, nil
	}
	if sess.NodeID == "" {
		return "", errors.New("session has no target node")
	}

	lastSeq, err := s.appendUserMessageEvent(ctx, sess.ID, text)
	if err != nil {
		s.logger.Warn("failed to append user message event", "session_id", sess.ID, "err", err)
		lastSeq = sess.LastSeq
	}

	argsBytes, err := json.Marshal(protocol.SessionSendArgs{
		SessionID:                  sess.ID,
		NativeID:                   sess.NativeID,
		Engine:                     sess.Engine,
		Project:                    sess.Project,
		Text:                       text,
		AccountSlot:                sess.AccountSlot,
		AccountSlotExplicit:        sess.AccountSlotExplicit,
		RotationGroup:              sess.RotationGroup,
		Model:                      sess.Model,
		Effort:                     sess.Effort,
		Mode:                       sess.Mode,
		WorkDir:                    sess.WorkDir,
		StartSeq:                   lastSeq,
		EnableBidirectionalControl: true,
	})
	if err != nil {
		return "", err
	}
	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "asst-" + uuid.NewString(),
		NodeID:      sess.NodeID,
		SessionID:   sess.ID,
		Action:      "session.send",
		Args:        argsBytes,
		Status:      "pending",
	})
	if err != nil {
		return "", err
	}

	prevStatus := sess.Status
	markedRunning := false
	if s.nodeHub.IsOnline(sess.NodeID) && prevStatus != protocol.StatusRunning {
		if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusRunning, lastSeq); err == nil {
			markedRunning = true
			if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
		}
	}

	dispatched := s.tryDispatchCommandCtx(ctx, cmdRec)
	if !dispatched && markedRunning {
		_ = s.store.UpdateSessionStatus(ctx, sess.ID, prevStatus, lastSeq)
		if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
			s.broker.Publish("session.updated", toSessionDTO(updated))
		}
	}
	return cmdRec.ID, nil
}

// DispatchNodeCommand implements assistant.NodeCommandDispatcher by signing and sending a command to nodeID.
func (s *Server) DispatchNodeCommand(ctx context.Context, nodeID string, payload json.RawMessage) error {
	nodeID = strings.TrimSpace(nodeID)
	if nodeID == "" {
		return errors.New("node_id is required")
	}
	if _, err := s.store.GetNode(ctx, nodeID); err != nil {
		return fmt.Errorf("target node %q: %w", nodeID, err)
	}

	var probe struct {
		Action    string          `json:"action"`
		SessionID string          `json:"session_id"`
		Args      json.RawMessage `json:"args"`
	}
	if len(payload) > 0 {
		if err := json.Unmarshal(payload, &probe); err != nil {
			return fmt.Errorf("invalid node command payload: %w", err)
		}
	}
	action := strings.TrimSpace(probe.Action)
	if action == "" {
		return errors.New("node_command payload requires action")
	}
	args := probe.Args
	if len(args) == 0 {
		args = payload
	}

	cmdRec, _, err := s.store.CreateOrGetCommand(ctx, store.CommandRecord{
		ClientToken: "sched-" + uuid.NewString(),
		NodeID:      nodeID,
		SessionID:   strings.TrimSpace(probe.SessionID),
		Action:      action,
		Args:        args,
		Status:      "pending",
	})
	if err != nil {
		return err
	}
	if !s.tryDispatchCommandCtx(ctx, cmdRec) {
		return fmt.Errorf("node %q is offline", nodeID)
	}
	return nil
}

// ServeHTTP implements http.Handler.
