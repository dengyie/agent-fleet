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
	"sync"
	"time"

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

const (
	maxSecurityTelemetryKeys = 1024
	securityTelemetryWindow  = time.Minute
	securityTelemetryMaxAge  = time.Hour
)

func (s *Server) recordNodeBoundaryViolation(nodeID, reason string) {
	key := nodeID + "\x00" + reason
	now := time.Now().UTC()
	s.securityTelemetryMu.Lock()
	if len(s.securityTelemetryAt) >= maxSecurityTelemetryKeys {
		for existing, at := range s.securityTelemetryAt {
			if now.Sub(at) >= securityTelemetryMaxAge {
				delete(s.securityTelemetryAt, existing)
			}
		}
	}
	if previous, exists := s.securityTelemetryAt[key]; exists && now.Sub(previous) < securityTelemetryWindow {
		s.securityTelemetryMu.Unlock()
		return
	}
	if _, exists := s.securityTelemetryAt[key]; !exists && len(s.securityTelemetryAt) >= maxSecurityTelemetryKeys {
		s.securityTelemetryMu.Unlock()
		return
	}
	s.securityTelemetryAt[key] = now
	s.securityTelemetryMu.Unlock()
	s.logger.Warn("rejected node protocol mutation", "node_id", nodeID, "reason", reason)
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
	if !s.enterNodeWS() {
		writeError(w, http.StatusServiceUnavailable, "shutting_down", "hub is shutting down")
		return
	}
	defer s.wsWG.Done()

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
	defer func() {
		cancel()
		s.nodeHub.Unregister(node.ID, nc)
		if !s.nodeHub.IsOnline(node.ID) {
			s.cleanupNodeTerminals(node.ID, "node_disconnected")
			setErr := s.store.SetNodeStatus(context.Background(), node.ID, "offline")
			if setErr != nil && !errors.Is(setErr, store.ErrNotFound) {
				s.logger.Warn("failed to mark node offline", "node_id", node.ID, "err", setErr)
			}
			s.publishNodeUpdated(node.ID)
			if s.monitor != nil && setErr == nil && !s.isShuttingDown() {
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

	// Re-check after Register so a connection racing with BeginShutdown()+CloseAll()
	// exits immediately instead of blocking in Read until shutdown timeout.
	if s.isShuttingDown() {
		return
	}

	if err := s.store.SetNodeStatus(context.Background(), node.ID, "online"); err != nil {
		s.logger.Warn("failed to mark node online", "node_id", node.ID, "err", err)
	}
	s.publishNodeUpdated(node.ID)

	sessionSyncCh := make(chan protocol.SessionSyncPayload, 32)
	var syncWG sync.WaitGroup
	syncWG.Add(1)
	go func() {
		defer syncWG.Done()
		for {
			if sessCtx.Err() != nil {
				return
			}
			select {
			case <-sessCtx.Done():
				return
			case syncPayload, ok := <-sessionSyncCh:
				if !ok {
					return
				}
				s.processSessionSyncPayload(sessCtx, node.ID, nc, syncPayload)
			}
		}
	}()
	defer func() {
		cancel()
		close(sessionSyncCh)
		syncWG.Wait()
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
		s.handleNodeFrame(sessCtx, node.ID, nc, frame, sessionSyncCh)
	}
}

func (s *Server) dispatchQueuedSessionMessages(nodeID string, expected *realtime.NodeConn) {
	for batch := 0; batch < 5; batch++ {
		if s.isShuttingDown() || !s.nodeHub.IsCurrent(nodeID, expected) {
			return
		}
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		dispatchCtx := withExpectedNodeConn(ctx, expected)
		commands, err := s.store.ListQueuedSessionMessageCommands(dispatchCtx, nodeID, 100)
		if err != nil {
			cancel()
			if !s.isShuttingDown() {
				s.logger.Warn("failed to list queued session messages on reconnect", "node_id", nodeID, "err", err)
			}
			return
		}
		if len(commands) == 0 {
			cancel()
			return
		}
		for _, command := range commands {
			if s.isShuttingDown() || !s.nodeHub.IsCurrent(nodeID, expected) {
				cancel()
				return
			}
			// Reconnect replay shares the same lifecycle boundary as an HTTP
			// dispatch: once the command is accepted by the current socket, the
			// owning session must become running unless a fast terminal receipt
			// already projected its final state. Calling the application adapter
			// here keeps that state transition atomic with the durable dispatch
			// claim and avoids an idle session racing a subsequent /steer call.
			dispatched, dispatchErr := s.DispatchSessionCommand(dispatchCtx, command)
			if dispatchErr != nil || !dispatched {
				// A deterministic capability rejection is terminal for this
				// command, while a false dispatch means another caller won the
				// durable claim. Neither outcome invalidates this connection or
				// the later queue entries, so continue replaying the batch.
				if errors.Is(dispatchErr, realtime.ErrProtocolCapabilityRequired) || (dispatchErr == nil && !dispatched) {
					continue
				}
				if dispatchErr != nil {
					s.logger.Warn("queued session message dispatch outcome is unknown", "node_id", nodeID, "command_id", command.ID, "err", dispatchErr)
				}
				cancel()
				return
			}
		}
		cancel()
	}
}

// dispatchQueuedSessionAnswers recovers committed answers after a node
// reconnect. The durable claim makes the pending-only queue safe to race with
// a client-token replay and other Hub dispatch attempts.
func (s *Server) dispatchQueuedSessionAnswers(nodeID string, expected *realtime.NodeConn) {
	for batch := 0; batch < 5; batch++ {
		if s.isShuttingDown() || !s.nodeHub.IsCurrent(nodeID, expected) {
			return
		}
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		dispatchCtx := withExpectedNodeConn(ctx, expected)
		commands, err := s.store.ListQueuedSessionAnswerCommands(dispatchCtx, nodeID, 100)
		if err != nil {
			cancel()
			if !s.isShuttingDown() {
				s.logger.Warn("failed to list queued session answers on reconnect", "node_id", nodeID, "err", err)
			}
			return
		}
		if len(commands) == 0 {
			cancel()
			return
		}
		for _, command := range commands {
			if s.isShuttingDown() || !s.nodeHub.IsCurrent(nodeID, expected) {
				cancel()
				return
			}
			claimed, claimErr := s.store.ClaimPendingSessionAnswerDispatch(dispatchCtx, command.ID)
			if claimErr != nil || !claimed {
				continue
			}
			command.Status = "dispatch_unknown"
			if _, dispatchErr := s.tryDispatchCommandDetailed(dispatchCtx, command); dispatchErr != nil {
				s.logger.Warn("queued session answer dispatch outcome is unknown", "node_id", nodeID, "command_id", command.ID, "err", dispatchErr)
			}
		}
		cancel()
	}
}

func (s *Server) handleNodeFrame(ctx context.Context, nodeID string, nc *realtime.NodeConn, frame protocol.Frame, sessionSyncCh chan protocol.SessionSyncPayload) {
	switch frame.Type {
	case protocol.FrameHello:
		hello, err := protocol.DecodePayload[protocol.HelloPayload](frame)
		if err != nil {
			s.logger.Warn("invalid hello frame", "node_id", nodeID, "err", err)
			return
		}
		// A replaced handler may still have one frame buffered in its read
		// loop. Do not let that stale Hello mutate telemetry or negotiate
		// capabilities for a newer connection generation.
		if !s.nodeHub.IsCurrent(nodeID, nc) {
			return
		}
		if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, "online", hello.Telemetry, time.Now().UTC()); err != nil {
			s.logger.Warn("failed to persist hello telemetry", "node_id", nodeID, "err", err)
			return
		}
		if !s.nodeHub.IsCurrent(nodeID, nc) {
			return
		}
		if !nc.SetHelloCapabilities(hello.ProtocolCapabilities) {
			s.logger.Warn("node hello arrived after connection was closed or initialized", "node_id", nodeID)
			return
		}
		s.reconcileNodeTerminals(ctx, nodeID, hello.ActiveTerminals)
		// Queue replay starts only after this connection's Hello. Missing
		// protocol capabilities therefore fail closed for explicit slot zero.
		s.spawnNodeWSTask(func() { s.dispatchQueuedSessionMessages(nodeID, nc) })
		s.spawnNodeWSTask(func() { s.dispatchQueuedSessionAnswers(nodeID, nc) })
		s.publishNodeUpdated(nodeID)

	case protocol.FrameHeartbeat:
		hb, err := protocol.DecodePayload[heartbeatPayload](frame)
		if err != nil {
			s.logger.Warn("invalid heartbeat frame", "node_id", nodeID, "err", err)
			return
		}
		if !s.nodeHub.IsCurrent(nodeID, nc) {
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
		status := ""
		switch ack.Status {
		case "accepted":
			status = "running"
		case "rejected":
			status = "rejected"
		default:
			s.recordNodeBoundaryViolation(nodeID, "invalid_command_ack_status")
			return
		}
		cmd, changed, err := s.store.ApplyNodeCommandStatus(ctx, nodeID, ack.CommandID, "", status, "", ack.Reason, nil, nil)
		if err != nil {
			if !errors.Is(err, store.ErrNotFound) {
				s.logger.Warn("failed to apply node command ack", "node_id", nodeID, "err", err)
			} else {
				s.recordNodeBoundaryViolation(nodeID, "command_ack_not_owned")
			}
			return
		}
		if !changed {
			return
		}
		s.broker.Publish("command.updated", commandUpdatePayload(cmd.ID, nodeID, cmd.SessionID, cmd.Status, cmd.ErrorCode, cmd.Message, cmd.Output, ""))

	case protocol.FrameCommandResult:
		res, err := protocol.DecodePayload[protocol.CommandResult](frame)
		if err != nil {
			s.logger.Warn("invalid command_result frame", "node_id", nodeID, "err", err)
			return
		}
		if res.Status == "running" || !store.IsNodeCommandReceiptStatus(res.Status) {
			s.recordNodeBoundaryViolation(nodeID, "invalid_command_result_status")
			return
		}
		finishedAt := res.FinishedAt
		if finishedAt.IsZero() {
			finishedAt = time.Now().UTC()
		}
		cmd, changed, err := s.store.ApplyNodeCommandStatus(ctx, nodeID, res.CommandID, res.SessionID, res.Status, res.ErrorCode, res.Message, res.Output, &finishedAt)
		if err != nil {
			if !errors.Is(err, store.ErrNotFound) {
				s.logger.Warn("failed to apply node command result", "node_id", nodeID, "err", err)
			} else {
				s.recordNodeBoundaryViolation(nodeID, "command_result_not_owned")
			}
			return
		}
		if !changed {
			return
		}
		sessionID := cmd.SessionID
		var commandSession store.SessionRecord
		if sessionID != "" {
			commandSession, err = s.store.GetSessionForNode(ctx, sessionID, nodeID)
			if err != nil {
				s.recordNodeBoundaryViolation(nodeID, "command_session_owner_changed")
				return
			}
		}
		if sessionID != "" {
			sess, sessErr := s.store.GetSession(ctx, sessionID)
			if sessErr == nil && sess.NodeID != "" && sess.NodeID != nodeID {
				s.logger.Warn("ignoring command_result session update from non-owning node", "command_id", res.CommandID, "session_id", sessionID, "node_id", nodeID, "owner_node_id", sess.NodeID)
				return
			}
			updatedNativeRef := false
			if len(res.Output) > 0 {
				var outRef struct {
					NativeID string `json:"native_id"`
					WorkDir  string `json:"work_dir"`
				}
				if json.Unmarshal(res.Output, &outRef) == nil && (outRef.NativeID != "" || outRef.WorkDir != "") {
					if err := s.store.UpdateSessionNativeRefForNode(ctx, sessionID, nodeID, outRef.NativeID, outRef.WorkDir); err != nil {
						if !errors.Is(err, store.ErrNotFound) {
							s.logger.Warn("failed to update session native ref", "session_id", sessionID, "err", err)
						}
					} else {
						updatedNativeRef = true
					}
				}
			}
			if sess := commandSession; sess.ID != "" {
				nextStatus := sess.Status
				shouldDrain := false
				switch res.Status {
				case "succeeded":
					switch cmd.Action {
					case "session.start", "session.send":
						nextStatus = protocol.StatusIdle
						shouldDrain = true
					case "session.stop":
						nextStatus = protocol.StatusIdle
					}
				case "failed", "timed_out":
					nextStatus = protocol.StatusError
				case "cancelled":
					switch cmd.Action {
					case "session.start", "session.send", "session.stop":
						nextStatus = protocol.StatusIdle
					}
				case "rejected":
					switch cmd.Action {
					case "session.start", "session.send":
						nextStatus = protocol.StatusIdle
						shouldDrain = true
					case "session.stop":
						nextStatus = protocol.StatusIdle
					}
				}
				if nextStatus != sess.Status {
					_ = s.store.UpdateSessionStatusForNode(ctx, sessionID, nodeID, nextStatus, sess.LastSeq)
				}
				if nextStatus == protocol.StatusIdle || nextStatus == protocol.StatusError || nextStatus == protocol.StatusStopped {
					s.clearPendingApprovals(sessionID)
					s.clearPendingQuestions(sessionID)
				}
				if nextStatus != sess.Status || updatedNativeRef {
					if updatedSess, err := s.store.GetSessionForNode(ctx, sessionID, nodeID); err == nil {
						s.broker.Publish("session.updated", toSessionDTO(updatedSess))
					}
				}
				if shouldDrain {
					s.spawnNodeWSTask(func() { s.drainPromptQueue(context.Background(), sessionID) })
				}
			}
		}
		if res.Status == "succeeded" && (cmd.Action == "agy.refresh_quota" || cmd.Action == "agy.set_group" || cmd.Action == "agy.set_slot_config" || cmd.Action == "agy.logout") && len(res.Output) > 0 {
			var agyOut struct {
				AGYSlots []protocol.AGYSlotSummary `json:"agy_slots"`
			}
			if json.Unmarshal(res.Output, &agyOut) == nil && agyOut.AGYSlots != nil {
				s.updateNodeAGYSlots(ctx, nodeID, agyOut.AGYSlots)
			}
		}
		if res.Status == "succeeded" && cmd.Action == "agy.set_policy" && len(res.Output) > 0 {
			var policyOut struct {
				AGYPolicy *protocol.AGYPolicySummary `json:"agy_policy"`
			}
			if json.Unmarshal(res.Output, &policyOut) == nil && policyOut.AGYPolicy != nil {
				s.updateNodeAGYPolicy(ctx, nodeID, policyOut.AGYPolicy)
			}
		}
		if res.Status == "succeeded" && cmd.Action == "node.update_projects" && len(res.Output) > 0 {
			var projOut struct {
				Projects     []string               `json:"projects"`
				ProjectRoots []protocol.ProjectRoot `json:"project_roots"`
			}
			if json.Unmarshal(res.Output, &projOut) == nil && (projOut.Projects != nil || projOut.ProjectRoots != nil) {
				s.updateNodeProjects(ctx, nodeID, projOut.Projects, projOut.ProjectRoots)
			}
		}
		workDir := commandSession.WorkDir
		s.broker.Publish("command.updated", commandUpdatePayload(cmd.ID, nodeID, sessionID, cmd.Status, cmd.ErrorCode, cmd.Message, cmd.Output, workDir))
		if s.workflow != nil {
			if _, wfErr := s.workflow.OnCommandResult(ctx, cmd.ID, cmd.Status, cmd.Output, cmd.Message); wfErr != nil {
				s.logger.Warn("workflow command result handling failed", "command_id", cmd.ID, "err", wfErr)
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
		if syncPayload.NodeID != "" && syncPayload.NodeID != nodeID {
			s.recordNodeBoundaryViolation(nodeID, "session_sync_node_mismatch")
			return
		}
		if sessionSyncCh == nil {
			s.processSessionSyncPayload(ctx, nodeID, nc, syncPayload)
			return
		}
		select {
		case sessionSyncCh <- syncPayload:
		default:
			select {
			case <-sessionSyncCh:
			default:
			}
			select {
			case sessionSyncCh <- syncPayload:
			default:
			}
			s.logger.Warn("dropped oldest queued session_sync payload under backpressure", "node_id", nodeID)
		}

	case protocol.FrameTurnResult:
		turn, err := protocol.DecodePayload[protocol.TurnDiffPayload](frame)
		if err != nil {
			s.logger.Warn("invalid turn_result frame", "node_id", nodeID, "err", err)
			return
		}
		sessionID := turn.SessionID
		if turn.CommandID != "" {
			cmd, cmdErr := s.store.GetCommandForNode(ctx, turn.CommandID, nodeID)
			if cmdErr != nil {
				s.recordNodeBoundaryViolation(nodeID, "turn_command_not_owned")
				return
			}
			if sessionID != "" && sessionID != cmd.SessionID {
				s.recordNodeBoundaryViolation(nodeID, "turn_session_mismatch")
				return
			}
			sessionID = cmd.SessionID
		}
		if sessionID == "" {
			s.logger.Warn("ignored turn result without an owned session", "node_id", nodeID)
			return
		}
		if strings.TrimSpace(turn.CommandID) == "" && strings.TrimSpace(turn.TurnID) == "" {
			s.logger.Warn("ignored commandless turn result without a stable turn_id", "node_id", nodeID, "session_id", sessionID)
			return
		}
		turnSession, err := s.store.GetSessionForNode(ctx, sessionID, nodeID)
		if err != nil {
			s.recordNodeBoundaryViolation(nodeID, "turn_session_not_owned")
			return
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
		var planJSON, testSummaryJSON, subagentsJSON json.RawMessage
		if turn.Plan != nil {
			b, err := json.Marshal(turn.Plan)
			if err != nil {
				s.logger.Warn("failed to marshal turn plan", "session_id", sessionID, "err", err)
				return
			}
			planJSON = b
		}
		if turn.TestSummary != nil {
			b, err := json.Marshal(turn.TestSummary)
			if err != nil {
				s.logger.Warn("failed to marshal turn test summary", "session_id", sessionID, "err", err)
				return
			}
			testSummaryJSON = b
		}
		if turn.Subagents != nil {
			b, err := json.Marshal(turn.Subagents)
			if err != nil {
				s.logger.Warn("failed to marshal turn subagents", "session_id", sessionID, "err", err)
				return
			}
			subagentsJSON = b
		}
		provider := string(turnSession.Engine)
		if provider == "" {
			provider = "unknown"
		}
		usage := &store.UsageRecord{
			SessionID: sessionID,
			NodeID:    nodeID,
			Provider:  provider,
			Model:     turn.Model,
			TokensIn:  turn.TokensIn,
			TokensOut: turn.TokensOut,
			CostUSD:   turn.CostUSD,
		}
		turnRecord := store.TurnResultRecord{
			ID:              turn.TurnID,
			SessionID:       sessionID,
			CommandID:       turn.CommandID,
			TurnIndex:       turn.TurnIndex,
			Status:          turn.Status,
			Summary:         turn.Summary,
			DiffStatJSON:    diffStatBytes,
			DiffPatch:       turn.DiffPatch,
			TokensIn:        turn.TokensIn,
			TokensOut:       turn.TokensOut,
			CostUSD:         turn.CostUSD,
			NativeTurnID:    turn.NativeTurnID,
			Model:           turn.Model,
			AccountSlot:     turn.AccountSlot,
			CaptureState:    turn.CaptureState,
			PlanJSON:        planJSON,
			TestSummaryJSON: testSummaryJSON,
			SubagentsJSON:   subagentsJSON,
			CheckpointRef:   turn.CheckpointRef,
			CheckpointTree:  turn.CheckpointTree,
			CheckpointState: turn.CheckpointState,
			CreatedAt:       turn.CreatedAt,
		}
		turnRecord = sanitizeTurnResult(turnSession, turnRecord)
		saved, created, err := s.store.PersistTurnReceipt(ctx, turnRecord, nodeID, usage)
		if err != nil {
			s.logger.Warn("failed to save turn result", "session_id", sessionID, "err", err)
			return
		}
		// PersistTurnReceipt commits the immutable turn, usage, slot, and pending
		// event together. A replay is a no-op; an unpublished event is recovered
		// by the durable outbox worker.
		if !created {
			return
		}
		if sessionID != "" {
			s.clearPendingApprovals(sessionID)
			s.clearPendingQuestions(sessionID)
		}
		if turn.AccountSlot > 0 {
			if updatedSess, getErr := s.store.GetSessionForNode(ctx, sessionID, nodeID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updatedSess))
			} else {
				s.logger.Warn("failed to reload session after turn receipt", "session_id", sessionID, "err", getErr)
			}
		}
		if err := s.publishTurnResultEvent(ctx, saved.ID); err != nil {
			s.logger.Warn("failed to publish turn result event; receipt remains recoverable", "session_id", sessionID, "turn_id", saved.ID, "err", err)
		}

	case protocol.FrameApprovalRequest:
		req, err := protocol.DecodePayload[protocol.ApprovalRequestPayload](frame)
		if err != nil {
			s.logger.Warn("invalid approval_request frame", "node_id", nodeID, "err", err)
			return
		}
		if req.NodeID != "" && req.NodeID != nodeID {
			s.recordNodeBoundaryViolation(nodeID, "approval_node_mismatch")
			return
		}
		req.NodeID = nodeID
		if strings.TrimSpace(req.SessionID) == "" {
			s.recordNodeBoundaryViolation(nodeID, "approval_missing_session")
			return
		}
		if _, ownerErr := s.store.GetSessionForNode(ctx, req.SessionID, nodeID); ownerErr != nil {
			s.recordNodeBoundaryViolation(nodeID, "approval_session_not_owned")
			return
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
			if sess, err := s.store.GetSessionForNode(ctx, req.SessionID, nodeID); err == nil {
				if err := s.store.UpdateSessionStatusForNode(ctx, sess.ID, nodeID, protocol.StatusWaitingApproval, sess.LastSeq); err == nil {
					if updated, err := s.store.GetSessionForNode(ctx, sess.ID, nodeID); err == nil {
						s.broker.Publish("session.updated", toSessionDTO(updated))
					}
				}
			}
		}
		s.broker.Publish("approval.requested", req)
		if notifier := s.currentNotifier(); notifier != nil && !s.isShuttingDown() {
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
			s.spawnNodeWSTask(func() {
				nCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
				defer cancel()
				if err := notifier.Notify(nCtx, ev); err != nil {
					s.logger.Warn("failed to dispatch approval notification", "request_id", req.RequestID, "err", err)
				}
			})
		}

	case protocol.FrameQuestionRequest:
		req, err := protocol.DecodePayload[protocol.QuestionRequestPayload](frame)
		if err != nil {
			s.logger.Warn("invalid question_request frame", "node_id", nodeID, "err", err)
			return
		}
		if req.NodeID != "" && req.NodeID != nodeID {
			s.logger.Warn("ignoring question_request with mismatched node_id", "node_id", nodeID, "payload_node_id", req.NodeID, "session_id", req.SessionID)
			return
		}
		loadedSess, ownerErr := s.store.GetSessionForNode(ctx, req.SessionID, nodeID)
		if ownerErr != nil {
			s.recordNodeBoundaryViolation(nodeID, "question_session_not_owned")
			return
		}
		hasSess := true
		if req.Delivery == "native_permission" && req.CommandID == "" {
			s.recordNodeBoundaryViolation(nodeID, "permission_missing_command")
			return
		}
		if req.CommandID != "" {
			command, commandErr := s.store.GetCommandForNode(ctx, req.CommandID, nodeID)
			if commandErr != nil || command.SessionID != req.SessionID {
				s.recordNodeBoundaryViolation(nodeID, "question_command_mismatch")
				return
			}
		}
		if req.NodeID == "" {
			req.NodeID = nodeID
		}
		if req.CreatedAt.IsZero() {
			req.CreatedAt = time.Now().UTC()
		}
		req.Header = sanitizePublicText(req.Header, loadedSess.WorkDir)
		req.Prompt = sanitizePublicText(req.Prompt, loadedSess.WorkDir)
		if len(req.Options) > 0 {
			cleanOpts := make([]protocol.QuestionOption, len(req.Options))
			for i, opt := range req.Options {
				opt.Label = sanitizePublicText(opt.Label, loadedSess.WorkDir)
				opt.Description = sanitizePublicText(opt.Description, loadedSess.WorkDir)
				cleanOpts[i] = opt
			}
			req.Options = cleanOpts
		}
		_, err = s.savePendingQuestion(ctx, req)
		if err != nil {
			s.logger.Warn("failed to persist question request", "session_id", req.SessionID, "request_id", req.RequestID, "err", err)
			return
		}
		if hasSess {
			if err := s.store.UpdateSessionStatus(ctx, loadedSess.ID, protocol.StatusWaitingInput, loadedSess.LastSeq); err == nil {
				if updated, err := s.store.GetSession(ctx, loadedSess.ID); err == nil {
					s.broker.Publish("session.updated", toSessionDTO(updated))
				}
			}
		}
		s.broker.Publish("question.requested", req)
		if notifier := s.currentNotifier(); notifier != nil && !s.isShuttingDown() {
			header := strings.TrimSpace(req.Header)
			if header == "" {
				header = "等待确认"
			}
			summaryParts := []string{"node=" + req.NodeID}
			if promptDetail := strings.TrimSpace(req.Prompt); promptDetail != "" {
				summaryParts = append(summaryParts, promptDetail)
			}
			var linkURL string
			if pub := strings.TrimSpace(s.cfg.PublicURL); pub != "" {
				linkURL = strings.TrimRight(pub, "/") + "/workspace?session=" + url.QueryEscape(req.SessionID)
			}
			ev := monitor.AlertEvent{
				Kind:       "question.requested",
				Severity:   "info",
				Title:      fmt.Sprintf("输入提问等待回复: %s", header),
				Summary:    protocol.RedactText(strings.Join(summaryParts, " · ")),
				NodeID:     req.NodeID,
				SessionID:  req.SessionID,
				LinkURL:    linkURL,
				OccurredAt: time.Now().UTC(),
			}
			s.spawnNodeWSTask(func() {
				nCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
				defer cancel()
				if err := notifier.Notify(nCtx, ev); err != nil {
					s.logger.Warn("failed to dispatch question notification", "request_id", req.RequestID, "err", err)
				}
			})
		}

	case protocol.FrameWorkflowStepLog:
		ev, err := protocol.DecodePayload[protocol.WorkflowStepLogPayload](frame)
		if err != nil {
			s.logger.Warn("invalid workflow.step_log frame", "node_id", nodeID, "err", err)
			return
		}
		jobID := strings.TrimSpace(ev.JobID)
		if jobID == "" {
			s.recordNodeBoundaryViolation(nodeID, "workflow_log_missing_job")
			return
		}
		job, steps, getErr := s.store.GetJob(ctx, jobID)
		if getErr != nil {
			s.recordNodeBoundaryViolation(nodeID, "workflow_log_not_owned")
			return
		}
		owned := job.NodeID == nodeID
		if ev.StepID != "" {
			owned = false
			for _, st := range steps {
				if st.ID == ev.StepID {
					effNode := strings.TrimSpace(st.NodeID)
					if effNode == "" {
						effNode = strings.TrimSpace(job.NodeID)
					}
					owned = effNode == nodeID
					break
				}
			}
		} else if !owned {
			for _, st := range steps {
				if strings.TrimSpace(st.NodeID) == nodeID {
					owned = true
					break
				}
			}
		}
		if !owned {
			s.recordNodeBoundaryViolation(nodeID, "workflow_log_not_owned")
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
		if ev.NodeID != "" && ev.NodeID != nodeID {
			s.recordNodeBoundaryViolation(nodeID, "agy_login_node_mismatch")
			return
		}
		ev.NodeID = nodeID
		if ev.AGYSlots != nil {
			s.updateNodeAGYSlots(ctx, nodeID, ev.AGYSlots)
		}
		s.broker.Publish("agy.login.event", ev)

	case protocol.FrameTerminalOutput:
		payload, err := protocol.DecodePayload[protocol.TerminalOutputPayload](frame)
		if err != nil {
			s.logger.Warn("invalid terminal.output frame", "node_id", nodeID, "err", err)
			return
		}
		s.terminalsMu.RLock()
		meta, ok := s.activeTerminals[payload.TerminalID]
		s.terminalsMu.RUnlock()
		if !ok || meta.NodeID != nodeID || (payload.SessionID != "" && payload.SessionID != meta.SessionID) {
			s.recordNodeBoundaryViolation(nodeID, "terminal_not_owned")
			return
		}
		sessionID := payload.SessionID
		if sessionID == "" {
			sessionID = meta.SessionID
		}
		s.broker.Publish("terminal.output", map[string]any{
			"terminal_id": payload.TerminalID,
			"session_id":  sessionID,
			"node_id":     nodeID,
			"seq":         payload.Seq,
			"data_b64":    payload.DataB64,
		})

	case protocol.FrameTerminalExit:
		payload, err := protocol.DecodePayload[protocol.TerminalExitPayload](frame)
		if err != nil {
			s.logger.Warn("invalid terminal.exit frame", "node_id", nodeID, "err", err)
			return
		}
		s.terminalsMu.Lock()
		meta, ok := s.activeTerminals[payload.TerminalID]
		if !ok || meta.NodeID != nodeID || (payload.SessionID != "" && payload.SessionID != meta.SessionID) {
			s.terminalsMu.Unlock()
			s.recordNodeBoundaryViolation(nodeID, "terminal_not_owned")
			return
		}
		delete(s.activeTerminals, payload.TerminalID)
		s.terminalsMu.Unlock()

		sessionID := payload.SessionID
		if sessionID == "" {
			sessionID = meta.SessionID
		}
		s.broker.Publish("terminal.exit", map[string]any{
			"terminal_id": payload.TerminalID,
			"session_id":  sessionID,
			"node_id":     nodeID,
			"exit_code":   payload.ExitCode,
			"reason":      protocol.RedactText(payload.Reason),
		})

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

func sessionSyncInterruptReason(ctx context.Context, hub *realtime.NodeHub, nodeID string, nc *realtime.NodeConn) error {
	if ctx != nil && ctx.Err() != nil {
		return ctx.Err()
	}
	if hub != nil && !hub.IsCurrent(nodeID, nc) {
		return realtime.ErrNodeConnectionReplaced
	}
	return nil
}

func (s *Server) logSessionSyncInterrupted(nodeID string, processed, total int, reason error) {
	s.logger.Warn("session_sync interrupted before completion",
		"node_id", nodeID,
		"processed", processed,
		"total", total,
		"err", reason,
	)
}

func (s *Server) processSessionSyncPayload(ctx context.Context, nodeID string, nc *realtime.NodeConn, syncPayload protocol.SessionSyncPayload) {
	total := len(syncPayload.Sessions)
	for i, entry := range syncPayload.Sessions {
		if reason := sessionSyncInterruptReason(ctx, s.nodeHub, nodeID, nc); reason != nil {
			s.logSessionSyncInterrupted(nodeID, i, total, reason)
			return
		}
		if s.sessionSyncEntryHook != nil {
			s.sessionSyncEntryHook(ctx, nodeID, i)
			if reason := sessionSyncInterruptReason(ctx, s.nodeHub, nodeID, nc); reason != nil {
				s.logSessionSyncInterrupted(nodeID, i, total, reason)
				return
			}
		}
		sess, _, err := s.store.UpsertDiscoveredSession(ctx, nodeID, store.DiscoveredSessionInput{
			NativeID:      entry.NativeID,
			RotationGroup: entry.RotationGroup, Effort: entry.Effort, ClientVersion: entry.ClientVersion,
			StartedAt: entry.StartedAt, EndedAt: entry.EndedAt, Evidence: entry.Evidence, CaptureQuality: entry.CaptureQuality,
			Engine:       entry.Engine,
			Project:      entry.Project,
			Title:        entry.Title,
			Status:       entry.Status,
			AccountSlot:  entry.AccountSlot,
			Model:        entry.Model,
			Mode:         entry.Mode,
			WorkDir:      entry.WorkDir,
			Capabilities: entry.Capabilities,
			UpdatedAt:    entry.UpdatedAt,
		})
		if err != nil {
			if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
				s.logSessionSyncInterrupted(nodeID, i, total, err)
				return
			}
			s.logger.Warn("failed to upsert discovered session", "node_id", nodeID, "native_id", entry.NativeID, "err", err)
			continue
		}
		if len(entry.RecentEvents) > 0 {
			var maxSeq int64
			cleanEvents := make([]protocol.TranscriptEvent, 0, len(entry.RecentEvents))
			validEvents := true
			for _, event := range entry.RecentEvents {
				if event.SessionID != "" && event.SessionID != sess.ID && event.SessionID != entry.NativeID {
					validEvents = false
					break
				}
				event.SessionID = sess.ID
				if clean, keep := sanitizeTranscriptEvent(sess, event); keep {
					cleanEvents = append(cleanEvents, clean)
					if clean.Seq > maxSeq {
						maxSeq = clean.Seq
					}
				}
			}
			if !validEvents {
				s.recordNodeBoundaryViolation(nodeID, "session_sync_event_not_owned")
			} else if err := s.store.AppendCachedEventsWithClass(ctx, cleanEvents, "tail_seed"); err != nil {
				if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
					s.logSessionSyncInterrupted(nodeID, i, total, err)
					return
				}
				s.logger.Warn("failed to cache session_sync recent events", "session_id", sess.ID, "err", err)
			} else if maxSeq > sess.LastSeq {
				if err := s.store.UpdateSessionStatusForNode(ctx, sess.ID, nodeID, sess.Status, maxSeq); err == nil {
					sess.LastSeq = maxSeq
				} else if errors.Is(err, context.Canceled) || errors.Is(err, context.DeadlineExceeded) {
					s.logSessionSyncInterrupted(nodeID, i, total, err)
					return
				}
			}
		}
		if sess.Status == protocol.StatusIdle || sess.Status == protocol.StatusError || sess.Status == protocol.StatusStopped {
			s.clearPendingApprovals(sess.ID)
			s.clearPendingQuestions(sess.ID)
		}
		s.broker.Publish("session.updated", toSessionDTO(sess))
	}
	if len(syncPayload.AGYSlots) > 0 && ctx.Err() == nil && s.nodeHub.IsCurrent(nodeID, nc) {
		if node, err := s.store.GetNode(ctx, nodeID); err == nil {
			if ctx.Err() != nil || !s.nodeHub.IsCurrent(nodeID, nc) {
				return
			}
			telemetry := node.Telemetry
			telemetry.AGYSlots = syncPayload.AGYSlots
			if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, "online", telemetry, time.Now().UTC()); err != nil {
				if !errors.Is(err, context.Canceled) && !errors.Is(err, context.DeadlineExceeded) {
					s.logger.Warn("failed to update agy_slots telemetry", "node_id", nodeID, "err", err)
				}
			} else {
				s.publishNodeUpdated(nodeID)
			}
		} else if !errors.Is(err, context.Canceled) && !errors.Is(err, context.DeadlineExceeded) {
			s.publishNodeUpdated(nodeID)
		}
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

func (s *Server) updateNodeAGYPolicy(ctx context.Context, nodeID string, policy *protocol.AGYPolicySummary) {
	if policy == nil {
		return
	}
	node, err := s.store.GetNode(ctx, nodeID)
	if err != nil {
		s.logger.Warn("failed to load node for agy_policy update", "node_id", nodeID, "err", err)
		return
	}
	telemetry := node.Telemetry
	policyCopy := *policy
	telemetry.AGYPolicy = &policyCopy
	status := node.Status
	if status == "" {
		status = "online"
	}
	if err := s.store.UpdateNodeHeartbeat(ctx, nodeID, status, telemetry, time.Now().UTC()); err != nil {
		s.logger.Warn("failed to update agy_policy telemetry", "node_id", nodeID, "err", err)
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
	if len(events) == 0 {
		return
	}
	sessIDSet := make(map[string]struct{})
	for _, ev := range events {
		if ev.SessionID == "" {
			s.recordNodeBoundaryViolation(nodeID, "stream_event_missing_session")
			return
		}
		sessIDSet[ev.SessionID] = struct{}{}
	}
	sessIDs := make([]string, 0, len(sessIDSet))
	for id := range sessIDSet {
		sessIDs = append(sessIDs, id)
	}
	sort.Strings(sessIDs)
	unlocks := make([]func(), 0, len(sessIDs))
	for _, id := range sessIDs {
		unlocks = append(unlocks, s.sessions.LockSequence(id))
	}
	defer func() {
		for i := len(unlocks) - 1; i >= 0; i-- {
			unlocks[i]()
		}
	}()

	sessionsByID := make(map[string]store.SessionRecord, len(sessIDs))
	nextSeqBySession := make(map[string]int64, len(sessIDs))

	for _, id := range sessIDs {
		sess, err := s.store.GetSessionForNode(ctx, id, nodeID)
		if err != nil {
			s.recordNodeBoundaryViolation(nodeID, "stream_event_not_owned")
			return
		}
		sessionsByID[id] = sess
		nextSeqBySession[id] = sess.LastSeq
	}

	statusBySession := make(map[string]protocol.SessionStatus)
	safeEvents := make([]protocol.TranscriptEvent, 0, len(events))
	for _, incoming := range events {
		sess := sessionsByID[incoming.SessionID]
		ev, keep := sanitizeTranscriptEvent(sess, incoming)
		if !keep {
			continue
		}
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
		safeEvents = append(safeEvents, ev)
	}
	if len(safeEvents) == 0 {
		return
	}
	events = safeEvents

	if err := s.store.AppendCachedEvents(ctx, events); err != nil {
		s.logger.Warn("failed to cache stream events", "node_id", nodeID, "err", err)
		return
	}
	for i := range events {
		cursor, cursorErr := s.sessions.EncodeEventCursor(ctx, events[i].SessionID, events[i].HubCursor)
		if cursorErr != nil {
			s.logger.Warn("failed to encode ingested event cursor", "session_id", events[i].SessionID, "err", cursorErr)
			continue
		}
		events[i].Cursor = cursor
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
			if err := s.store.UpdateSessionStatusForNode(ctx, sessID, nodeID, nextStatus, maxSeq); err == nil {
				if nextStatus == protocol.StatusIdle || nextStatus == protocol.StatusError || nextStatus == protocol.StatusStopped {
					s.clearPendingApprovals(sessID)
					s.clearPendingQuestions(sessID)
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
		s.broker.Publish("session.updated", toSessionDTO(updated))
	}
	for _, sessID := range drainSessions {
		id := sessID
		s.spawnNodeWSTask(func() { s.drainPromptQueue(context.Background(), id) })
	}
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
