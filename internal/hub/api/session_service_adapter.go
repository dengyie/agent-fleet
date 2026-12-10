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

// DispatchSessionCommand adapts the application use case to the existing signed
// Hub-to-Node command path.
func (s *Server) DispatchSessionCommand(ctx context.Context, command store.CommandRecord) (bool, error) {
	dispatched, err := s.tryDispatchCommandDetailed(ctx, command)
	if err != nil || !dispatched {
		return dispatched, err
	}
	if command.SessionID != "" {
		if sess, getErr := s.store.GetSessionForNode(ctx, command.SessionID, command.NodeID); getErr == nil {
			if sess.Status != protocol.StatusRunning {
				_ = s.store.UpdateSessionStatusForNode(ctx, sess.ID, command.NodeID, protocol.StatusRunning, sess.LastSeq)
			}
			if updated, getErr := s.store.GetSessionForNode(ctx, sess.ID, command.NodeID); getErr == nil {
				s.broker.Publish("session.updated", toSessionDTO(updated))
			}
		}
	}
	return true, nil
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
