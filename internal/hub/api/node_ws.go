package api

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"net/http"
	"net/url"
	"sort"
	"strconv"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/coder/websocket"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

type heartbeatPayload struct {
	NodeID    string                 `json:"node_id"`
	NodeName  string                 `json:"node_name"`
	Telemetry protocol.NodeTelemetry `json:"telemetry"`
}

func (s *Server) authenticateNodeRequest(r *http.Request) (store.NodeRecord, error) {
	nodeID := strings.TrimSpace(r.Header.Get("X-Node-ID"))
	tsStr := strings.TrimSpace(r.Header.Get("X-Node-Timestamp"))
	nonce := strings.TrimSpace(r.Header.Get("X-Node-Nonce"))
	sig := strings.TrimSpace(r.Header.Get("X-Node-Signature"))

	if nodeID == "" || tsStr == "" || nonce == "" || sig == "" {
		return store.NodeRecord{}, errors.New("missing node authentication headers")
	}
	tsUnix, err := strconv.ParseInt(tsStr, 10, 64)
	if err != nil {
		return store.NodeRecord{}, errors.New("invalid X-Node-Timestamp")
	}

	node, err := s.store.GetNode(r.Context(), nodeID)
	if err != nil {
		return store.NodeRecord{}, errors.New("unknown node")
	}

	pub, err := protocol.DecodePublicKey(node.PublicKey)
	if err != nil {
		return store.NodeRecord{}, errors.New("invalid stored node public key")
	}

	if err := protocol.VerifyHandshake(pub, nodeID, tsUnix, nonce, sig, time.Now().UTC(), s.nonceCache); err != nil {
		return store.NodeRecord{}, err
	}
	return node, nil
}

func (s *Server) handleNodeHeartbeat(w http.ResponseWriter, r *http.Request) {
	node, err := s.authenticateNodeRequest(r)
	if err != nil {
		writeError(w, http.StatusUnauthorized, "unauthorized", err.Error())
		return
	}

	var payload heartbeatPayload
	if err := decodeJSON(r, &payload); err != nil {
		writeError(w, http.StatusBadRequest, "invalid_json", "invalid heartbeat JSON")
		return
	}
	if payload.NodeID != "" && payload.NodeID != node.ID {
		writeError(w, http.StatusBadRequest, "node_mismatch", "payload node_id does not match authenticated node")
		return
	}

	now := time.Now().UTC()
	if err := s.store.UpdateNodeHeartbeat(r.Context(), node.ID, "online", payload.Telemetry, now); err != nil {
		writeError(w, http.StatusInternalServerError, "internal_error", "failed to update node heartbeat")
		return
	}

	if updated, err := s.store.GetNode(r.Context(), node.ID); err == nil {
		s.broker.Publish("node.updated", toNodeDTO(updated, s.nodeHub.IsOnline(updated.ID)))
	} else {
		s.broker.Publish("node.updated", map[string]any{"id": node.ID, "status": "online"})
	}

	writeJSON(w, http.StatusOK, map[string]any{"ok": true})
}

func (s *Server) handleNodeWS(w http.ResponseWriter, r *http.Request) {
	node, err := s.authenticateNodeRequest(r)
	if err != nil {
		writeError(w, http.StatusUnauthorized, "unauthorized", err.Error())
		return
	}

	conn, err := websocket.Accept(w, r, &websocket.AcceptOptions{
		InsecureSkipVerify: true,
	})
	if err != nil {
		s.logger.Warn("failed to accept node websocket", "node_id", node.ID, "err", err)
		return
	}
	conn.SetReadLimit(4 << 20)

	sessCtx, cancel := context.WithCancel(r.Context())
	defer cancel()

	nc := s.nodeHub.Register(node.ID, conn, cancel)

	if err := s.store.SetNodeStatus(context.Background(), node.ID, "online"); err != nil {
		s.logger.Warn("failed to mark node online", "node_id", node.ID, "err", err)
	}
	s.publishNodeUpdated(node.ID)

	defer func() {
		cancel()
		s.nodeHub.Unregister(node.ID, nc)
		if !s.nodeHub.IsOnline(node.ID) {
			setErr := s.store.SetNodeStatus(context.Background(), node.ID, "offline")
			if setErr != nil && !errors.Is(setErr, store.ErrNotFound) {
				s.logger.Warn("failed to mark node offline", "node_id", node.ID, "err", setErr)
			}
			s.publishNodeUpdated(node.ID)
			if s.monitor != nil && setErr == nil {
				offlineNode := node
				offlineNode.Status = "offline"
				if latest, getErr := s.store.GetNode(context.Background(), node.ID); getErr == nil {
					offlineNode = latest
				}
				go func(n store.NodeRecord) {
					notifyCtx, notifyCancel := context.WithTimeout(context.Background(), 15*time.Second)
					defer notifyCancel()
					_ = s.monitor.NotifyNodeOffline(notifyCtx, n)
				}(offlineNode)
			}
		}
	}()

	for {
		_, data, err := conn.Read(sessCtx)
		if err != nil {
			return
		}
		frame, err := protocol.DecodeFrame(data)
		if err != nil {
			s.logger.Warn("ignoring malformed node frame", "node_id", node.ID, "err", err)
			continue
		}
		s.handleNodeFrame(sessCtx, node.ID, nc, frame)
	}
}

func (s *Server) handleNodeFrame(ctx context.Context, nodeID string, nc *realtime.NodeConn, frame protocol.Frame) {
	switch frame.Type {
	case protocol.FrameHello:
		hello, err := protocol.DecodePayload[protocol.HelloPayload](frame)
		if err != nil {
			s.logger.Warn("invalid hello frame", "node_id", nodeID, "err", err)
			return
		}
		if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, "online", hello.Telemetry, time.Now().UTC()); err != nil {
			s.logger.Warn("failed to persist hello telemetry", "node_id", nodeID, "err", err)
			return
		}
		s.publishNodeUpdated(nodeID)

	case protocol.FrameHeartbeat:
		hb, err := protocol.DecodePayload[heartbeatPayload](frame)
		if err != nil {
			s.logger.Warn("invalid heartbeat frame", "node_id", nodeID, "err", err)
			return
		}
		if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, "online", hb.Telemetry, time.Now().UTC()); err != nil {
			s.logger.Warn("failed to persist heartbeat telemetry", "node_id", nodeID, "err", err)
			return
		}
		s.publishNodeUpdated(nodeID)

	case protocol.FrameCommandAck:
		ack, err := protocol.DecodePayload[protocol.CommandAck](frame)
		if err != nil {
			s.logger.Warn("invalid command_ack frame", "node_id", nodeID, "err", err)
			return
		}
		status := ack.Status
		if status == "accepted" {
			status = "running"
		}
		if err := s.store.UpdateCommandStatus(ctx, ack.CommandID, status, "", ack.Reason, nil, nil); err != nil && !errors.Is(err, store.ErrNotFound) {
			s.logger.Warn("failed to update command ack", "command_id", ack.CommandID, "err", err)
		}
		var sessionID string
		if cmd, err := s.store.GetCommand(ctx, ack.CommandID); err == nil {
			sessionID = cmd.SessionID
		}
		s.broker.Publish("command.updated", map[string]any{
			"command_id": ack.CommandID,
			"session_id": sessionID,
			"node_id":    nodeID,
			"status":     status,
			"reason":     ack.Reason,
		})

	case protocol.FrameCommandResult:
		res, err := protocol.DecodePayload[protocol.CommandResult](frame)
		if err != nil {
			s.logger.Warn("invalid command_result frame", "node_id", nodeID, "err", err)
			return
		}
		finishedAt := res.FinishedAt
		if finishedAt.IsZero() {
			finishedAt = time.Now().UTC()
		}
		if err := s.store.UpdateCommandStatus(ctx, res.CommandID, res.Status, res.ErrorCode, res.Message, res.Output, &finishedAt); err != nil && !errors.Is(err, store.ErrNotFound) {
			s.logger.Warn("failed to update command result", "command_id", res.CommandID, "err", err)
		}
		cmd, cmdErr := s.store.GetCommand(ctx, res.CommandID)
		sessionID := res.SessionID
		if sessionID == "" && cmdErr == nil {
			sessionID = cmd.SessionID
		}
		if sessionID != "" {
			updatedNativeRef := false
			if len(res.Output) > 0 {
				var outRef struct {
					NativeID string `json:"native_id"`
					WorkDir  string `json:"work_dir"`
				}
				if json.Unmarshal(res.Output, &outRef) == nil && (outRef.NativeID != "" || outRef.WorkDir != "") {
					if err := s.store.UpdateSessionNativeRef(ctx, sessionID, outRef.NativeID, outRef.WorkDir); err != nil {
						if !errors.Is(err, store.ErrNotFound) {
							s.logger.Warn("failed to update session native ref", "session_id", sessionID, "err", err)
						}
					} else {
						updatedNativeRef = true
					}
				}
			}
			if sess, err := s.store.GetSession(ctx, sessionID); err == nil {
				nextStatus := sess.Status
				shouldDrain := false
				if res.Status == "succeeded" && cmdErr == nil {
					switch cmd.Action {
					case "session.start", "session.send":
						nextStatus = protocol.StatusIdle
						shouldDrain = true
					case "session.stop":
						nextStatus = protocol.StatusIdle
					}
				} else if res.Status == "failed" {
					nextStatus = protocol.StatusError
				}
				if nextStatus != sess.Status {
					_ = s.store.UpdateSessionStatus(ctx, sessionID, nextStatus, sess.LastSeq)
				}
				if nextStatus == protocol.StatusIdle || nextStatus == protocol.StatusError || nextStatus == protocol.StatusStopped {
					s.clearPendingApprovals(sessionID)
				}
				if nextStatus != sess.Status || updatedNativeRef {
					if updatedSess, err := s.store.GetSession(ctx, sessionID); err == nil {
						s.broker.Publish("session.updated", updatedSess)
					}
				}
				if shouldDrain {
					go s.drainPromptQueue(context.Background(), sessionID)
				}
			}
		}
		if cmdErr == nil && res.Status == "succeeded" && (cmd.Action == "agy.refresh_quota" || cmd.Action == "agy.set_group") && len(res.Output) > 0 {
			var agyOut struct {
				AGYSlots []protocol.AGYSlotSummary `json:"agy_slots"`
			}
			if json.Unmarshal(res.Output, &agyOut) == nil && agyOut.AGYSlots != nil {
				s.updateNodeAGYSlots(ctx, nodeID, agyOut.AGYSlots)
			}
		}
		if cmdErr == nil && res.Status == "succeeded" && cmd.Action == "node.update_projects" && len(res.Output) > 0 {
			var projOut struct {
				Projects     []string               `json:"projects"`
				ProjectRoots []protocol.ProjectRoot `json:"project_roots"`
			}
			if json.Unmarshal(res.Output, &projOut) == nil && (projOut.Projects != nil || projOut.ProjectRoots != nil) {
				s.updateNodeProjects(ctx, nodeID, projOut.Projects, projOut.ProjectRoots)
			}
		}
		cmdPayload := map[string]any{
			"command_id": res.CommandID,
			"session_id": sessionID,
			"node_id":    nodeID,
			"status":     res.Status,
			"error_code": res.ErrorCode,
			"message":    res.Message,
		}
		if outVal := formatSSECommandOutput(res.Output); outVal != nil {
			cmdPayload["output"] = outVal
		}
		s.broker.Publish("command.updated", cmdPayload)
		if s.workflow != nil {
			if _, wfErr := s.workflow.OnCommandResult(ctx, res.CommandID, res.Status, res.Output, res.Message); wfErr != nil {
				s.logger.Warn("workflow command result handling failed", "command_id", res.CommandID, "err", wfErr)
			}
		}

	case protocol.FrameStreamEvent:
		events, err := decodeStreamEvents(frame)
		if err != nil {
			s.logger.Warn("invalid stream_event frame", "node_id", nodeID, "err", err)
			return
		}
		if len(events) == 0 {
			return
		}
		s.handleStreamEventsBatch(ctx, nodeID, events)

	case protocol.FrameSessionSync:
		syncPayload, err := protocol.DecodePayload[protocol.SessionSyncPayload](frame)
		if err != nil {
			s.logger.Warn("invalid session_sync frame", "node_id", nodeID, "err", err)
			return
		}
		for _, entry := range syncPayload.Sessions {
			sess, _, err := s.store.UpsertDiscoveredSession(ctx, nodeID, store.DiscoveredSessionInput{
				NativeID:     entry.NativeID,
				Engine:       entry.Engine,
				Project:      entry.Project,
				Title:        entry.Title,
				Status:       entry.Status,
				AccountSlot:  entry.AccountSlot,
				WorkDir:      entry.WorkDir,
				Capabilities: entry.Capabilities,
				UpdatedAt:    entry.UpdatedAt,
			})
			if err != nil {
				s.logger.Warn("failed to upsert discovered session", "node_id", nodeID, "native_id", entry.NativeID, "err", err)
				continue
			}
			if len(entry.RecentEvents) > 0 {
				var maxSeq int64
				for i := range entry.RecentEvents {
					if entry.RecentEvents[i].SessionID == "" || entry.RecentEvents[i].SessionID == entry.NativeID {
						entry.RecentEvents[i].SessionID = sess.ID
					}
					if entry.RecentEvents[i].Seq > maxSeq {
						maxSeq = entry.RecentEvents[i].Seq
					}
				}
				if err := s.store.AppendCachedEvents(ctx, entry.RecentEvents); err != nil {
					s.logger.Warn("failed to cache session_sync recent events", "session_id", sess.ID, "err", err)
				} else if maxSeq > sess.LastSeq {
					if err := s.store.UpdateSessionStatus(ctx, sess.ID, sess.Status, maxSeq); err == nil {
						sess.LastSeq = maxSeq
					}
				}
			}
			if sess.Status == protocol.StatusIdle || sess.Status == protocol.StatusError || sess.Status == protocol.StatusStopped {
				s.clearPendingApprovals(sess.ID)
			}
			s.broker.Publish("session.updated", sess)
		}
		if len(syncPayload.AGYSlots) > 0 {
			if node, err := s.store.GetNode(ctx, nodeID); err == nil {
				telemetry := node.Telemetry
				telemetry.AGYSlots = syncPayload.AGYSlots
				if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, "online", telemetry, time.Now().UTC()); err != nil {
					s.logger.Warn("failed to update agy_slots telemetry", "node_id", nodeID, "err", err)
				} else {
					s.publishNodeUpdated(nodeID)
				}
			} else {
				s.publishNodeUpdated(nodeID)
			}
		}

	case protocol.FrameTurnResult:
		turn, err := protocol.DecodePayload[protocol.TurnDiffPayload](frame)
		if err != nil {
			s.logger.Warn("invalid turn_result frame", "node_id", nodeID, "err", err)
			return
		}
		sessionID := turn.SessionID
		if sessionID == "" && turn.CommandID != "" {
			if cmd, cmdErr := s.store.GetCommand(ctx, turn.CommandID); cmdErr == nil {
				sessionID = cmd.SessionID
			}
		}
		files := turn.Files
		if files == nil {
			files = []protocol.DiffFileStat{}
		}
		diffStatBytes, err := json.Marshal(files)
		if err != nil {
			s.logger.Warn("failed to marshal turn diff files", "session_id", sessionID, "err", err)
			return
		}
		saved, err := s.store.SaveTurnResult(ctx, store.TurnResultRecord{
			ID:           turn.TurnID,
			SessionID:    sessionID,
			CommandID:    turn.CommandID,
			TurnIndex:    turn.TurnIndex,
			Status:       turn.Status,
			Summary:      turn.Summary,
			DiffStatJSON: diffStatBytes,
			DiffPatch:    turn.DiffPatch,
			TokensIn:     turn.TokensIn,
			TokensOut:    turn.TokensOut,
			CostUSD:      turn.CostUSD,
			CreatedAt:    turn.CreatedAt,
		})
		if err != nil {
			s.logger.Warn("failed to save turn result", "session_id", sessionID, "err", err)
			return
		}
		if sessionID != "" {
			s.clearPendingApprovals(sessionID)
		}
		if sessionID != "" && turn.AccountSlot > 0 {
			if err := s.store.UpdateSessionSlot(ctx, sessionID, turn.AccountSlot); err != nil {
				if !errors.Is(err, store.ErrNotFound) {
					s.logger.Warn("failed to update session slot from turn result", "session_id", sessionID, "slot", turn.AccountSlot, "err", err)
				}
			} else if updatedSess, getErr := s.store.GetSession(ctx, sessionID); getErr == nil {
				s.broker.Publish("session.updated", updatedSess)
			}
		}
		if turn.TokensIn > 0 || turn.TokensOut > 0 || turn.CostUSD > 0 {
			provider := ""
			if sessionID != "" {
				if sess, sessErr := s.store.GetSession(ctx, sessionID); sessErr == nil {
					provider = string(sess.Engine)
				}
			}
			if provider == "" {
				provider = "unknown"
			}
			if usageErr := s.store.RecordUsage(ctx, store.UsageRecord{
				SessionID:  sessionID,
				NodeID:     nodeID,
				Provider:   provider,
				Model:      turn.Model,
				TokensIn:   turn.TokensIn,
				TokensOut:  turn.TokensOut,
				CostUSD:    turn.CostUSD,
				RecordedAt: turn.CreatedAt,
			}); usageErr != nil {
				s.logger.Warn("failed to record turn usage", "session_id", sessionID, "err", usageErr)
			}
		}
		s.broker.Publish("turn.completed", saved)

	case protocol.FrameApprovalRequest:
		req, err := protocol.DecodePayload[protocol.ApprovalRequestPayload](frame)
		if err != nil {
			s.logger.Warn("invalid approval_request frame", "node_id", nodeID, "err", err)
			return
		}
		if req.NodeID == "" {
			req.NodeID = nodeID
		}
		if req.CreatedAt.IsZero() {
			req.CreatedAt = time.Now().UTC()
		}
		req.Command = protocol.RedactText(req.Command)
		req.Summary = protocol.RedactText(req.Summary)
		if len(req.Input) > 0 {
			req.Input = protocol.RedactJSON(req.Input)
		}
		if len(req.Args) > 0 {
			req.Args = protocol.RedactJSON(req.Args)
		}
		s.addPendingApproval(req)
		if req.SessionID != "" {
			if sess, err := s.store.GetSession(ctx, req.SessionID); err == nil {
				if err := s.store.UpdateSessionStatus(ctx, sess.ID, protocol.StatusWaitingApproval, sess.LastSeq); err == nil {
					if updated, err := s.store.GetSession(ctx, sess.ID); err == nil {
						s.broker.Publish("session.updated", updated)
					}
				}
			}
		}
		s.broker.Publish("approval.requested", req)
		if notifier := s.currentNotifier(); notifier != nil {
			toolLabel := strings.TrimSpace(req.ToolName)
			if toolLabel == "" {
				toolLabel = strings.TrimSpace(req.Tool)
			}
			if toolLabel == "" {
				toolLabel = "tool"
			}
			summaryDetail := strings.TrimSpace(req.Summary)
			if summaryDetail == "" {
				summaryDetail = strings.TrimSpace(req.Command)
			}
			summaryParts := []string{"node=" + req.NodeID, "tool=" + toolLabel}
			if summaryDetail != "" {
				summaryParts = append(summaryParts, summaryDetail)
			}
			var linkURL string
			if pub := strings.TrimSpace(s.cfg.PublicURL); pub != "" {
				linkURL = strings.TrimRight(pub, "/") + "/workspace?session=" + url.QueryEscape(req.SessionID)
			}
			ev := monitor.AlertEvent{
				Kind:       "approval.requested",
				Severity:   "warning",
				Title:      fmt.Sprintf("工具审批请求: %s", toolLabel),
				Summary:    protocol.RedactText(strings.Join(summaryParts, " · ")),
				NodeID:     req.NodeID,
				SessionID:  req.SessionID,
				LinkURL:    linkURL,
				OccurredAt: time.Now().UTC(),
			}
			go func(ev monitor.AlertEvent) {
				nCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
				defer cancel()
				if err := notifier.Notify(nCtx, ev); err != nil {
					s.logger.Warn("failed to dispatch approval notification", "request_id", req.RequestID, "err", err)
				}
			}(ev)
		}

	case protocol.FrameWorkflowStepLog:
		ev, err := protocol.DecodePayload[protocol.WorkflowStepLogPayload](frame)
		if err != nil {
			s.logger.Warn("invalid workflow.step_log frame", "node_id", nodeID, "err", err)
			return
		}
		if ev.EmittedAt.IsZero() {
			ev.EmittedAt = time.Now().UTC()
		}
		ev.Text = protocol.RedactText(ev.Text)
		if s.workflow != nil {
			s.workflow.AppendStepLog(ev)
		}
		s.broker.Publish("workflow.step_log", ev)

	case protocol.FrameAGYLoginEvent:
		ev, err := protocol.DecodePayload[protocol.AGYLoginEventPayload](frame)
		if err != nil {
			s.logger.Warn("invalid agy.login.event frame", "node_id", nodeID, "err", err)
			return
		}
		if ev.NodeID == "" {
			ev.NodeID = nodeID
		}
		if ev.AGYSlots != nil {
			s.updateNodeAGYSlots(ctx, nodeID, ev.AGYSlots)
		}
		s.broker.Publish("agy.login.event", ev)

	case protocol.FrameRPCResponse:
		resp, err := protocol.DecodePayload[protocol.RPCResponse](frame)
		if err != nil {
			s.logger.Warn("invalid rpc_response frame", "node_id", nodeID, "err", err)
			return
		}
		nc.ResolveRPC(frame.ID, resp)

	case protocol.FramePing:
		pong, err := protocol.NewFrame(protocol.FramePong, frame.ID, nil)
		if err == nil {
			_ = nc.SendFrame(ctx, pong)
		}

	case protocol.FramePong:
		// Keepalive acknowledged.

	default:
		s.logger.Debug("unhandled node frame type", "node_id", nodeID, "type", frame.Type)
	}
}

func (s *Server) updateNodeAGYSlots(ctx context.Context, nodeID string, slots []protocol.AGYSlotSummary) {
	node, err := s.store.GetNode(ctx, nodeID)
	if err != nil {
		s.logger.Warn("failed to load node for agy_slots update", "node_id", nodeID, "err", err)
		return
	}
	telemetry := node.Telemetry
	telemetry.AGYSlots = slots
	status := node.Status
	if status == "" {
		status = "online"
	}
	if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, status, telemetry, time.Now().UTC()); err != nil {
		s.logger.Warn("failed to update agy_slots telemetry", "node_id", nodeID, "err", err)
		return
	}
	s.publishNodeUpdated(nodeID)
}

func (s *Server) updateNodeProjects(ctx context.Context, nodeID string, projects []string, projectRoots []protocol.ProjectRoot) {
	node, err := s.store.GetNode(ctx, nodeID)
	if err != nil {
		s.logger.Warn("failed to load node for projects update", "node_id", nodeID, "err", err)
		return
	}
	telemetry := node.Telemetry
	telemetry.Projects = projects
	telemetry.ProjectRoots = projectRoots
	status := node.Status
	if status == "" {
		status = "online"
	}
	if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, status, telemetry, time.Now().UTC()); err != nil {
		s.logger.Warn("failed to update projects telemetry", "node_id", nodeID, "err", err)
		return
	}
	s.publishNodeUpdated(nodeID)
}

func (s *Server) publishNodeUpdated(nodeID string) {
	if node, err := s.store.GetNode(context.Background(), nodeID); err == nil {
		s.broker.Publish("node.updated", toNodeDTO(node, s.nodeHub.IsOnline(node.ID)))
		return
	}
	status := "offline"
	if s.nodeHub.IsOnline(nodeID) {
		status = "online"
	}
	s.broker.Publish("node.updated", map[string]any{
		"id":     nodeID,
		"status": status,
	})
}

func (s *Server) handleStreamEventsBatch(ctx context.Context, nodeID string, events []protocol.TranscriptEvent) {
	sessIDSet := make(map[string]struct{})
	for _, ev := range events {
		if ev.SessionID != "" {
			sessIDSet[ev.SessionID] = struct{}{}
		}
	}
	sessIDs := make([]string, 0, len(sessIDSet))
	for id := range sessIDSet {
		sessIDs = append(sessIDs, id)
	}
	sort.Strings(sessIDs)
	unlocks := make([]func(), 0, len(sessIDs))
	for _, id := range sessIDs {
		unlocks = append(unlocks, s.seqLocks.lock(id))
	}
	defer func() {
		for i := len(unlocks) - 1; i >= 0; i-- {
			unlocks[i]()
		}
	}()

	sessionsByID := make(map[string]store.SessionRecord, len(sessIDs))
	nextSeqBySession := make(map[string]int64, len(sessIDs))
	for _, id := range sessIDs {
		if sess, err := s.store.GetSession(ctx, id); err == nil {
			sessionsByID[id] = sess
			nextSeqBySession[id] = sess.LastSeq
		}
	}

	statusBySession := make(map[string]protocol.SessionStatus)
	for i := range events {
		ev := &events[i]
		if ev.SessionID != "" {
			nextSeq := nextSeqBySession[ev.SessionID]
			if ev.Seq <= nextSeq {
				ev.Seq = nextSeq + 1
			}
			nextSeqBySession[ev.SessionID] = ev.Seq

			if ev.Kind == "status" {
				var statusPayload struct {
					Status protocol.SessionStatus `json:"status"`
				}
				if json.Unmarshal(ev.Payload, &statusPayload) == nil && statusPayload.Status != "" {
					if norm, ok := protocol.NormalizeSessionStatus(statusPayload.Status); ok {
						statusBySession[ev.SessionID] = norm
					}
				}
			}
		}
	}

	if err := s.store.AppendCachedEvents(ctx, events); err != nil {
		s.logger.Warn("failed to cache stream events", "node_id", nodeID, "err", err)
		return
	}

	var updatedSessions []store.SessionRecord
	var drainSessions []string
	for _, sessID := range sessIDs {
		sess, ok := sessionsByID[sessID]
		if !ok {
			continue
		}
		maxSeq := nextSeqBySession[sessID]
		prevStatus := sess.Status
		nextStatus := sess.Status
		if st, hasStatus := statusBySession[sessID]; hasStatus {
			nextStatus = st
		}
		if maxSeq > sess.LastSeq || nextStatus != sess.Status {
			if err := s.store.UpdateSessionStatus(ctx, sessID, nextStatus, maxSeq); err == nil {
				if nextStatus == protocol.StatusIdle || nextStatus == protocol.StatusError || nextStatus == protocol.StatusStopped {
					s.clearPendingApprovals(sessID)
				}
				if updated, err := s.store.GetSession(ctx, sessID); err == nil {
					updatedSessions = append(updatedSessions, updated)
				}
				if prevStatus == protocol.StatusRunning && nextStatus == protocol.StatusIdle {
					drainSessions = append(drainSessions, sessID)
				}
			}
		}
	}

	for _, ev := range events {
		s.broker.Publish("session.event", map[string]any{
			"session_id": ev.SessionID,
			"event":      ev,
		})
	}
	for _, updated := range updatedSessions {
		s.broker.Publish("session.updated", updated)
	}
	for _, sessID := range drainSessions {
		go s.drainPromptQueue(context.Background(), sessID)
	}
}

const maxSSECommandOutputBytes = 8 * 1024

func formatSSECommandOutput(raw json.RawMessage) any {
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" || trimmed == "null" || trimmed == "{}" {
		return nil
	}
	if len(trimmed) <= maxSSECommandOutputBytes {
		var v any
		if json.Unmarshal([]byte(trimmed), &v) == nil {
			return v
		}
		return trimmed
	}
	return truncateUTF8Bytes(trimmed, maxSSECommandOutputBytes)
}

func truncateUTF8Bytes(s string, maxBytes int) string {
	if len(s) <= maxBytes {
		return s
	}
	cut := maxBytes
	for cut > 0 && !utf8.RuneStart(s[cut]) {
		cut--
	}
	return s[:cut]
}

func decodeStreamEvents(frame protocol.Frame) ([]protocol.TranscriptEvent, error) {
	trimmed := strings.TrimSpace(string(frame.Payload))
	if trimmed == "" {
		return nil, errors.New("empty stream_event payload")
	}
	if strings.HasPrefix(trimmed, "[") {
		var list []protocol.TranscriptEvent
		if err := json.Unmarshal(frame.Payload, &list); err != nil {
			return nil, err
		}
		return list, nil
	}
	var batch struct {
		Events []protocol.TranscriptEvent `json:"events"`
	}
	if err := json.Unmarshal(frame.Payload, &batch); err == nil && len(batch.Events) > 0 {
		return batch.Events, nil
	}
	var single protocol.TranscriptEvent
	if err := json.Unmarshal(frame.Payload, &single); err != nil {
		return nil, err
	}
	return []protocol.TranscriptEvent{single}, nil
}
