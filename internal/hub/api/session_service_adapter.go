package api

import (
	"context"
	"encoding/json"
	"strings"
	"time"

	hubsession "github.com/dengyie/agent-fleet/internal/hub/session"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	turnEventRecoveryBatchSize  = 100
	turnEventRecoveryMaxBatches = 5
)

func (s *Server) markSessionRunningForCommand(ctx context.Context, command store.CommandRecord) {
	if command.SessionID == "" {
		return
	}
	if changed, markErr := s.store.MarkSessionRunningForCommand(ctx, command.SessionID, command.NodeID, command.ID); markErr == nil && changed {
		if updated, getErr := s.store.GetSessionForNode(ctx, command.SessionID, command.NodeID); getErr == nil {
			s.broker.Publish("session.updated", toSessionDTO(updated))
		}
	}
}

// DispatchSessionCommand adapts the application use case to the existing signed
// Hub-to-Node command path.
func (s *Server) DispatchSessionCommand(ctx context.Context, command store.CommandRecord) (bool, error) {
	dispatched, err := s.tryDispatchCommandDetailed(ctx, command)
	if err != nil {
		return dispatched, err
	}
	if dispatched {
		s.markSessionRunningForCommand(ctx, command)
		return true, nil
	}
	if command.SessionID != "" {
		if current, getErr := s.store.GetCommand(ctx, command.ID); getErr == nil && (current.Status == "dispatched" || current.Status == "running") {
			s.markSessionRunningForCommand(ctx, command)
		}
	}
	return false, nil
}

// ReadSessionHistory adapts one bounded history query to the exact owning node.
func (s *Server) ReadSessionHistory(ctx context.Context, sess store.SessionRecord, query hubsession.HistoryQuery) (hubsession.HistoryResult, error) {
	if query.RequireExactContinuation && query.SourceBeforeCursor == "" && (query.BeforeSeq > 0 || query.BeforeEventID != "") {
		// A vendor sequence or event hint is not a stable cross-page boundary.
		// Cursor-mode history stops with an explicit gap rather than rescanning
		// an unbounded native transcript or guessing a continuation.
		return hubsession.HistoryResult{Available: true, HistoryGap: true}, nil
	}
	if sess.NodeID == "" || (query.BeforeSeq == 0 && sess.NativeID == "") || !s.nodeHub.IsOnline(sess.NodeID) {
		return hubsession.HistoryResult{}, nil
	}
	limit := query.Limit
	if limit < 1 {
		limit = 1
	}
	if limit > 100 {
		limit = 100
	}
	resp, err := s.nodeHub.CallNode(ctx, sess.NodeID, "session.read_history", protocol.ReadHistoryRequest{
		SessionID: sess.ID, NativeID: sess.NativeID, Engine: sess.Engine,
		AccountSlot: sess.AccountSlot, Project: sess.Project, WorkDir: sess.WorkDir,
		BeforeSeq: query.BeforeSeq, BeforeEventID: query.BeforeEventID, SourceBeforeCursor: query.SourceBeforeCursor, Limit: limit,
	}, 10*time.Second)
	if err != nil {
		return hubsession.HistoryResult{}, err
	}
	if !resp.OK {
		return hubsession.HistoryResult{}, nil
	}
	var history protocol.ReadHistoryResponse
	if err := json.Unmarshal(resp.Result, &history); err != nil {
		return hubsession.HistoryResult{}, err
	}
	quality := strings.TrimSpace(history.HistoryQuality)
	return hubsession.HistoryResult{Events: history.Events, HasMore: history.HasMore, Available: true, NextSourceCursor: history.NextSourceCursor, ExactContinuation: quality == "exact" && history.NextSourceCursor != "", HistoryGap: quality != "complete" && quality != "exact"}, nil
}

// ProjectTranscriptEvent implements the app-service projection seam with the
// same allowlist used by HTTP and SSE serialization.
func (s *Server) ProjectTranscriptEvent(sess store.SessionRecord, event protocol.TranscriptEvent) (protocol.TranscriptEvent, bool) {
	return sanitizeTranscriptEvent(sess, event)
}

// RepairPendingSessionMessageProjections repairs a bounded batch of transcript
// cache projections from already-committed command/queue payloads. It never
// dispatches a command or changes the accepted operation's runtime state.
func (s *Server) RepairPendingSessionMessageProjections(ctx context.Context) (int, error) {
	pending, err := s.store.ListPendingSessionMessageProjections(ctx, 100)
	if err != nil {
		return 0, err
	}
	completed := 0
	for _, operation := range pending {
		if operation.ProjectionText == "" {
			continue
		}
		if _, err := s.sessions.AppendUserMessageOperationEvent(ctx, operation.OperationID, operation.SessionID, operation.ProjectionText); err != nil {
			continue
		}
		if err := s.store.MarkSessionMessageProjectionComplete(ctx, operation.OperationID); err != nil {
			continue
		}
		completed++
	}
	return completed, nil
}

// RepairPendingTurnEvents republishes durable turn.completed outbox entries.
// Delivery is at-least-once: the Hub may crash after publish but before marking
// the row delivered, so clients should deduplicate by turn.id.
func (s *Server) RepairPendingTurnEvents(ctx context.Context) (int, error) {
	completed := 0
	var firstErr error
	for batch := 0; batch < turnEventRecoveryMaxBatches; batch++ {
		if err := ctx.Err(); err != nil {
			return completed, err
		}
		pending, err := s.store.ListTurnResultsPendingEvent(ctx, turnEventRecoveryBatchSize)
		if err != nil {
			return completed, err
		}
		if len(pending) == 0 {
			break
		}

		batchCompleted := 0
		for _, candidate := range pending {
			if err := ctx.Err(); err != nil {
				return completed, err
			}
			claimed, ok, claimErr := s.store.ClaimTurnResultEvent(ctx, candidate.ID, time.Minute)
			if claimErr != nil {
				if firstErr == nil {
					firstErr = claimErr
				}
				continue
			}
			if !ok {
				continue
			}
			if err := ctx.Err(); err != nil {
				return completed, err
			}
			if publishErr := s.publishPublicTurnResult(ctx, claimed); publishErr != nil {
				if firstErr == nil {
					firstErr = publishErr
				}
				continue
			}
			if markErr := s.store.MarkTurnResultEventPublished(ctx, claimed.ID); markErr != nil {
				if firstErr == nil {
					firstErr = markErr
				}
				continue
			}
			completed++
			batchCompleted++
		}
		// A short batch means the eligible queue was drained. If nothing in a
		// full batch could be claimed, every candidate is leased elsewhere or
		// failed; another immediate scan would only spin on the same rows.
		if len(pending) < turnEventRecoveryBatchSize || batchCompleted == 0 {
			break
		}
	}
	return completed, firstErr
}

func (s *Server) publishTurnResultEvent(ctx context.Context, turnID string) error {
	claimed, ok, err := s.store.ClaimTurnResultEvent(ctx, turnID, time.Minute)
	if err != nil || !ok {
		return err
	}
	if err := s.publishPublicTurnResult(ctx, claimed); err != nil {
		return err
	}
	return s.store.MarkTurnResultEventPublished(ctx, claimed.ID)
}

func (s *Server) publishPublicTurnResult(ctx context.Context, turn store.TurnResultRecord) error {
	sess, err := s.store.GetSession(ctx, turn.SessionID)
	if err != nil {
		s.logger.Warn("failed to load turn session for public projection", "turn_id", turn.ID, "err", err)
		return err
	}
	s.broker.Publish("turn.completed", publicTurnResult(sess, turn))
	return nil
}

type sessionPublisher struct{ server *Server }

func (p sessionPublisher) PublishSessionUpdated(sess store.SessionRecord) {
	p.server.broker.Publish("session.updated", toSessionDTO(sess))
}

func (p sessionPublisher) PublishSessionEvent(event protocol.TranscriptEvent) {
	p.server.broker.Publish("session.event", map[string]any{"session_id": event.SessionID, "event": event})
}

func (p sessionPublisher) PublishQueueUpdated(sessionID string, item store.PromptQueueItem) {
	p.server.broker.Publish("queue.updated", map[string]any{"session_id": sessionID, "item": item})
}

var _ hubsession.CommandDispatcher = (*Server)(nil)
var _ hubsession.HistoryReader = (*Server)(nil)
var _ hubsession.EventProjector = (*Server)(nil)
var _ hubsession.Publisher = sessionPublisher{}
