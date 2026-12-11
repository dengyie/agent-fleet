package session

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/realtime"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

var (
	ErrUnauthorized = errors.New("session operation requires an authenticated operator")
	ErrInvalid      = errors.New("invalid session operation")
)

type Service struct {
	store      *store.Store
	dispatcher CommandDispatcher
	history    HistoryReader
	publisher  Publisher
	projector  EventProjector
	cursors    *CursorCodec

	sequenceLocks keyedLocks
}

func NewService(st *store.Store, dispatcher CommandDispatcher, history HistoryReader, publisher Publisher, projector EventProjector, cursorSecret []byte) (*Service, error) {
	if st == nil {
		return nil, errors.New("session store is required")
	}
	cursors, err := NewCursorCodec(cursorSecret)
	if err != nil {
		return nil, err
	}
	return &Service{
		store: st, dispatcher: dispatcher, history: history, publisher: publisher, projector: projector,
		cursors:       cursors,
		sequenceLocks: newKeyedLocks(),
	}, nil
}

type ListQuery struct {
	Filter          store.SessionFilter
	IncludeArchived bool
}

type SessionPage struct {
	Sessions      []store.SessionRecord
	ArchivedCount int64
}

type DirectoryPage struct{ StorePage store.SessionDirectoryPage }

type DirectoryResult struct {
	Sessions   []store.SessionRecord
	NextCursor string
	HasMore    bool
}

type HistoryQuery struct {
	BeforeSeq                int64
	BeforeEventID            string
	SourceBeforeCursor       string
	RequireExactContinuation bool
	Limit                    int
}

type HistoryResult struct {
	Events            []protocol.TranscriptEvent
	HasMore           bool
	Available         bool
	NextSourceCursor  string
	ExactContinuation bool
	HistoryGap        bool
}

type EventQuery struct {
	BeforeSeq    int64
	AfterSeq     int64
	BeforeCursor string
	AfterCursor  string
	CursorMode   bool
	Limit        int
}

type EventPage struct {
	Session         store.SessionRecord
	Events          []protocol.TranscriptEvent
	HasMore         bool
	ColdSource      string
	HistoryGap      bool
	BeforeCursor    string
	AfterCursor     string
	NextAfterCursor string
	LiveCursor      string
	EarliestCursor  string
}

type AppendRequest struct {
	Text                string
	ClientToken         string
	AccountSlot         int
	AccountSlotExplicit bool
	RotationGroup       string
	Model               string
	Effort              string
	Mode                string
}

type AppendReceipt struct {
	OperationID  string
	ReceiptState string
	Status       string
	CommandID    string
	QueueItemID  string
	QueuedItem   *store.PromptQueueItem
}

func (s *Service) List(ctx context.Context, principal auth.Principal, q ListQuery) (SessionPage, error) {
	if err := s.requirePrincipal(ctx, principal); err != nil {
		return SessionPage{}, err
	}
	sessions, archivedCount, err := s.store.ListSessionsWithOptions(ctx, q.Filter, q.IncludeArchived)
	if err != nil {
		return SessionPage{}, fmt.Errorf("list sessions: %w", err)
	}
	return SessionPage{Sessions: sessions, ArchivedCount: int64(archivedCount)}, nil
}

func (s *Service) ListDirectory(ctx context.Context, principal auth.Principal, generation string, snapshot, last int64, limit int) (DirectoryPage, error) {
	if err := s.requirePrincipal(ctx, principal); err != nil {
		return DirectoryPage{}, err
	}
	page, err := s.store.ListSessionDirectoryPage(ctx, generation, snapshot, last, limit)
	if err != nil {
		return DirectoryPage{}, err
	}
	return DirectoryPage{StorePage: page}, nil
}

func (s *Service) ListDirectoryCursor(ctx context.Context, principal auth.Principal, rawCursor string, limit int) (DirectoryResult, error) {
	if err := s.requirePrincipal(ctx, principal); err != nil {
		return DirectoryResult{}, err
	}
	if limit < 1 || limit > 200 {
		return DirectoryResult{}, fmt.Errorf("%w: invalid directory limit", ErrInvalid)
	}
	_, generation, err := s.store.CursorGenerations(ctx)
	if err != nil {
		return DirectoryResult{}, err
	}
	var expectedGeneration string
	var snapshot, last int64
	if rawCursor != "" {
		p, decodeErr := s.cursors.Decode(rawCursor, "directory", "", generation)
		if decodeErr != nil {
			return DirectoryResult{}, decodeErr
		}
		expectedGeneration = p.Generation
		snapshot, last = p.Snapshot, p.Position
	}
	page, err := s.store.ListSessionDirectoryPage(ctx, expectedGeneration, snapshot, last, limit)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) && rawCursor != "" {
			return DirectoryResult{}, ErrInvalidCursor
		}
		return DirectoryResult{}, err
	}
	result := DirectoryResult{Sessions: page.Sessions, HasMore: page.HasMore}
	if page.HasMore {
		result.NextCursor, err = s.cursors.EncodeDirectory(page.Generation, page.SnapshotSeq, page.LastSeq)
		if err != nil {
			return DirectoryResult{}, err
		}
	}
	return result, nil
}

func (s *Service) Get(ctx context.Context, principal auth.Principal, sessionID string) (store.SessionRecord, error) {
	if err := s.requirePrincipal(ctx, principal); err != nil {
		return store.SessionRecord{}, err
	}
	sess, err := s.store.GetSession(ctx, strings.TrimSpace(sessionID))
	if err != nil {
		return store.SessionRecord{}, err
	}
	return sess, nil
}

func (s *Service) Events(ctx context.Context, principal auth.Principal, sessionID string, q EventQuery) (EventPage, error) {
	sess, err := s.Get(ctx, principal, sessionID)
	if err != nil {
		return EventPage{}, err
	}
	if q.Limit < 1 || q.Limit > 1000 || q.BeforeSeq < 0 || q.AfterSeq < 0 || (q.BeforeSeq > 0 && q.AfterSeq > 0) {
		return EventPage{}, fmt.Errorf("%w: invalid event query", ErrInvalid)
	}
	events, hasMore, err := s.store.ListCachedEvents(ctx, sess.ID, q.BeforeSeq, q.AfterSeq, q.Limit)
	if err != nil {
		return EventPage{}, fmt.Errorf("query cached session events: %w", err)
	}
	page := EventPage{Session: sess, Events: events, HasMore: hasMore}
	coldBefore := q.BeforeSeq
	shouldFetchCold := (q.BeforeSeq > 0 && len(events) < q.Limit && sess.NodeID != "" && s.history != nil) ||
		(q.BeforeSeq == 0 && q.AfterSeq == 0 && len(events) == 0 && sess.NodeID != "" && sess.NativeID != "" && s.history != nil)
	if !shouldFetchCold {
		return s.projectEventPage(page), nil
	}
	need := q.Limit - len(events)
	if len(events) > 0 {
		coldBefore = events[0].Seq
	}
	history, readErr := s.history.ReadSessionHistory(ctx, sess, HistoryQuery{BeforeSeq: coldBefore, Limit: need})
	if readErr != nil {
		page.HistoryGap = true
		page.ColdSource = "unavailable"
		return s.projectEventPage(page), nil
	}
	if !history.Available {
		page.HistoryGap = true
		page.ColdSource = "unavailable"
		return s.projectEventPage(page), nil
	}
	cleanHistory := make([]protocol.TranscriptEvent, 0, len(history.Events))
	for _, event := range history.Events {
		if event.SessionID != "" && event.SessionID != sess.ID && event.SessionID != sess.NativeID {
			return s.projectEventPage(page), nil
		}
		event.SessionID = sess.ID
		if clean, keep := s.project(event, sess); keep {
			cleanHistory = append(cleanHistory, clean)
		}
	}
	history.Events = cleanHistory
	merged := mergeTranscriptEvents(history.Events, events)
	if len(history.Events) > 0 {
		if coldBefore == 0 {
			if err := s.store.ReplaceSessionEvents(ctx, sess.ID, merged); err == nil {
				events, hasMore, err = s.store.ListCachedEvents(ctx, sess.ID, q.BeforeSeq, q.AfterSeq, q.Limit)
				if err != nil {
					events = merged
					hasMore = history.HasMore
				}
			} else {
				events = merged
				hasMore = history.HasMore
			}
		} else {
			if err := s.store.AppendCachedEvents(ctx, history.Events); err != nil {
				return s.projectEventPage(page), nil
			}
			events = merged
			hasMore = history.HasMore
		}
	} else {
		events = merged
		hasMore = history.HasMore
	}
	page.Events, page.HasMore, page.ColdSource = events, hasMore, "node"
	// The deprecated sequence API has no opaque source continuation field. Even
	// when a bounded node page has an exact continuation, the legacy client
	// cannot follow it safely, so expose the incomplete-history state.
	page.HistoryGap = history.HistoryGap || history.HasMore || history.NextSourceCursor != ""
	return s.projectEventPage(page), nil
}

func (s *Service) Append(ctx context.Context, principal auth.Principal, sessionID string, req AppendRequest) (AppendReceipt, error) {
	if err := s.requirePrincipal(ctx, principal); err != nil {
		return AppendReceipt{}, err
	}
	sess, err := s.store.GetSession(ctx, strings.TrimSpace(sessionID))
	if err != nil {
		return AppendReceipt{}, err
	}
	if strings.TrimSpace(req.Text) == "" || req.AccountSlot < 0 || len([]rune(req.RotationGroup)) > 24 {
		return AppendReceipt{}, ErrInvalid
	}
	op, err := store.AcceptSessionMessageOperation(ctx, s.store, store.AcceptSessionMessageInput{
		OperatorID: principal.User.ID, SessionID: sess.ID, ClientToken: req.ClientToken, Text: req.Text,
		Options: store.SessionMessageOptions{
			AccountSlot: req.AccountSlot, AccountSlotExplicit: req.AccountSlotExplicit, RotationGroup: req.RotationGroup, Model: req.Model, Effort: req.Effort, Mode: req.Mode,
		},
	})
	if err != nil {
		switch {
		case errors.Is(err, store.ErrInvalidClientToken):
			return AppendReceipt{}, store.ErrInvalidClientToken
		case errors.Is(err, store.ErrOperatorUnauthorized):
			return AppendReceipt{}, ErrUnauthorized
		default:
			return AppendReceipt{}, err
		}
	}
	if sess.Archived && op.Created {
		if unarchived, unarchiveErr := s.store.SetSessionArchived(ctx, sess.ID, false); unarchiveErr == nil {
			sess = unarchived
			if s.publisher != nil {
				s.publisher.PublishSessionUpdated(sess)
			}
		}
	}
	if op.ProjectionPending && op.ProjectionText != "" {
		if _, projectionErr := s.appendUserMessageEvent(ctx, sess.ID, op.ProjectionText, "session-op:"+op.OperationID); projectionErr == nil {
			_ = s.store.MarkSessionMessageProjectionComplete(ctx, op.OperationID)
		}
	}
	if op.Created && op.Command != nil && s.dispatcher != nil {
		if dispatched, dispatchErr := s.dispatcher.DispatchSessionCommand(ctx, *op.Command); dispatchErr != nil {
			if errors.Is(dispatchErr, realtime.ErrProtocolCapabilityRequired) {
				op.ReceiptState = "rejected"
			} else {
				op.ReceiptState = "dispatch_unknown"
				if err := s.store.SetSessionMessageReceiptState(context.WithoutCancel(ctx), op.OperationID, "dispatch_unknown"); err != nil {
					return AppendReceipt{}, err
				}
			}
		} else if dispatched {
			op.ReceiptState = "dispatched"
			if err := s.store.SetSessionMessageReceiptState(context.WithoutCancel(ctx), op.OperationID, "dispatched"); err != nil {
				return AppendReceipt{}, err
			}
		}
	}
	if op.QueueItem != nil && s.publisher != nil {
		s.publisher.PublishSessionUpdated(sess)
		s.publisher.PublishQueueUpdated(sess.ID, *op.QueueItem)
	}
	state := op.ReceiptState
	commandID := op.CommandID
	if op.Command != nil {
		if current, getErr := s.store.GetCommand(ctx, op.Command.ID); getErr == nil {
			switch current.Status {
			case "dispatched":
				state = "dispatched"
			case "running", "succeeded", "failed", "cancelled", "rejected", "timed_out":
				state = current.Status
			}
		}
	}
	if state == "" {
		state = "queued"
	}
	return AppendReceipt{OperationID: op.OperationID, ReceiptState: state, Status: statusForReceipt(state), CommandID: commandID, QueueItemID: op.QueueItemID, QueuedItem: op.QueueItem}, nil
}

func (s *Service) AppendUserMessageEvent(ctx context.Context, sessionID, text string) (int64, error) {
	return s.appendUserMessageEvent(ctx, sessionID, text, uuid.NewString())
}

func (s *Service) AppendUserMessageOperationEvent(ctx context.Context, operationID, sessionID, text string) (int64, error) {
	if strings.TrimSpace(operationID) == "" {
		return 0, ErrInvalid
	}
	return s.appendUserMessageEvent(ctx, sessionID, text, "session-op:"+operationID)
}

func (s *Service) appendUserMessageEvent(ctx context.Context, sessionID, text, eventID string) (int64, error) {
	unlock := s.LockSequence(sessionID)
	defer unlock()
	sess, err := s.store.GetSession(ctx, sessionID)
	if err != nil {
		return 0, err
	}
	nextSeq := sess.LastSeq + 1
	payload, err := json.Marshal(map[string]string{"text": text})
	if err != nil {
		return sess.LastSeq, err
	}
	event := protocol.TranscriptEvent{
		EventID: eventID, IngestionKey: eventID, SessionID: sessionID, Seq: nextSeq, Kind: "user_message",
		Payload: payload, EmittedAt: time.Now().UTC(),
	}
	clean, keep := s.project(event, sess)
	if !keep {
		return sess.LastSeq, errors.New("transcript event rejected by public projection")
	}
	persisted, inserted, err := s.store.AppendOperationEvent(ctx, clean)
	if err != nil {
		return sess.LastSeq, err
	}
	if err := s.store.AdvanceSessionSequence(ctx, sessionID, persisted.Seq); err != nil {
		return sess.LastSeq, err
	}
	persisted.Cursor, err = s.EncodeEventCursor(ctx, sessionID, persisted.HubCursor)
	if err != nil {
		return persisted.Seq, err
	}
	if inserted && s.publisher != nil {
		s.publisher.PublishSessionEvent(persisted)
	}
	return persisted.Seq, nil
}

func (s *Service) LockSequence(sessionID string) func() { return s.sequenceLocks.lock(sessionID) }

func statusForReceipt(state string) string {
	switch state {
	case "queued", "dispatch_unknown":
		return "queued"
	default:
		return "dispatched"
	}
}

func (s *Service) project(event protocol.TranscriptEvent, sess store.SessionRecord) (protocol.TranscriptEvent, bool) {
	if s.projector == nil {
		return protocol.TranscriptEvent{}, false
	}
	return s.projector.ProjectTranscriptEvent(sess, event)
}

func (s *Service) projectEventPage(page EventPage) EventPage {
	cleanEvents := make([]protocol.TranscriptEvent, 0, len(page.Events))
	for _, event := range page.Events {
		if clean, keep := s.project(event, page.Session); keep {
			cleanEvents = append(cleanEvents, clean)
		}
	}
	page.Events = cleanEvents
	return page
}

func (s *Service) requirePrincipal(ctx context.Context, principal auth.Principal) error {
	userID := strings.TrimSpace(principal.User.ID)
	if userID == "" {
		return ErrUnauthorized
	}
	user, err := s.store.GetUserByID(ctx, userID)
	if err != nil {
		if errors.Is(err, store.ErrNotFound) {
			return ErrUnauthorized
		}
		return fmt.Errorf("recheck session operator: %w", err)
	}
	if user.Disabled {
		return ErrUnauthorized
	}
	return nil
}

func mergeTranscriptEvents(older, newer []protocol.TranscriptEvent) []protocol.TranscriptEvent {
	byKey := make(map[string]protocol.TranscriptEvent, len(older)+len(newer))
	for _, event := range append(append([]protocol.TranscriptEvent(nil), older...), newer...) {
		key := event.EventID
		if key == "" {
			key = "seq:" + strconv.FormatInt(event.Seq, 10)
		}
		byKey[key] = event
	}
	out := make([]protocol.TranscriptEvent, 0, len(byKey))
	for _, event := range byKey {
		out = append(out, event)
	}
	sort.Slice(out, func(i, j int) bool {
		if out[i].Seq != out[j].Seq {
			return out[i].Seq < out[j].Seq
		}
		return out[i].EmittedAt.Before(out[j].EmittedAt)
	})
	return out
}

type keyedLockEntry struct {
	mu   sync.Mutex
	refs int
}

type keyedLocks struct {
	mu      sync.Mutex
	entries map[string]*keyedLockEntry
}

func newKeyedLocks() keyedLocks { return keyedLocks{entries: make(map[string]*keyedLockEntry)} }

func (m *keyedLocks) lock(key string) func() {
	m.mu.Lock()
	entry := m.entries[key]
	if entry == nil {
		entry = &keyedLockEntry{}
		m.entries[key] = entry
	}
	entry.refs++
	m.mu.Unlock()
	entry.mu.Lock()
	return func() {
		entry.mu.Unlock()
		m.mu.Lock()
		entry.refs--
		if entry.refs <= 0 {
			delete(m.entries, key)
		}
		m.mu.Unlock()
	}
}
