package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	maxColdHistoryEvents = 100
	maxColdHistoryBytes  = 1 << 20
	maxColdEventBytes    = 64 << 10
)

type ExpiredCursorError struct {
	EarliestCursor string
}

func (e *ExpiredCursorError) Error() string { return ErrCursorExpired.Error() }
func (e *ExpiredCursorError) Unwrap() error { return ErrCursorExpired }

func (s *Service) CursorEvents(ctx context.Context, principal auth.Principal, sessionID string, q EventQuery) (EventPage, error) {
	sess, err := s.Get(ctx, principal, sessionID)
	if err != nil {
		return EventPage{}, err
	}
	if q.Limit < 1 || q.Limit > 200 || (q.BeforeCursor != "" && q.AfterCursor != "") {
		return EventPage{}, fmt.Errorf("%w: invalid cursor event query", ErrInvalid)
	}
	cacheGeneration, _, err := s.store.CursorGenerations(ctx)
	if err != nil {
		return EventPage{}, fmt.Errorf("read event cursor generation: %w", err)
	}
	page := EventPage{Session: sess, Events: []protocol.TranscriptEvent{}}
	var beforeToken cursorPayload
	var afterPosition int64
	if q.BeforeCursor != "" {
		beforeToken, err = s.cursors.Decode(q.BeforeCursor, "before", sess.ID, cacheGeneration)
		if err != nil {
			return EventPage{}, err
		}
	} else if q.AfterCursor != "" {
		token, decodeErr := s.cursors.Decode(q.AfterCursor, "after", sess.ID, cacheGeneration)
		if decodeErr != nil {
			return EventPage{}, decodeErr
		}
		afterPosition = token.Position
	}

	switch {
	case q.AfterCursor != "":
		cached, err := s.store.ListCachedLiveEventsAfterCursor(ctx, sess.ID, afterPosition, q.Limit)
		if err != nil {
			return EventPage{}, err
		}
		if cached.Generation != cacheGeneration {
			return EventPage{}, ErrCursorExpired
		}
		if afterPosition > cached.LiveCursor || afterPosition > cached.GlobalHighWater {
			return EventPage{}, ErrInvalidCursor
		}
		if afterPosition > 0 {
			anchor, anchorErr := s.store.GetCachedEventByHubCursor(ctx, sess.ID, afterPosition)
			if errors.Is(anchorErr, store.ErrNotFound) {
				return EventPage{}, s.expiredCursor(ctx, sess.ID, cacheGeneration)
			}
			if anchorErr != nil {
				return EventPage{}, anchorErr
			}
			if anchor.CaptureClass != "live" {
				return EventPage{}, ErrInvalidCursor
			}
		}
		page.Events, page.HasMore = cached.Events, cached.HasMore
		page.AfterCursor, err = s.cursors.EncodeAfter(sess.ID, cacheGeneration, cached.LiveCursor)
		if err != nil {
			return EventPage{}, err
		}
		nextPosition := afterPosition
		if len(page.Events) > 0 {
			nextPosition = page.Events[len(page.Events)-1].HubCursor
		}
		page.NextAfterCursor, err = s.cursors.EncodeAfter(sess.ID, cacheGeneration, nextPosition)
		if err != nil {
			return EventPage{}, err
		}
		page.LiveCursor = page.AfterCursor
		page.EarliestCursor, err = encodeOptionalEventCursor(s.cursors, sess.ID, cacheGeneration, cached.EarliestLiveCursor)
		if err != nil {
			return EventPage{}, err
		}
		if len(page.Events) > 0 {
			oldest := page.Events[0]
			page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, oldest.HubCursor, "", cached.LiveCursor, oldest.Seq, oldest.EventID)
			if err != nil {
				return EventPage{}, err
			}
		}

	case q.BeforeCursor != "":
		position, sourceCursor := beforeToken.Position, beforeToken.Source
		cached := store.CachedEventPage{}
		if sourceCursor == "" {
			cached, err = s.store.ListCachedEventsBeforeCursor(ctx, sess.ID, position, q.Limit)
		} else {
			cached, err = s.store.ListCachedEventsBeforeCursor(ctx, sess.ID, position, 1)
			cached.Events = nil
			cached.HasMore = false
		}
		if err != nil {
			return EventPage{}, err
		}
		if cached.Generation != cacheGeneration {
			return EventPage{}, ErrCursorExpired
		}
		if position > cached.GlobalHighWater {
			return EventPage{}, ErrInvalidCursor
		}
		var anchor protocol.TranscriptEvent
		var anchorErr error
		if position > 0 {
			anchor, anchorErr = s.store.GetCachedEventByHubCursor(ctx, sess.ID, position)
		}
		if anchorErr != nil && !errors.Is(anchorErr, store.ErrNotFound) {
			return EventPage{}, anchorErr
		}
		if errors.Is(anchorErr, store.ErrNotFound) && sourceCursor == "" {
			return EventPage{}, s.expiredCursor(ctx, sess.ID, cacheGeneration)
		}
		page.EarliestCursor, err = encodeOptionalEventCursor(s.cursors, sess.ID, cacheGeneration, cached.EarliestLiveCursor)
		if err != nil {
			return EventPage{}, err
		}
		if len(cached.Events) > 0 {
			page.Events = cached.Events
			page.HasMore = cached.HasMore || sourceCursor != ""
			oldest := page.Events[0]
			page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, oldest.HubCursor, sourceCursor, beforeToken.LivePosition, beforeToken.BeforeSeq, beforeToken.BeforeEventID)
			if err != nil {
				return EventPage{}, err
			}
		} else {
			if sess.NodeID == "" || sess.NativeID == "" || s.history == nil {
				return EventPage{}, s.expiredCursor(ctx, sess.ID, cacheGeneration)
			}
			beforeSeq, beforeEventID := beforeToken.BeforeSeq, beforeToken.BeforeEventID
			if beforeSeq == 0 && beforeEventID == "" && anchorErr == nil {
				beforeSeq, beforeEventID = anchor.Seq, anchor.EventID
			}
			history, readErr := s.readCursorHistory(ctx, sess, HistoryQuery{
				BeforeSeq: beforeSeq, BeforeEventID: beforeEventID, SourceBeforeCursor: sourceCursor,
				RequireExactContinuation: true, Limit: min(q.Limit, maxColdHistoryEvents),
			})
			if readErr != nil || !history.Available {
				return EventPage{}, s.expiredCursor(ctx, sess.ID, cacheGeneration)
			}
			clean, truncated := s.cleanHistoryEvents(sess, history.Events, min(q.Limit, maxColdHistoryEvents))
			page.ColdSource = "node"
			page.HistoryGap = history.HistoryGap || truncated
			nextSource := history.NextSourceCursor
			canContinue := history.HasMore && history.ExactContinuation && nextSource != "" && !truncated
			if history.HasMore && !canContinue {
				page.HistoryGap = true
			}
			if len(clean) > 0 {
				if err := s.store.ReplaceSessionHistoryPage(ctx, sess.ID, clean); err != nil {
					return EventPage{}, err
				}
				page.Events = clean
			}
			page.HasMore = canContinue
			if len(page.Events) > 0 && canContinue {
				oldest := page.Events[0]
				page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, oldest.HubCursor, nextSource, beforeToken.LivePosition, oldest.Seq, oldest.EventID)
				if err != nil {
					page.BeforeCursor = ""
					page.HasMore = false
					page.HistoryGap = true
				}
			} else if len(page.Events) == 0 && canContinue {
				page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, position, nextSource, beforeToken.LivePosition, beforeToken.BeforeSeq, beforeToken.BeforeEventID)
				if err != nil {
					return EventPage{}, err
				}
			}
		}
		page.AfterCursor, err = s.cursors.EncodeAfter(sess.ID, cacheGeneration, beforeToken.LivePosition)
		if err != nil {
			return EventPage{}, err
		}
		page.NextAfterCursor = page.AfterCursor
		page.LiveCursor = page.AfterCursor

	default:
		cached, err := s.store.ListCachedEventTail(ctx, sess.ID, q.Limit)
		if err != nil {
			return EventPage{}, err
		}
		cacheGeneration = cached.Generation
		page.Events, page.HasMore = cached.Events, cached.HasMore
		livePosition := cached.LiveCursor
		var sourceCursor string
		var beforeSeq int64
		var beforeEventID string
		if len(page.Events) == 0 {
			if sess.NodeID != "" && sess.NativeID != "" && s.history != nil {
				history, readErr := s.readCursorHistory(ctx, sess, HistoryQuery{RequireExactContinuation: true, Limit: min(q.Limit, maxColdHistoryEvents)})
				if readErr != nil || !history.Available {
					page.ColdSource = "unavailable"
					page.HistoryGap = true
				} else {
					clean, truncated := s.cleanHistoryEvents(sess, history.Events, min(q.Limit, maxColdHistoryEvents))
					page.HistoryGap = history.HistoryGap || truncated
					page.ColdSource = "node"
					sourceCursor = history.NextSourceCursor
					canContinue := history.HasMore && history.ExactContinuation && sourceCursor != "" && !truncated
					if history.HasMore && !canContinue {
						page.HistoryGap = true
					}
					if len(clean) > 0 {
						if err := s.store.AppendCachedEventsWithClass(ctx, clean, "tail_seed"); err != nil {
							return EventPage{}, err
						}
						page.Events = clean
					}
					page.HasMore = canContinue
					updatedGeneration, _, generationErr := s.store.CursorGenerations(ctx)
					if generationErr != nil {
						return EventPage{}, generationErr
					}
					if updatedGeneration != cacheGeneration {
						return EventPage{}, ErrCursorExpired
					}
					if len(page.Events) > 0 {
						beforeSeq = page.Events[0].Seq
						beforeEventID = page.Events[0].EventID
					}
				}
			} else {
				page.ColdSource = "unavailable"
				page.HistoryGap = true
			}
		}
		page.AfterCursor, err = s.cursors.EncodeAfter(sess.ID, cacheGeneration, livePosition)
		if err != nil {
			return EventPage{}, err
		}
		page.LiveCursor = page.AfterCursor
		page.NextAfterCursor = page.AfterCursor
		page.EarliestCursor, err = encodeOptionalEventCursor(s.cursors, sess.ID, cacheGeneration, cached.EarliestLiveCursor)
		if err != nil {
			return EventPage{}, err
		}
		if len(page.Events) > 0 {
			oldest := page.Events[0]
			if beforeSeq == 0 {
				beforeSeq, beforeEventID = oldest.Seq, oldest.EventID
			}
			page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, oldest.HubCursor, sourceCursor, livePosition, beforeSeq, beforeEventID)
			if err != nil {
				page.BeforeCursor = ""
				page.HasMore = false
				page.HistoryGap = true
			}
		} else if sourceCursor != "" && page.HasMore {
			page.BeforeCursor, err = s.cursors.EncodeBefore(sess.ID, cacheGeneration, 0, sourceCursor, livePosition, 0, "")
			if err != nil {
				return EventPage{}, err
			}
		}
	}

	for i := range page.Events {
		page.Events[i].Cursor, err = s.cursors.EncodeEvent(sess.ID, cacheGeneration, page.Events[i].HubCursor)
		if err != nil {
			return EventPage{}, err
		}
	}
	return s.projectEventPage(page), nil
}

func (s *Service) readCursorHistory(ctx context.Context, sess store.SessionRecord, q HistoryQuery) (HistoryResult, error) {
	if s.history == nil {
		return HistoryResult{}, nil
	}
	if q.Limit < 1 {
		q.Limit = 1
	}
	if q.Limit > maxColdHistoryEvents {
		q.Limit = maxColdHistoryEvents
	}
	result, err := s.history.ReadSessionHistory(ctx, sess, q)
	if err != nil {
		return HistoryResult{}, err
	}
	if len(result.NextSourceCursor) > 512 || unsafeSourceCursor(result.NextSourceCursor) {
		result.NextSourceCursor = ""
		result.ExactContinuation = false
		result.HistoryGap = true
	}
	return result, nil
}

func (s *Service) cleanHistoryEvents(sess store.SessionRecord, events []protocol.TranscriptEvent, limit int) ([]protocol.TranscriptEvent, bool) {
	if limit < 1 || limit > maxColdHistoryEvents {
		limit = maxColdHistoryEvents
	}
	out := make([]protocol.TranscriptEvent, 0, min(len(events), limit))
	totalBytes := 0
	truncated := len(events) > limit
	for _, event := range events {
		if len(out) >= limit {
			break
		}
		if event.SessionID != "" && event.SessionID != sess.ID && event.SessionID != sess.NativeID {
			return nil, true
		}
		event.SessionID = sess.ID
		clean, keep := s.project(event, sess)
		if !keep {
			continue
		}
		encoded, err := json.Marshal(clean)
		if err != nil || len(encoded) > maxColdEventBytes || totalBytes+len(encoded) > maxColdHistoryBytes {
			truncated = true
			break
		}
		totalBytes += len(encoded)
		out = append(out, clean)
	}
	return out, truncated
}

func encodeOptionalEventCursor(codec *CursorCodec, sessionID, generation string, position int64) (string, error) {
	if position <= 0 {
		return "", nil
	}
	return codec.EncodeEvent(sessionID, generation, position)
}

func (s *Service) expiredCursor(ctx context.Context, sessionID, generation string) error {
	page, err := s.store.ListCachedEventTail(ctx, sessionID, 200)
	if err != nil || page.Generation != generation {
		return &ExpiredCursorError{}
	}
	var earliest int64
	for _, event := range page.Events {
		if earliest == 0 || event.HubCursor < earliest {
			earliest = event.HubCursor
		}
	}
	if page.EarliestLiveCursor > 0 && (earliest == 0 || page.EarliestLiveCursor < earliest) {
		earliest = page.EarliestLiveCursor
	}
	cursor, _ := encodeOptionalEventCursor(s.cursors, sessionID, generation, earliest)
	return &ExpiredCursorError{EarliestCursor: cursor}
}

func (s *Service) EncodeEventCursor(ctx context.Context, sessionID string, position int64) (string, error) {
	generation, _, err := s.store.CursorGenerations(ctx)
	if err != nil {
		return "", err
	}
	return s.cursors.EncodeEvent(sessionID, generation, position)
}

// EncodeEventCursors encodes cursors for a batch of events while querying
// CursorGenerations only once.
func (s *Service) EncodeEventCursors(ctx context.Context, events []protocol.TranscriptEvent) ([]string, error) {
	if len(events) == 0 {
		return nil, nil
	}
	generation, _, err := s.store.CursorGenerations(ctx)
	if err != nil {
		return nil, err
	}
	out := make([]string, len(events))
	for i, ev := range events {
		cursor, encErr := s.cursors.EncodeEvent(ev.SessionID, generation, ev.HubCursor)
		if encErr != nil {
			continue
		}
		out[i] = cursor
	}
	return out, nil
}
