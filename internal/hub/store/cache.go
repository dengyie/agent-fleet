package store

import (
	"context"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
	"github.com/google/uuid"
)

const (
	defaultCacheMaxAge        = 72 * time.Hour
	defaultCacheMaxPerSession = 100
	defaultCacheMaxTotalBytes = int64(256 * 1024 * 1024)
	maxTextPreviewRunes       = 1024
)

type CacheStats struct {
	EventCount   int64 `json:"event_count"`
	SessionCount int64 `json:"session_count"`
	DBBytes      int64 `json:"db_bytes"`
}

type CachedEventPage struct {
	Events             []protocol.TranscriptEvent
	HasMore            bool
	LiveCursor         int64
	EarliestLiveCursor int64
	Generation         string
	GlobalHighWater    int64
}

func (s *Store) CursorGenerations(ctx context.Context) (cacheGeneration, directoryGeneration string, err error) {
	s.cursorGenMu.RLock()
	cacheGeneration = s.cachedCacheGen
	directoryGeneration = s.cachedDirGen
	s.cursorGenMu.RUnlock()
	if cacheGeneration != "" && directoryGeneration != "" {
		return cacheGeneration, directoryGeneration, nil
	}
	if cacheGeneration == "" {
		if err = s.cacheReaderDB().QueryRowContext(ctx, `SELECT cursor_generation FROM cache_metadata WHERE id=1`).Scan(&cacheGeneration); err != nil {
			return "", "", err
		}
	}
	if directoryGeneration == "" {
		if err = s.reader.QueryRowContext(ctx, `SELECT cursor_generation FROM directory_metadata WHERE id=1`).Scan(&directoryGeneration); err != nil {
			return "", "", err
		}
	}
	s.cursorGenMu.Lock()
	s.cachedCacheGen = cacheGeneration
	s.cachedDirGen = directoryGeneration
	s.cursorGenMu.Unlock()
	return cacheGeneration, directoryGeneration, nil
}

// AppendOperationEvent projects one committed user operation. It returns the
// persisted event on replay so callers neither allocate another sequence nor
// broadcast a duplicate. The cache transaction serializes repair and HTTP replay.
func (s *Store) AppendOperationEvent(ctx context.Context, event protocol.TranscriptEvent) (protocol.TranscriptEvent, bool, error) {
	tx, err := s.cacheDB.BeginTx(ctx, nil)
	if err != nil {
		return protocol.TranscriptEvent{}, false, err
	}
	defer func() { _ = tx.Rollback() }()
	var existing protocol.TranscriptEvent
	var payload, emitted string
	key := event.IngestionKey
	if key == "" {
		return protocol.TranscriptEvent{}, false, errors.New("operation event requires an ingestion key")
	}
	err = tx.QueryRowContext(ctx, `SELECT event_id, session_id, seq, kind, payload_json, emitted_at, hub_cursor, capture_class FROM cached_events WHERE session_id = ? AND ingestion_key = ?`, event.SessionID, key).
		Scan(&existing.EventID, &existing.SessionID, &existing.Seq, &existing.Kind, &payload, &emitted, &existing.HubCursor, &existing.CaptureClass)
	if err == nil {
		if existing.SessionID != event.SessionID {
			return protocol.TranscriptEvent{}, false, ErrConflict
		}
		existing.Payload = json.RawMessage(payload)
		existing.EmittedAt, err = parseTime(emitted)
		if err != nil {
			return protocol.TranscriptEvent{}, false, err
		}
		if existing.Kind != event.Kind || string(existing.Payload) != string(protocol.RedactJSON(event.Payload)) {
			return protocol.TranscriptEvent{}, false, ErrConflict
		}
		return existing, false, tx.Commit()
	}
	if !errors.Is(err, sql.ErrNoRows) {
		return protocol.TranscriptEvent{}, false, err
	}
	if err := insertCachedEventsOptionsTx(ctx, tx, []protocol.TranscriptEvent{event}, "live", []string{key}); err != nil {
		return protocol.TranscriptEvent{}, false, err
	}
	var count int
	if err := tx.QueryRowContext(ctx, `SELECT COUNT(*) FROM cached_events WHERE session_id = ? AND ingestion_key = ?`, event.SessionID, key).Scan(&count); err != nil {
		return protocol.TranscriptEvent{}, false, err
	}
	if count != 1 {
		return protocol.TranscriptEvent{}, false, ErrConflict
	}
	if err := tx.QueryRowContext(ctx, `SELECT hub_cursor,capture_class FROM cached_events WHERE session_id=? AND ingestion_key=?`, event.SessionID, key).Scan(&event.HubCursor, &event.CaptureClass); err != nil {
		return protocol.TranscriptEvent{}, false, err
	}
	return event, true, tx.Commit()
}

func (s *Store) AppendCachedEvents(ctx context.Context, events []protocol.TranscriptEvent) error {
	if len(events) == 0 {
		return nil
	}

	tx, err := s.cacheDB.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin append cached events: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if err := insertCachedEventsOptionsTx(ctx, tx, events, "live", nil); err != nil {
		return err
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit append cached events: %w", err)
	}
	return nil
}

func (s *Store) AppendCachedEventsWithClass(ctx context.Context, events []protocol.TranscriptEvent, captureClass string) error {
	if len(events) == 0 {
		return nil
	}
	if captureClass != "live" && captureClass != "tail_seed" && captureClass != "history" {
		return errors.New("invalid cached event capture class")
	}
	tx, err := s.cacheDB.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()
	if err := insertCachedEventsOptionsTx(ctx, tx, events, captureClass, nil); err != nil {
		return err
	}
	return tx.Commit()
}

func (s *Store) ReplaceSessionHistoryPage(ctx context.Context, sessionID string, events []protocol.TranscriptEvent) error {
	tx, err := s.cacheDB.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer func() { _ = tx.Rollback() }()
	if _, err := tx.ExecContext(ctx, `DELETE FROM cached_events WHERE session_id=? AND capture_class='history'`, sessionID); err != nil {
		return err
	}
	for i := range events {
		events[i].SessionID = sessionID
	}
	if len(events) > 0 {
		if err := insertCachedEventsOptionsTx(ctx, tx, events, "history", nil); err != nil {
			return err
		}
	}
	return tx.Commit()
}

// ReplaceSessionEvents atomically replaces all cached transcript events for sessionID with events.
func (s *Store) ReplaceSessionEvents(ctx context.Context, sessionID string, events []protocol.TranscriptEvent) error {
	if strings.TrimSpace(sessionID) == "" {
		return errors.New("session_id must not be empty")
	}

	tx, err := s.cacheDB.BeginTx(ctx, nil)
	if err != nil {
		return fmt.Errorf("begin replace session events: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	if _, err := tx.ExecContext(ctx, `DELETE FROM cached_events WHERE session_id = ?`, sessionID); err != nil {
		return fmt.Errorf("delete session cached events: %w", err)
	}
	if _, err := tx.ExecContext(ctx, `UPDATE cache_metadata SET cursor_generation = ? WHERE id = 1`, uuid.NewString()); err != nil {
		return fmt.Errorf("rotate cache generation after event replacement: %w", err)
	}

	if len(events) > 0 {
		stamped := make([]protocol.TranscriptEvent, len(events))
		copy(stamped, events)
		for i := range stamped {
			stamped[i].SessionID = sessionID
		}
		if err := insertCachedEventsTx(ctx, tx, stamped); err != nil {
			return err
		}
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit replace session events: %w", err)
	}
	s.invalidateCursorGenerations(false, true)
	return nil
}

func insertCachedEventsTx(ctx context.Context, tx *sql.Tx, events []protocol.TranscriptEvent) error {
	return insertCachedEventsOptionsTx(ctx, tx, events, "live", nil)
}

func insertCachedEventsOptionsTx(ctx context.Context, tx *sql.Tx, events []protocol.TranscriptEvent, captureClass string, ingestionKeys []string) error {
	stmt, err := tx.PrepareContext(ctx,
		`INSERT OR IGNORE INTO cached_events (
		     event_id, session_id, seq, kind, payload_json, text_preview, emitted_at, cached_at, capture_class, ingestion_key
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
	)
	if err != nil {
		return fmt.Errorf("prepare insert cached events: %w", err)
	}
	defer stmt.Close()

	cachedAt := time.Now().UTC().UnixMilli()
	for index, ev := range events {
		events[index].CaptureClass = captureClass
		redacted := protocol.RedactJSON(ev.Payload)
		payloadStr := string(redacted)
		if payloadStr == "" {
			payloadStr = "{}"
		}
		preview := extractTextPreviewPreRedacted(redacted)
		emitted := ev.EmittedAt
		if emitted.IsZero() {
			emitted = time.Now().UTC()
		}
		key := ""
		if len(ingestionKeys) > index {
			key = ingestionKeys[index]
		} else if ev.IngestionKey != "" {
			key = ev.IngestionKey
		}
		result, err := stmt.ExecContext(ctx,
			ev.EventID, ev.SessionID, ev.Seq, ev.Kind, payloadStr, preview, formatTime(emitted), cachedAt, captureClass, nullString(key),
		)
		if err != nil {
			return fmt.Errorf("insert cached event %s: %w", ev.EventID, err)
		}
		if key == "" {
			if cursor, err := result.LastInsertId(); err == nil {
				events[index].HubCursor = cursor
			}
		} else {
			if rowsAffected, raErr := result.RowsAffected(); raErr == nil && rowsAffected > 0 {
				if cursor, err := result.LastInsertId(); err == nil {
					events[index].HubCursor = cursor
				}
			} else {
				var existingCursor int64
				if qerr := tx.QueryRowContext(ctx, `SELECT hub_cursor FROM cached_events WHERE session_id = ? AND ingestion_key = ?`, ev.SessionID, key).Scan(&existingCursor); qerr == nil {
					events[index].HubCursor = existingCursor
				}
			}
		}
	}
	return nil
}

func (s *Store) cacheReaderDB() *sql.DB {
	if s.cacheReader != nil {
		return s.cacheReader
	}
	return s.cacheDB
}

func (s *Store) GetCachedEventByHubCursor(ctx context.Context, sessionID string, cursor int64) (protocol.TranscriptEvent, error) {
	var ev protocol.TranscriptEvent
	var payload, emitted string
	err := s.cacheReaderDB().QueryRowContext(ctx, `SELECT hub_cursor,event_id,session_id,seq,kind,payload_json,emitted_at,capture_class FROM cached_events WHERE session_id=? AND hub_cursor=?`, sessionID, cursor).
		Scan(&ev.HubCursor, &ev.EventID, &ev.SessionID, &ev.Seq, &ev.Kind, &payload, &emitted, &ev.CaptureClass)
	if errors.Is(err, sql.ErrNoRows) {
		return protocol.TranscriptEvent{}, ErrNotFound
	}
	if err != nil {
		return protocol.TranscriptEvent{}, err
	}
	ev.Payload = json.RawMessage(payload)
	ev.EmittedAt, err = parseTime(emitted)
	return ev, err
}

func (s *Store) ListCachedEventTail(ctx context.Context, sessionID string, limit int) (CachedEventPage, error) {
	limit = boundedEventLimit(limit)
	tx, err := s.cacheReaderDB().BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return CachedEventPage{}, err
	}
	defer func() { _ = tx.Rollback() }()
	page, err := listCachedCursorPageTx(ctx, tx, sessionID, 0, limit, "live", "tail_seed")
	if err != nil {
		return CachedEventPage{}, err
	}
	if err := readCacheCursorState(ctx, tx, &page); err != nil {
		return CachedEventPage{}, err
	}
	if err := tx.QueryRowContext(ctx, `SELECT COALESCE(MAX(hub_cursor),0), COALESCE(MIN(hub_cursor),0) FROM cached_events WHERE session_id=? AND capture_class='live'`, sessionID).Scan(&page.LiveCursor, &page.EarliestLiveCursor); err != nil {
		return CachedEventPage{}, err
	}
	if err := tx.Commit(); err != nil {
		return CachedEventPage{}, err
	}
	return page, nil
}

func (s *Store) ListCachedEventsBeforeCursor(ctx context.Context, sessionID string, before int64, limit int) (CachedEventPage, error) {
	if before <= 0 {
		return CachedEventPage{}, errors.New("before cursor must be positive")
	}
	return s.listCachedCursorPage(ctx, sessionID, before, limit, "live", "tail_seed")
}

func (s *Store) ListCachedEventsAfterCursor(ctx context.Context, sessionID string, after int64, limit int) (CachedEventPage, error) {
	if after < 0 {
		return CachedEventPage{}, errors.New("after cursor must not be negative")
	}
	return s.listCachedEventsAfter(ctx, sessionID, after, limit, "live")
}

func boundedEventLimit(limit int) int {
	if limit < 1 {
		return 100
	}
	if limit > 200 {
		return 200
	}
	return limit
}

func (s *Store) listCachedCursorPage(ctx context.Context, sessionID string, position int64, limit int, classes ...string) (CachedEventPage, error) {
	limit = boundedEventLimit(limit)
	tx, err := s.cacheReaderDB().BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return CachedEventPage{}, err
	}
	defer func() { _ = tx.Rollback() }()
	page, err := listCachedCursorPageTx(ctx, tx, sessionID, position, limit, classes...)
	if err != nil {
		return CachedEventPage{}, err
	}
	if err := readCacheCursorState(ctx, tx, &page); err != nil {
		return CachedEventPage{}, err
	}
	if err := tx.Commit(); err != nil {
		return CachedEventPage{}, err
	}
	return page, nil
}

func listCachedCursorPageTx(ctx context.Context, tx *sql.Tx, sessionID string, position int64, limit int, classes ...string) (CachedEventPage, error) {
	limit = boundedEventLimit(limit)
	if len(classes) == 0 {
		return CachedEventPage{}, errors.New("capture classes required")
	}
	clause := make([]string, 0, len(classes))
	args := []any{sessionID}
	for _, class := range classes {
		clause = append(clause, "?")
		args = append(args, class)
	}
	query := `SELECT hub_cursor,event_id,session_id,seq,kind,payload_json,emitted_at,capture_class FROM cached_events WHERE session_id=? AND capture_class IN (` + strings.Join(clause, ",") + `)`
	if position > 0 {
		query += ` AND hub_cursor < ?`
		args = append(args, position)
	}
	query += ` ORDER BY hub_cursor DESC LIMIT ?`
	args = append(args, limit+1)
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return CachedEventPage{}, err
	}
	defer rows.Close()
	page := CachedEventPage{}
	for rows.Next() {
		var ev protocol.TranscriptEvent
		var payload, emitted string
		if err := rows.Scan(&ev.HubCursor, &ev.EventID, &ev.SessionID, &ev.Seq, &ev.Kind, &payload, &emitted, &ev.CaptureClass); err != nil {
			return CachedEventPage{}, err
		}
		ev.Payload = json.RawMessage(payload)
		ev.EmittedAt, err = parseTime(emitted)
		if err != nil {
			return CachedEventPage{}, err
		}
		page.Events = append(page.Events, ev)
	}
	if err := rows.Err(); err != nil {
		return CachedEventPage{}, err
	}
	if len(page.Events) > limit {
		page.HasMore = true
		page.Events = page.Events[:limit]
	}
	for i, j := 0, len(page.Events)-1; i < j; i, j = i+1, j-1 {
		page.Events[i], page.Events[j] = page.Events[j], page.Events[i]
	}
	return page, nil
}

func (s *Store) ListCachedLiveEventsAfterCursor(ctx context.Context, sessionID string, after int64, limit int) (CachedEventPage, error) {
	tx, err := s.cacheReaderDB().BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return CachedEventPage{}, err
	}
	defer func() { _ = tx.Rollback() }()
	page, err := listCachedEventsAfterTx(ctx, tx, sessionID, after, limit, "live")
	if err != nil {
		return page, err
	}
	if err := readCacheCursorState(ctx, tx, &page); err != nil {
		return page, err
	}
	if err := tx.QueryRowContext(ctx, `SELECT COALESCE(MIN(hub_cursor),0),COALESCE(MAX(hub_cursor),0) FROM cached_events WHERE session_id=? AND capture_class='live'`, sessionID).Scan(&page.EarliestLiveCursor, &page.LiveCursor); err != nil {
		return CachedEventPage{}, err
	}
	if err := tx.Commit(); err != nil {
		return CachedEventPage{}, err
	}
	return page, nil
}

func readCacheCursorState(ctx context.Context, tx *sql.Tx, page *CachedEventPage) error {
	if err := tx.QueryRowContext(ctx, `SELECT cursor_generation FROM cache_metadata WHERE id=1`).Scan(&page.Generation); err != nil {
		return err
	}
	return tx.QueryRowContext(ctx, `SELECT COALESCE((SELECT seq FROM sqlite_sequence WHERE name='cached_events'),0)`).Scan(&page.GlobalHighWater)
}

func (s *Store) listCachedEventsAfter(ctx context.Context, sessionID string, after int64, limit int, classes ...string) (CachedEventPage, error) {
	tx, err := s.cacheReaderDB().BeginTx(ctx, &sql.TxOptions{ReadOnly: true})
	if err != nil {
		return CachedEventPage{}, err
	}
	defer func() { _ = tx.Rollback() }()
	page, err := listCachedEventsAfterTx(ctx, tx, sessionID, after, limit, classes...)
	if err != nil {
		return page, err
	}
	if err := tx.Commit(); err != nil {
		return page, err
	}
	return page, nil
}

func listCachedEventsAfterTx(ctx context.Context, tx *sql.Tx, sessionID string, after int64, limit int, classes ...string) (CachedEventPage, error) {
	limit = boundedEventLimit(limit)
	if len(classes) == 0 {
		return CachedEventPage{}, errors.New("capture classes required")
	}
	placeholders := make([]string, 0, len(classes))
	args := []any{sessionID}
	for _, class := range classes {
		placeholders = append(placeholders, "?")
		args = append(args, class)
	}
	query := `SELECT hub_cursor,event_id,session_id,seq,kind,payload_json,emitted_at,capture_class FROM cached_events WHERE session_id=? AND capture_class IN (` + strings.Join(placeholders, ",") + `) AND hub_cursor>? ORDER BY hub_cursor ASC LIMIT ?`
	args = append(args, after, limit+1)
	rows, err := tx.QueryContext(ctx, query, args...)
	if err != nil {
		return CachedEventPage{}, err
	}
	defer rows.Close()
	page := CachedEventPage{}
	for rows.Next() {
		var ev protocol.TranscriptEvent
		var payload, emitted string
		if err := rows.Scan(&ev.HubCursor, &ev.EventID, &ev.SessionID, &ev.Seq, &ev.Kind, &payload, &emitted, &ev.CaptureClass); err != nil {
			return page, err
		}
		ev.Payload = json.RawMessage(payload)
		ev.EmittedAt, err = parseTime(emitted)
		if err != nil {
			return page, err
		}
		page.Events = append(page.Events, ev)
	}
	if err := rows.Err(); err != nil {
		return page, err
	}
	if len(page.Events) > limit {
		page.HasMore = true
		page.Events = page.Events[:limit]
	}
	return page, nil
}

func (s *Store) ListCachedEvents(ctx context.Context, sessionID string, beforeSeq, afterSeq int64, limit int) ([]protocol.TranscriptEvent, bool, error) {
	if limit <= 0 {
		limit = 100
	}
	if limit > 1000 {
		limit = 1000
	}
	fetchLimit := limit + 1

	var (
		query   string
		args    []any
		reverse bool
	)
	if afterSeq > 0 {
		query = `SELECT event_id, session_id, seq, kind, payload_json, emitted_at
		         FROM cached_events
		         WHERE session_id = ? AND seq > ?
		         ORDER BY seq ASC
		         LIMIT ?`
		args = []any{sessionID, afterSeq, fetchLimit}
	} else if beforeSeq > 0 {
		query = `SELECT event_id, session_id, seq, kind, payload_json, emitted_at
		         FROM cached_events
		         WHERE session_id = ? AND seq < ?
		         ORDER BY seq DESC
		         LIMIT ?`
		args = []any{sessionID, beforeSeq, fetchLimit}
		reverse = true
	} else {
		query = `SELECT event_id, session_id, seq, kind, payload_json, emitted_at
		         FROM cached_events
		         WHERE session_id = ?
		         ORDER BY seq DESC
		         LIMIT ?`
		args = []any{sessionID, fetchLimit}
		reverse = true
	}

	rows, err := s.cacheReaderDB().QueryContext(ctx, query, args...)
	if err != nil {
		return nil, false, fmt.Errorf("list cached events: %w", err)
	}
	defer rows.Close()

	var events []protocol.TranscriptEvent
	for rows.Next() {
		var (
			ev          protocol.TranscriptEvent
			payloadJSON string
			emittedAt   string
		)
		if err := rows.Scan(&ev.EventID, &ev.SessionID, &ev.Seq, &ev.Kind, &payloadJSON, &emittedAt); err != nil {
			return nil, false, fmt.Errorf("scan cached event: %w", err)
		}
		ev.Payload = json.RawMessage(payloadJSON)
		if ev.EmittedAt, err = parseTime(emittedAt); err != nil {
			return nil, false, err
		}
		events = append(events, ev)
	}
	if err := rows.Err(); err != nil {
		return nil, false, fmt.Errorf("iterate cached events: %w", err)
	}

	hasMore := false
	if len(events) > limit {
		hasMore = true
		events = events[:limit]
	}
	if reverse && len(events) > 1 {
		for i, j := 0, len(events)-1; i < j; i, j = i+1, j-1 {
			events[i], events[j] = events[j], events[i]
		}
	}
	return events, hasMore, nil
}

func (s *Store) SearchCachedEvents(ctx context.Context, query string, limit int) ([]protocol.TranscriptEvent, error) {
	ftsQuery := sanitizeFTSQuery(query)
	if ftsQuery == "" {
		return nil, nil
	}
	if limit <= 0 {
		limit = 50
	}
	if limit > 500 {
		limit = 500
	}

	rows, err := s.cacheReaderDB().QueryContext(ctx,
		`SELECT e.event_id, e.session_id, e.seq, e.kind, e.payload_json, e.emitted_at
		 FROM cached_events_fts f
		 JOIN cached_events e ON e.rowid = f.rowid
		 WHERE cached_events_fts MATCH ?
		 ORDER BY bm25(cached_events_fts), e.seq DESC
		 LIMIT ?`,
		ftsQuery, limit,
	)
	if err != nil {
		return nil, fmt.Errorf("search cached events: %w", err)
	}
	defer rows.Close()

	var out []protocol.TranscriptEvent
	for rows.Next() {
		var (
			ev          protocol.TranscriptEvent
			payloadJSON string
			emittedAt   string
		)
		if err := rows.Scan(&ev.EventID, &ev.SessionID, &ev.Seq, &ev.Kind, &payloadJSON, &emittedAt); err != nil {
			return nil, fmt.Errorf("scan search cached event: %w", err)
		}
		ev.Payload = json.RawMessage(payloadJSON)
		if ev.EmittedAt, err = parseTime(emittedAt); err != nil {
			return nil, err
		}
		out = append(out, ev)
	}
	if err := rows.Err(); err != nil {
		return nil, fmt.Errorf("iterate search cached events: %w", err)
	}
	return out, nil
}

func (s *Store) CacheStats(ctx context.Context) (CacheStats, error) {
	var stats CacheStats
	if err := s.cacheReaderDB().QueryRowContext(ctx,
		`SELECT COUNT(*), COUNT(DISTINCT session_id) FROM cached_events`,
	).Scan(&stats.EventCount, &stats.SessionCount); err != nil {
		return CacheStats{}, fmt.Errorf("query cache stats: %w", err)
	}
	dbBytes, err := s.cacheDBBytes(ctx)
	if err != nil {
		return CacheStats{}, err
	}
	stats.DBBytes = dbBytes
	return stats, nil
}

func (s *Store) cacheDBBytes(ctx context.Context) (int64, error) {
	var pageCount, pageSize int64
	if err := s.cacheReaderDB().QueryRowContext(ctx, "PRAGMA page_count").Scan(&pageCount); err != nil {
		return 0, fmt.Errorf("query cache page_count: %w", err)
	}
	if err := s.cacheReaderDB().QueryRowContext(ctx, "PRAGMA page_size").Scan(&pageSize); err != nil {
		return 0, fmt.Errorf("query cache page_size: %w", err)
	}
	return pageCount * pageSize, nil
}

func (s *Store) EvictCache(ctx context.Context, maxAge time.Duration, maxPerSession int, maxTotalBytes int64) (int64, error) {
	if maxAge <= 0 {
		maxAge = defaultCacheMaxAge
	}
	if maxPerSession <= 0 {
		maxPerSession = defaultCacheMaxPerSession
	}
	if maxTotalBytes <= 0 {
		maxTotalBytes = defaultCacheMaxTotalBytes
	}

	var totalDeleted int64

	// 1. Evict entries older than maxAge.
	cutoff := time.Now().UTC().Add(-maxAge).UnixMilli()
	res, err := s.cacheDB.ExecContext(ctx, `DELETE FROM cached_events WHERE cached_at < ?`, cutoff)
	if err != nil {
		return totalDeleted, fmt.Errorf("evict cache by age: %w", err)
	}
	if n, err := res.RowsAffected(); err == nil {
		totalDeleted += n
	}

	// 2. Enforce per-session row cap without a full-table window sort: only trim offending buckets.
	overRows, err := s.cacheDB.QueryContext(ctx,
		`SELECT session_id, CASE WHEN capture_class='history' THEN 'history' ELSE 'recent' END AS bucket
		 FROM cached_events
		 GROUP BY session_id, bucket
		 HAVING COUNT(*) > ?`,
		maxPerSession,
	)
	if err != nil {
		return totalDeleted, fmt.Errorf("find overflowing cache sessions: %w", err)
	}
	type cacheBucketKey struct {
		sessionID string
		bucket    string
	}
	var offending []cacheBucketKey
	for overRows.Next() {
		var k cacheBucketKey
		if scanErr := overRows.Scan(&k.sessionID, &k.bucket); scanErr != nil {
			_ = overRows.Close()
			return totalDeleted, fmt.Errorf("scan overflowing cache session: %w", scanErr)
		}
		offending = append(offending, k)
	}
	if rowsErr := overRows.Err(); rowsErr != nil {
		_ = overRows.Close()
		return totalDeleted, fmt.Errorf("iterate overflowing cache sessions: %w", rowsErr)
	}
	_ = overRows.Close()

	for _, k := range offending {
		var delQuery string
		if k.bucket == "history" {
			delQuery = `DELETE FROM cached_events
				WHERE session_id = ? AND capture_class = 'history'
				  AND rowid NOT IN (
				      SELECT rowid FROM cached_events
				      WHERE session_id = ? AND capture_class = 'history'
				      ORDER BY hub_cursor DESC LIMIT ?
				  )`
		} else {
			delQuery = `DELETE FROM cached_events
				WHERE session_id = ? AND capture_class != 'history'
				  AND rowid NOT IN (
				      SELECT rowid FROM cached_events
				      WHERE session_id = ? AND capture_class != 'history'
				      ORDER BY hub_cursor DESC LIMIT ?
				  )`
		}
		delRes, delErr := s.cacheDB.ExecContext(ctx, delQuery, k.sessionID, k.sessionID, maxPerSession)
		if delErr != nil {
			return totalDeleted, fmt.Errorf("evict cache per session: %w", delErr)
		}
		if n, raErr := delRes.RowsAffected(); raErr == nil {
			totalDeleted += n
		}
	}

	if totalDeleted > 0 {
		if _, err := s.cacheDB.ExecContext(ctx, "PRAGMA incremental_vacuum(200)"); err != nil {
			return totalDeleted, fmt.Errorf("incremental vacuum cache: %w", err)
		}
	}

	// 3. Enforce total DB byte cap by deleting oldest batches until within limit or empty.
	for {
		dbBytes, err := s.cacheDBBytes(ctx)
		if err != nil {
			return totalDeleted, err
		}
		if dbBytes <= maxTotalBytes {
			break
		}
		res, err := s.cacheDB.ExecContext(ctx,
			`DELETE FROM cached_events
			 WHERE rowid IN (
			     SELECT rowid FROM cached_events
			     ORDER BY cached_at ASC, hub_cursor ASC
			     LIMIT 200
			 )`,
		)
		if err != nil {
			return totalDeleted, fmt.Errorf("evict cache by size: %w", err)
		}
		n, err := res.RowsAffected()
		if err != nil {
			return totalDeleted, fmt.Errorf("evict cache by size rows: %w", err)
		}
		if n == 0 {
			break
		}
		totalDeleted += n
		if _, err := s.cacheDB.ExecContext(ctx, "PRAGMA incremental_vacuum(200)"); err != nil {
			return totalDeleted, fmt.Errorf("incremental vacuum cache after size eviction: %w", err)
		}
	}

	var busy, logPages, checkpointed int
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA wal_checkpoint(TRUNCATE)").Scan(&busy, &logPages, &checkpointed); err != nil {
		return totalDeleted, fmt.Errorf("wal checkpoint cache: %w", err)
	}

	return totalDeleted, nil
}

func sanitizeFTSQuery(raw string) string {
	fields := strings.Fields(raw)
	if len(fields) == 0 {
		return ""
	}
	quoted := make([]string, 0, len(fields))
	for _, f := range fields {
		escaped := strings.ReplaceAll(f, `"`, `""`)
		quoted = append(quoted, `"`+escaped+`"`)
	}
	return strings.Join(quoted, " ")
}

var previewPriorityKeys = [...]string{"text", "content", "message", "delta", "thinking", "output", "error", "title", "command"}

func isPreviewPriorityKey(k string) bool {
	for _, pk := range previewPriorityKeys {
		if k == pk {
			return true
		}
	}
	return false
}

func extractTextPreview(raw json.RawMessage) string {
	return extractTextPreviewInner(raw, false)
}

func extractTextPreviewPreRedacted(raw json.RawMessage) string {
	return extractTextPreviewInner(raw, true)
}

func extractTextPreviewInner(raw json.RawMessage, alreadyRedacted bool) string {
	if len(raw) == 0 {
		return ""
	}
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		s := string(raw)
		if !alreadyRedacted {
			s = protocol.RedactText(s)
		}
		return truncateRunes(s, maxTextPreviewRunes)
	}
	var b strings.Builder
	remaining := maxTextPreviewRunes
	collectPreviewStrings(v, &b, &remaining, 0)
	if b.Len() == 0 {
		return ""
	}
	out := b.String()
	if !alreadyRedacted {
		out = protocol.RedactText(out)
	}
	return truncateRunes(out, maxTextPreviewRunes)
}

func collectPreviewStrings(v any, b *strings.Builder, remaining *int, depth int) {
	if depth > 6 || *remaining <= 0 {
		return
	}
	switch x := v.(type) {
	case string:
		trimmed := strings.TrimSpace(x)
		if trimmed == "" {
			return
		}
		if b.Len() > 0 {
			b.WriteByte(' ')
			*remaining--
			if *remaining <= 0 {
				return
			}
		}
		for _, r := range trimmed {
			if *remaining <= 0 {
				return
			}
			b.WriteRune(r)
			*remaining--
		}
	case []any:
		for _, item := range x {
			if *remaining <= 0 {
				return
			}
			collectPreviewStrings(item, b, remaining, depth+1)
		}
	case map[string]any:
		for _, k := range previewPriorityKeys {
			if *remaining <= 0 {
				return
			}
			if val, ok := x[k]; ok {
				collectPreviewStrings(val, b, remaining, depth+1)
			}
		}
		for k, val := range x {
			if *remaining <= 0 {
				return
			}
			if isPreviewPriorityKey(k) {
				continue
			}
			collectPreviewStrings(val, b, remaining, depth+1)
		}
	}
}

func truncateRunes(s string, max int) string {
	if max <= 0 {
		return ""
	}
	runes := []rune(s)
	if len(runes) <= max {
		return s
	}
	return string(runes[:max])
}
