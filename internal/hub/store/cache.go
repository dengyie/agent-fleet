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

	if err := insertCachedEventsTx(ctx, tx, events); err != nil {
		return err
	}

	if err := tx.Commit(); err != nil {
		return fmt.Errorf("commit append cached events: %w", err)
	}
	return nil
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
	return nil
}

func insertCachedEventsTx(ctx context.Context, tx *sql.Tx, events []protocol.TranscriptEvent) error {
	stmt, err := tx.PrepareContext(ctx,
		`INSERT OR IGNORE INTO cached_events (
		     event_id, session_id, seq, kind, payload_json, text_preview, emitted_at, cached_at
		 ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
	)
	if err != nil {
		return fmt.Errorf("prepare insert cached events: %w", err)
	}
	defer stmt.Close()

	cachedAt := time.Now().UTC().UnixMilli()
	for _, ev := range events {
		redacted := protocol.RedactJSON(ev.Payload)
		payloadStr := string(redacted)
		if payloadStr == "" {
			payloadStr = "{}"
		}
		preview := extractTextPreview(redacted)
		emitted := ev.EmittedAt
		if emitted.IsZero() {
			emitted = time.Now().UTC()
		}
		if _, err := stmt.ExecContext(ctx,
			ev.EventID, ev.SessionID, ev.Seq, ev.Kind, payloadStr, preview, formatTime(emitted), cachedAt,
		); err != nil {
			return fmt.Errorf("insert cached event %s: %w", ev.EventID, err)
		}
	}
	return nil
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

	rows, err := s.cacheDB.QueryContext(ctx, query, args...)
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

	rows, err := s.cacheDB.QueryContext(ctx,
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
	if err := s.cacheDB.QueryRowContext(ctx,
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
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA page_count").Scan(&pageCount); err != nil {
		return 0, fmt.Errorf("query cache page_count: %w", err)
	}
	if err := s.cacheDB.QueryRowContext(ctx, "PRAGMA page_size").Scan(&pageSize); err != nil {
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

	// 2. Enforce per-session row cap, keeping the highest seq events per session.
	res, err = s.cacheDB.ExecContext(ctx,
		`DELETE FROM cached_events
		 WHERE rowid IN (
		     SELECT rowid FROM (
		         SELECT rowid, ROW_NUMBER() OVER (PARTITION BY session_id ORDER BY seq DESC) AS rn
		         FROM cached_events
		     )
		     WHERE rn > ?
		 )`,
		maxPerSession,
	)
	if err != nil {
		return totalDeleted, fmt.Errorf("evict cache per session: %w", err)
	}
	if n, err := res.RowsAffected(); err == nil {
		totalDeleted += n
	}

	if totalDeleted > 0 {
		if _, err := s.cacheDB.ExecContext(ctx, "PRAGMA incremental_vacuum"); err != nil {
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
			     ORDER BY cached_at ASC, seq ASC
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
		if _, err := s.cacheDB.ExecContext(ctx, "PRAGMA incremental_vacuum"); err != nil {
			return totalDeleted, fmt.Errorf("incremental vacuum cache after size eviction: %w", err)
		}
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

func extractTextPreview(raw json.RawMessage) string {
	if len(raw) == 0 {
		return ""
	}
	var v any
	if err := json.Unmarshal(raw, &v); err != nil {
		return truncateRunes(protocol.RedactText(string(raw)), maxTextPreviewRunes)
	}
	var parts []string
	collectPreviewStrings(v, &parts, 0)
	if len(parts) == 0 {
		return ""
	}
	joined := strings.Join(parts, " ")
	return truncateRunes(protocol.RedactText(joined), maxTextPreviewRunes)
}

func collectPreviewStrings(v any, parts *[]string, depth int) {
	if depth > 6 {
		return
	}
	switch x := v.(type) {
	case string:
		trimmed := strings.TrimSpace(x)
		if trimmed != "" {
			*parts = append(*parts, trimmed)
		}
	case []any:
		for _, item := range x {
			collectPreviewStrings(item, parts, depth+1)
		}
	case map[string]any:
		// Prioritize common human-readable text keys first.
		priorityKeys := []string{"text", "content", "message", "delta", "thinking", "output", "error", "title", "command"}
		seen := make(map[string]bool, len(priorityKeys))
		for _, k := range priorityKeys {
			if val, ok := x[k]; ok {
				seen[k] = true
				collectPreviewStrings(val, parts, depth+1)
			}
		}
		for k, val := range x {
			if seen[k] {
				continue
			}
			collectPreviewStrings(val, parts, depth+1)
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
