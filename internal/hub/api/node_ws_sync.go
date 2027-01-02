package api

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"sort"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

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

func tailSeedIngestionKey(ev protocol.TranscriptEvent) string {
	h := sha256.New()
	_, _ = h.Write([]byte(ev.EventID))
	_, _ = h.Write([]byte{0})
	_, _ = h.Write([]byte(strconv.FormatInt(ev.Seq, 10)))
	_, _ = h.Write([]byte{0})
	_, _ = h.Write([]byte(ev.Kind))
	_, _ = h.Write([]byte{0})
	_, _ = h.Write(ev.Payload)
	sum := h.Sum(nil)
	return "tail_seed:" + hex.EncodeToString(sum[:16])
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
		sess, created, changed, err := s.store.UpsertDiscoveredSessionDetailed(ctx, nodeID, store.DiscoveredSessionInput{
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
		maxSeqUpdated := false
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
					if clean.IngestionKey == "" {
						clean.IngestionKey = tailSeedIngestionKey(clean)
					}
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
					maxSeqUpdated = true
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
		if created || changed || maxSeqUpdated {
			s.broker.PublishWithMeta("session.updated", sess.ID, sess.NodeID, "", toSessionDTO(sess), false)
		}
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
	if cursors, cursorErr := s.sessions.EncodeEventCursors(ctx, events); cursorErr != nil {
		s.logger.Warn("failed to encode ingested event cursors", "node_id", nodeID, "err", cursorErr)
	} else {
		for i := range events {
			if i < len(cursors) {
				events[i].Cursor = cursors[i]
			}
		}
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
