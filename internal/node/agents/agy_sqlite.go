package agents

import (
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/config"
	"github.com/dengyie/agent-fleet/internal/protocol"
	_ "modernc.org/sqlite"
)

func sqliteReadOnlyURI(path string) string {
	abs, err := filepath.Abs(filepath.Clean(path))
	if err != nil {
		abs = path
	}
	slashed := filepath.ToSlash(abs)
	if !strings.HasPrefix(slashed, "/") {
		slashed = "/" + slashed
	}
	u := url.URL{
		Scheme:   "file",
		Path:     slashed,
		RawQuery: "mode=ro",
	}
	return u.String()
}

func agyStatusFromTurnFlags(hasActive, hasWaiting bool) protocol.SessionStatus {
	if hasActive {
		return protocol.StatusRunning
	}
	if hasWaiting {
		return protocol.StatusWaitingInput
	}
	return protocol.StatusIdle
}

func effectiveSQLiteModTime(dbPath string) (time.Time, bool) {
	var mod time.Time
	var ok bool
	if info, err := os.Stat(dbPath); err == nil {
		mod = info.ModTime()
		ok = true
	}
	if walInfo, err := os.Stat(dbPath + "-wal"); err == nil {
		if !ok || walInfo.ModTime().After(mod) {
			mod = walInfo.ModTime()
			ok = true
		}
	}
	return mod, ok
}

func agyGeminiHomeFromDBPath(dbPath string) string {
	convDir := filepath.Dir(dbPath)
	if filepath.Base(convDir) != "conversations" {
		return ""
	}
	appDir := filepath.Dir(convDir)
	switch filepath.Base(appDir) {
	case AntigravityAppDataDirName, "antigravity-cli", "antigravity":
		return filepath.Dir(appDir)
	default:
		return appDir
	}
}

func projectAGYSQLiteSummary(path string, slot int, projects []config.ProjectConfig) (protocol.SessionSyncEntry, bool) {
	stem := strings.TrimSuffix(filepath.Base(path), ".db")
	// Snapshot DB + WAL mtimes before opening SQLite so read-only WAL recovery does not skew staleness.
	effectiveModTime, hasModTime := effectiveSQLiteModTime(path)
	title, workDir, status, events, err := readAGYSQLiteSummary(path, stem, projects)
	if err != nil {
		return protocol.SessionSyncEntry{}, false
	}
	if title == "" {
		for _, ev := range events {
			if ev.Kind == "user_message" {
				var m map[string]any
				if json.Unmarshal(ev.Payload, &m) == nil {
					if txt := extractString(m, "text"); txt != "" {
						title = txt
						break
					}
				}
			}
		}
	}
	if title == "" {
		title = "AGY session " + stem
	}

	var updatedAt time.Time
	if len(events) > 0 {
		updatedAt = events[len(events)-1].EmittedAt
	}
	if updatedAt.IsZero() && hasModTime {
		updatedAt = effectiveModTime.UTC()
	}
	if status == protocol.StatusRunning || status == protocol.StatusWaitingInput {
		staleMod := hasModTime && time.Since(effectiveModTime) > agyStaleActiveCutoff
		staleEvent := !updatedAt.IsZero() && time.Since(updatedAt) > agyStaleActiveCutoff
		if staleMod || staleEvent {
			status = protocol.StatusIdle
		}
	}
	if status == protocol.StatusIdle && hasModTime && time.Since(effectiveModTime) <= agyChildWorkCutoff {
		if geminiHome := agyGeminiHomeFromDBPath(path); geminiHome != "" {
			if hasAntigravityChildrenAtWork(geminiHome, stem) || readAntigravityPendingReply(geminiHome, stem) {
				status = protocol.StatusRunning
			}
		}
	}

	proj := matchProjectForWorkDir(workDir, projects)
	if proj == "" {
		proj = "agy-native"
	}

	var model string
	for i := len(events) - 1; i >= 0; i-- {
		if events[i].Kind == "status" {
			var m map[string]any
			if json.Unmarshal(events[i].Payload, &m) == nil {
				if mv := extractString(m, "model"); mv != "" {
					model = mv
					break
				}
			}
		}
	}

	return protocol.SessionSyncEntry{
		NativeID:       stem,
		Engine:         protocol.EngineAGY,
		Project:        proj,
		Title:          truncateTitle(protocol.RedactText(title), 120),
		Status:         status,
		AccountSlot:    slot,
		Model:          model,
		CaptureQuality: "bounded_recent",
		Evidence:       protocol.SessionMetadataEvidence{Title: "native_metadata", Model: observedModelEvidence(model), AccountSlot: "hub_observed", UpdatedAt: "hub_observed"},
		WorkDir:        workDir,
		Capabilities: protocol.SessionCapabilities{
			Send:       true,
			Stop:       true,
			DiffReview: true,
		},
		UpdatedAt:    updatedAt,
		RecentEvents: tailEvents(events, 10),
	}, true
}

func openValidatedAGYSQLite(path string) (*sql.DB, string, error) {
	stem := strings.TrimSuffix(filepath.Base(path), ".db")
	if !agyUUIDPattern.MatchString(stem) {
		return nil, "", errors.New("agy_identity_invalid")
	}

	db, err := sql.Open("sqlite", sqliteReadOnlyURI(path))
	if err != nil {
		return nil, "", err
	}
	_, _ = db.Exec("PRAGMA query_only = ON")

	metaRows, err := db.Query("SELECT cascade_id FROM trajectory_meta LIMIT 2")
	if err != nil {
		db.Close()
		return nil, "", fmt.Errorf("agy_schema_unsupported: %w", err)
	}
	var ids []string
	for metaRows.Next() {
		var cid string
		if scanErr := metaRows.Scan(&cid); scanErr != nil {
			metaRows.Close()
			db.Close()
			return nil, "", scanErr
		}
		ids = append(ids, cid)
	}
	if err := metaRows.Err(); err != nil {
		metaRows.Close()
		db.Close()
		return nil, "", err
	}
	metaRows.Close()
	if len(ids) != 1 || ids[0] != stem {
		db.Close()
		return nil, "", errors.New("agy_identity_invalid")
	}

	schemaRows, err := db.Query("PRAGMA table_info(steps)")
	if err != nil {
		db.Close()
		return nil, "", fmt.Errorf("agy_schema_unsupported: %w", err)
	}
	hasIdxPK := false
	colCount := 0
	for schemaRows.Next() {
		colCount++
		var cid int
		var name, colType string
		var notNull int
		var dflt sql.NullString
		var pk int
		if scanErr := schemaRows.Scan(&cid, &name, &colType, &notNull, &dflt, &pk); scanErr == nil {
			if name == "idx" && strings.EqualFold(colType, "INTEGER") && pk == 1 {
				hasIdxPK = true
			}
		}
	}
	if err := schemaRows.Err(); err != nil {
		schemaRows.Close()
		db.Close()
		return nil, "", err
	}
	schemaRows.Close()
	if colCount > 128 || !hasIdxPK {
		db.Close()
		return nil, "", errors.New("agy_schema_unsupported")
	}

	return db, stem, nil
}

type agySQLiteStepRow struct {
	idx      int64
	stepType uint64
	status   uint64
	payload  []byte
	metadata []byte
}

func readAGYSQLiteSummary(path, sessionID string, projects []config.ProjectConfig) (string, string, protocol.SessionStatus, []protocol.TranscriptEvent, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	defer db.Close()

	var hasActive, hasWaiting int
	if err := db.QueryRow(`
		SELECT
			COALESCE(MAX(CASE WHEN status IN (1, 2, 8, 11) THEN 1 ELSE 0 END), 0),
			COALESCE(MAX(CASE WHEN status = 9 THEN 1 ELSE 0 END), 0)
		FROM steps
		WHERE idx > COALESCE(
			(SELECT MAX(idx) FROM steps WHERE step_type = 15 AND status IN (3, 4, 5, 6, 7, 12)),
			-1
		)
	`).Scan(&hasActive, &hasWaiting); err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	sessionStatus := agyStatusFromTurnFlags(hasActive != 0, hasWaiting != 0)

	rows, err := db.Query(
		"SELECT idx, step_type, status, CASE WHEN length(step_payload) <= ? THEN step_payload ELSE NULL END, CASE WHEN length(metadata) <= ? THEN metadata ELSE NULL END, step_format FROM steps ORDER BY idx DESC LIMIT ?",
		agyMaxSummaryPayloadBytes, agyMaxSummaryMetadataBytes, agyMaxSummarySteps,
	)
	if err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}
	defer rows.Close()

	tail := make([]agySQLiteStepRow, 0, agyMaxSummarySteps)
	for rows.Next() {
		var row agySQLiteStepRow
		var stepFormat int64
		if scanErr := rows.Scan(&row.idx, &row.stepType, &row.status, &row.payload, &row.metadata, &stepFormat); scanErr != nil {
			return "", "", protocol.StatusIdle, nil, scanErr
		}
		if row.idx < 0 || stepFormat != 0 {
			return "", "", protocol.StatusIdle, nil, errors.New("agy_step_invalid")
		}
		tail = append(tail, row)
	}
	if err := rows.Err(); err != nil {
		return "", "", protocol.StatusIdle, nil, err
	}

	for l, r := 0, len(tail)-1; l < r; l, r = l+1, r-1 {
		tail[l], tail[r] = tail[r], tail[l]
	}

	var events []protocol.TranscriptEvent
	for _, row := range tail {
		if row.payload == nil {
			continue
		}
		projected, projErr := projectAGYStep(sessionID, stem, row.idx, row.stepType, row.status, row.payload, row.metadata)
		if projErr != nil {
			return "", "", protocol.StatusIdle, nil, projErr
		}
		for offset, ev := range projected {
			ev.Seq = row.idx*1000 + int64(offset) + 1
			events = append(events, ev)
		}
	}

	workDir := extractAGYWorkDirFromRows(tail, projects)
	if workDir == "" {
		headRows, herr := db.Query(
			"SELECT idx, step_type, status, CASE WHEN length(step_payload) <= ? THEN step_payload ELSE NULL END, CASE WHEN length(metadata) <= ? THEN metadata ELSE NULL END FROM steps ORDER BY idx ASC LIMIT 5",
			agyMaxSummaryPayloadBytes, agyMaxSummaryMetadataBytes,
		)
		if herr == nil {
			var head []agySQLiteStepRow
			for headRows.Next() {
				var row agySQLiteStepRow
				if headRows.Scan(&row.idx, &row.stepType, &row.status, &row.payload, &row.metadata) == nil {
					head = append(head, row)
				}
			}
			headRows.Close()
			workDir = extractAGYWorkDirFromRows(head, projects)
		}
	}

	title := readAGYSummaryTitle(path, stem)
	return title, workDir, sessionStatus, events, nil
}

func readAGYSQLiteEvents(path, sessionID string) (string, protocol.SessionStatus, []protocol.TranscriptEvent, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return "", protocol.StatusIdle, nil, err
	}
	defer db.Close()

	rows, err := db.Query(
		"SELECT idx, step_type, status, substr(step_payload, 1, ?), substr(metadata, 1, ?), step_format FROM steps ORDER BY idx",
		agyMaxBlobBytes+1, agyMaxBlobBytes+1,
	)
	if err != nil {
		return "", protocol.StatusIdle, nil, err
	}
	defer rows.Close()

	var events []protocol.TranscriptEvent
	var hasActiveAfterPlanner, hasWaitingAfterPlanner bool

	for rows.Next() {
		var idx int64
		var stepType, status uint64
		var stepFormat int64
		var payload, metadata []byte
		if scanErr := rows.Scan(&idx, &stepType, &status, &payload, &metadata, &stepFormat); scanErr != nil {
			return "", protocol.StatusIdle, nil, scanErr
		}
		if idx < 0 || stepFormat != 0 {
			return "", protocol.StatusIdle, nil, errors.New("agy_step_invalid")
		}
		if stepType == agyStepTypePlannerResponse && agyTerminalStatuses[status] {
			hasActiveAfterPlanner = false
			hasWaitingAfterPlanner = false
		} else if agyActiveStatuses[status] {
			hasActiveAfterPlanner = true
		} else if status == agyStepStatusWaiting {
			hasWaitingAfterPlanner = true
		}
		projected, projErr := projectAGYStep(sessionID, stem, idx, stepType, status, payload, metadata)
		if projErr != nil {
			return "", protocol.StatusIdle, nil, projErr
		}
		for offset, ev := range projected {
			ev.Seq = idx*1000 + int64(offset) + 1
			events = append(events, ev)
		}
	}
	if err := rows.Err(); err != nil {
		return "", protocol.StatusIdle, nil, err
	}

	sessionStatus := agyStatusFromTurnFlags(hasActiveAfterPlanner, hasWaitingAfterPlanner)
	title := readAGYSummaryTitle(path, stem)
	return title, sessionStatus, events, nil
}

type agyHistoryPosition struct {
	idx     int64
	ordinal int64
}

func readAGYSQLiteHistoryPage(path, sessionID string, req protocol.ReadHistoryRequest) (protocol.ReadHistoryResponse, error) {
	db, stem, err := openValidatedAGYSQLite(path)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	defer db.Close()

	limit := req.Limit
	if limit < 1 {
		limit = defaultHistoryLimit
	}
	if limit > maxHistoryLimit {
		limit = maxHistoryLimit
	}
	var boundary *agyHistoryPosition
	if req.SourceBeforeCursor != "" {
		parsed, parseErr := decodeAGYHistoryCursor(req.SourceBeforeCursor)
		if parseErr != nil {
			return protocol.ReadHistoryResponse{}, parseErr
		}
		var exists int
		if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx = ?)", parsed.idx).Scan(&exists); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if exists == 0 {
			return protocol.ReadHistoryResponse{}, errors.New("agy_history_cursor_expired")
		}
		boundary = &parsed
	}
	query := "SELECT idx FROM steps ORDER BY idx DESC LIMIT ?"
	args := []any{100}
	if boundary != nil {
		query = "SELECT idx FROM steps WHERE idx <= ? ORDER BY idx DESC LIMIT ?"
		args = []any{boundary.idx, 100}
	}
	rows, err := db.Query(query, args...)
	if err != nil {
		return protocol.ReadHistoryResponse{}, err
	}
	var indexes []int64
	for rows.Next() {
		var idx int64
		if err := rows.Scan(&idx); err != nil {
			rows.Close()
			return protocol.ReadHistoryResponse{}, err
		}
		if idx < 0 {
			rows.Close()
			return protocol.ReadHistoryResponse{}, errors.New("agy_step_invalid")
		}
		indexes = append(indexes, idx)
	}
	if err := rows.Err(); err != nil {
		rows.Close()
		return protocol.ReadHistoryResponse{}, err
	}
	rows.Close()

	type indexedEvents struct {
		idx    int64
		events []protocol.TranscriptEvent
	}
	byStep := make([]indexedEvents, 0, len(indexes))
	bytesRead := int64(0)
	for _, idx := range indexes {
		var row agySQLiteStepRow
		var stepType, status uint64
		var stepFormat int64
		if err := db.QueryRow(
			"SELECT idx, step_type, status, substr(step_payload, 1, ?), substr(metadata, 1, ?), step_format FROM steps WHERE idx = ?",
			agyMaxBlobBytes+1, agyMaxBlobBytes+1, idx,
		).Scan(&row.idx, &stepType, &status, &row.payload, &row.metadata, &stepFormat); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		if row.idx != idx || stepFormat != 0 || len(row.payload) > agyMaxBlobBytes || len(row.metadata) > agyMaxBlobBytes {
			return protocol.ReadHistoryResponse{}, errors.New("agy_step_invalid")
		}
		row.stepType, row.status = stepType, status
		rowBytes := int64(len(row.payload) + len(row.metadata))
		if rowBytes+bytesRead > maxHistoryPageBytes {
			break
		}
		bytesRead += rowBytes
		projected, projectErr := projectAGYStep(sessionID, stem, row.idx, row.stepType, row.status, row.payload, row.metadata)
		if projectErr != nil {
			return protocol.ReadHistoryResponse{}, projectErr
		}
		stepEvents := make([]protocol.TranscriptEvent, 0, len(projected))
		for ordinal, event := range projected {
			event.Seq = idx*1000 + int64(ordinal) + 1
			if boundary != nil && idx == boundary.idx && int64(ordinal+1) >= boundary.ordinal {
				continue
			}
			stepEvents = append(stepEvents, event)
		}
		byStep = append(byStep, indexedEvents{idx: idx, events: stepEvents})
	}

	var all []protocol.TranscriptEvent
	for i := len(byStep) - 1; i >= 0; i-- {
		all = append(all, byStep[i].events...)
	}
	if all == nil {
		all = []protocol.TranscriptEvent{}
	}
	truncated := len(all) > limit
	if truncated {
		all = all[len(all)-limit:]
	}
	more := truncated
	var next string
	if len(all) > 0 {
		oldest := all[0].Seq
		oldestIdx, oldestOrdinal := oldest/1000, oldest%1000
		if !more {
			var exists int
			if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx < ?)", oldestIdx).Scan(&exists); err != nil {
				return protocol.ReadHistoryResponse{}, err
			}
			more = exists != 0
		}
		if more {
			next = encodeAGYHistoryCursor(agyHistoryPosition{idx: oldestIdx, ordinal: oldestOrdinal})
		}
	} else if len(byStep) > 0 {
		oldestIdx := byStep[len(byStep)-1].idx
		var exists int
		if err := db.QueryRow("SELECT EXISTS(SELECT 1 FROM steps WHERE idx < ?)", oldestIdx).Scan(&exists); err != nil {
			return protocol.ReadHistoryResponse{}, err
		}
		more = exists != 0
		if more {
			next = encodeAGYHistoryCursor(agyHistoryPosition{idx: oldestIdx, ordinal: 1 << 30})
		}
	} else if len(indexes) > 0 {
		return protocol.ReadHistoryResponse{SessionID: sessionID, Events: []protocol.TranscriptEvent{}, HasMore: true, HistoryQuality: protocol.HistoryQualityPartial}, nil
	}
	quality := protocol.HistoryQualityComplete
	if more {
		quality = protocol.HistoryQualityExact
	}
	return protocol.ReadHistoryResponse{SessionID: sessionID, Events: all, HasMore: more, NextSourceCursor: next, HistoryQuality: quality}, nil
}

func encodeAGYHistoryCursor(position agyHistoryPosition) string {
	return "a1." + strconv.FormatInt(position.idx, 36) + "." + strconv.FormatInt(position.ordinal, 36)
}

func decodeAGYHistoryCursor(cursor string) (agyHistoryPosition, error) {
	parts := strings.Split(cursor, ".")
	if len(parts) != 3 || parts[0] != "a1" || len(cursor) > 64 {
		return agyHistoryPosition{}, errors.New("agy_history_cursor_invalid")
	}
	idx, idxErr := strconv.ParseInt(parts[1], 36, 64)
	ordinal, ordErr := strconv.ParseInt(parts[2], 36, 64)
	if idxErr != nil || ordErr != nil || idx < 0 || ordinal < 0 || ordinal > 1<<30 {
		return agyHistoryPosition{}, errors.New("agy_history_cursor_invalid")
	}
	return agyHistoryPosition{idx: idx, ordinal: ordinal}, nil
}

func extractAGYWorkDirFromRows(rows []agySQLiteStepRow, projects []config.ProjectConfig) string {
	var fallback string
	recordCandidate := func(raw string) string {
		cand := normalizeAGYPathCandidate(raw)
		if cand == "" || isAGYInternalPath(cand) {
			return ""
		}
		if matchProjectForWorkDir(cand, projects) != "" {
			if info, err := os.Stat(cand); err == nil && !info.IsDir() {
				return filepath.Dir(cand)
			}
			return cand
		}
		if fallback == "" {
			if info, err := os.Stat(cand); err == nil {
				if info.IsDir() {
					fallback = cand
				} else {
					fallback = filepath.Dir(cand)
				}
			}
		}
		return ""
	}

	pathKeys := []string{
		"cwd", "work_dir", "workDir", "workspace", "workspace_path", "workspacePath",
		"repo_path", "repoPath", "project_path", "projectPath",
		"directory_path", "DirectoryPath", "SearchPath", "TargetFile", "AbsolutePath", "file_path", "path",
	}

	for _, row := range rows {
		if len(row.metadata) > 0 {
			if meta, err := parseProtoFields(row.metadata); err == nil {
				if call, cerr := protoSubmessage(meta, 4); cerr == nil {
					if rawArgs, _ := protoText(call, 3); rawArgs != "" {
						var argsObj map[string]any
						if json.Unmarshal([]byte(rawArgs), &argsObj) == nil && argsObj != nil {
							for _, k := range pathKeys {
								if val := extractString(argsObj, k); val != "" {
									if matched := recordCandidate(val); matched != "" {
										return matched
									}
								}
							}
						}
					}
				}
				for _, s := range collectProtoPathStrings(meta, 0, 3) {
					if matched := recordCandidate(s); matched != "" {
						return matched
					}
				}
			}
		}
		if len(row.payload) > 0 {
			if step, err := parseProtoFields(row.payload); err == nil {
				for _, s := range collectProtoPathStrings(step, 0, 3) {
					if matched := recordCandidate(s); matched != "" {
						return matched
					}
				}
			}
		}
	}
	return fallback
}

func collectProtoPathStrings(fields map[protoKey][]protoValue, depth, maxDepth int) []string {
	if depth > maxDepth || len(fields) == 0 {
		return nil
	}
	var out []string
	for k, vals := range fields {
		if k.wire != 2 {
			continue
		}
		for _, v := range vals {
			if len(v.bytes) == 0 || len(v.bytes) > 1024 {
				continue
			}
			s := string(v.bytes)
			if looksLikeAGYPathOrURI(s) {
				out = append(out, s)
			} else if depth < maxDepth {
				if sub, err := parseProtoFields(v.bytes); err == nil && len(sub) > 0 {
					out = append(out, collectProtoPathStrings(sub, depth+1, maxDepth)...)
				}
			}
			if len(out) >= 32 {
				return out
			}
		}
	}
	return out
}

func looksLikeAGYPathOrURI(s string) bool {
	s = strings.TrimSpace(s)
	if len(s) < 3 || strings.ContainsAny(s, "\r\n\x00") {
		return false
	}
	if strings.HasPrefix(s, "file://") {
		return true
	}
	if strings.HasPrefix(s, "/") && !strings.HasPrefix(s, "//") {
		return !strings.ContainsAny(s, " \t{}[]\"")
	}
	if len(s) >= 3 && ((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= 'a' && s[0] <= 'z')) && s[1] == ':' && (s[2] == '\\' || s[2] == '/') {
		return !strings.ContainsAny(s, "{}[]\"")
	}
	return false
}

func normalizeAGYPathCandidate(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" {
		return ""
	}
	if strings.HasPrefix(s, "file://") {
		u, err := url.Parse(s)
		if err != nil {
			return ""
		}
		p := u.Path
		if runtime.GOOS == "windows" && len(p) >= 3 && p[0] == '/' && p[2] == ':' {
			p = p[1:]
		}
		s = p
	}
	if !filepath.IsAbs(s) {
		return ""
	}
	return filepath.Clean(s)
}

func isAGYInternalPath(p string) bool {
	lower := strings.ToLower(filepath.ToSlash(p))
	return strings.Contains(lower, "/.gemini/antigravity") || strings.Contains(lower, "/agy-slots/")
}

func readAGYSummaryTitle(dbPath, conversationID string) string {
	candidates := []string{
		filepath.Join(filepath.Dir(filepath.Dir(dbPath)), "conversation_summaries.db"),
		filepath.Join(filepath.Dir(dbPath), "conversation_summaries.db"),
	}
	for _, sumPath := range candidates {
		if _, err := os.Stat(sumPath); err != nil {
			continue
		}
		db, err := sql.Open("sqlite", sqliteReadOnlyURI(sumPath))
		if err != nil {
			continue
		}
		_, _ = db.Exec("PRAGMA query_only = ON")
		rows, qerr := db.Query(
			"SELECT substr(title, 1, 161), substr(preview, 1, 161) FROM conversation_summaries WHERE conversation_id = ? LIMIT 2",
			conversationID,
		)
		if qerr != nil {
			db.Close()
			continue
		}
		var titles []string
		for rows.Next() {
			var t, p sql.NullString
			if rows.Scan(&t, &p) == nil {
				val := strings.TrimSpace(t.String)
				if val == "" {
					val = strings.TrimSpace(p.String)
				}
				titles = append(titles, val)
			}
		}
		rows.Close()
		db.Close()
		if len(titles) == 1 && titles[0] != "" {
			return truncateTitle(titles[0], 160)
		}
	}
	return ""
}
