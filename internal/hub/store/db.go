package store

import (
	"context"
	"database/sql"
	"embed"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/google/uuid"
	_ "modernc.org/sqlite"
)

//go:embed migrations/*.sql
var migrationsFS embed.FS

const (
	sqliteDriver                   = "sqlite"
	timeFormat                     = "2006-01-02T15:04:05.000000000Z"
	coreSchemaCompatibilityCeiling = 14
)

var (
	ErrNotFound             = errors.New("not found")
	ErrConflict             = errors.New("conflict")
	ErrOperatorUnauthorized = errors.New("operator unauthorized")
	ErrCursorExpired        = errors.New("cursor expired")
	ErrEnrollTokenInvalid   = errors.New("enroll token invalid, expired, or already consumed")
	ErrGrantUnavailable     = errors.New("cli auth grant is not pending or has expired")
)

type migration struct {
	version int
	file    string
}

var coreMigrations = []migration{
	{version: 1, file: "migrations/001_init.sql"},
	{version: 2, file: "migrations/002_phase1.sql"},
	{version: 3, file: "migrations/003_phase2.sql"},
	{version: 4, file: "migrations/004_v62_enhancements.sql"},
	{version: 5, file: "migrations/005_v64_session_archive.sql"},
	{version: 6, file: "migrations/006_v65_t3_turn_timeline.sql"},
	{version: 7, file: "migrations/007_session_message_operations.sql"},
	{version: 8, file: "migrations/008_session_directory_cursor.sql"},
	{version: 9, file: "migrations/009_session_observation_evidence.sql"},
	{version: 10, file: "migrations/010_turn_receipt_recovery.sql"},
	{version: 11, file: "migrations/011_session_account_slot_presence.sql"},
	{version: 12, file: "migrations/012_turn_checkpoints.sql"},
	{version: 13, file: "migrations/013_pending_approvals.sql"},
	{version: 14, file: "migrations/014_session_pinned.sql"},
}

var cacheMigrations = []migration{
	{version: 1, file: "migrations/001_cache.sql"},
	{version: 2, file: "migrations/002_cache_ingestion_cursor.sql"},
	{version: 3, file: "migrations/003_cache_perf_index.sql"},
}

// Store manages the persistent fleet.db (writer + reader pools) and disposable transcript_cache.db.
type Store struct {
	dataDir     string
	corePath    string
	cachePath   string
	writer      *sql.DB
	reader      *sql.DB
	cacheDB     *sql.DB
	cacheReader *sql.DB

	apiKeyTouchMu   sync.Mutex
	apiKeyLastTouch map[string]time.Time

	cursorGenMu    sync.RWMutex
	cachedCacheGen string
	cachedDirGen   string

	auditFacetsMu sync.RWMutex
	auditFacets   AuditFacets
	auditFacetsAt time.Time
}

// Open initializes the SQLite databases in dataDir, configures pragmas and connection pools,
// and applies monotonic PRAGMA user_version migrations.
func Open(dataDir string) (*Store, error) {
	if strings.TrimSpace(dataDir) == "" {
		return nil, errors.New("dataDir must not be empty")
	}
	if err := os.MkdirAll(dataDir, 0o750); err != nil {
		return nil, fmt.Errorf("create data dir: %w", err)
	}

	corePath := filepath.Join(dataDir, "fleet.db")
	cachePath := filepath.Join(dataDir, "transcript_cache.db")

	coreWriterQuery := "_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)&_pragma=temp_store(MEMORY)&_pragma=mmap_size(0)&_pragma=cache_size(-8000)"
	coreReaderQuery := "_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)&_pragma=temp_store(MEMORY)&_pragma=mmap_size(0)&_pragma=cache_size(-4000)&_pragma=query_only(ON)"

	writer, err := sql.Open(sqliteDriver, buildSQLiteDSN(corePath, coreWriterQuery))
	if err != nil {
		return nil, fmt.Errorf("open core writer db: %w", err)
	}
	writer.SetMaxOpenConns(1)
	writer.SetMaxIdleConns(1)

	reader, err := sql.Open(sqliteDriver, buildSQLiteDSN(corePath, coreReaderQuery))
	if err != nil {
		_ = writer.Close()
		return nil, fmt.Errorf("open core reader db: %w", err)
	}
	reader.SetMaxOpenConns(4)
	reader.SetMaxIdleConns(4)

	cacheWriterQuery := "_pragma=auto_vacuum(INCREMENTAL)&_pragma=journal_mode(WAL)&_pragma=synchronous(NORMAL)&_pragma=busy_timeout(5000)&_pragma=temp_store(MEMORY)&_pragma=mmap_size(0)&_pragma=cache_size(-4000)"
	cacheReaderQuery := "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=temp_store(MEMORY)&_pragma=mmap_size(0)&_pragma=cache_size(-4000)&_pragma=query_only(ON)"

	cacheDB, err := sql.Open(sqliteDriver, buildSQLiteDSN(cachePath, cacheWriterQuery))
	if err != nil {
		_ = reader.Close()
		_ = writer.Close()
		return nil, fmt.Errorf("open cache db: %w", err)
	}
	cacheDB.SetMaxOpenConns(1)
	cacheDB.SetMaxIdleConns(1)

	cacheReader, err := sql.Open(sqliteDriver, buildSQLiteDSN(cachePath, cacheReaderQuery))
	if err != nil {
		_ = cacheDB.Close()
		_ = reader.Close()
		_ = writer.Close()
		return nil, fmt.Errorf("open cache reader db: %w", err)
	}
	cacheReader.SetMaxOpenConns(4)
	cacheReader.SetMaxIdleConns(4)

	s := &Store{
		dataDir:         dataDir,
		corePath:        corePath,
		cachePath:       cachePath,
		writer:          writer,
		reader:          reader,
		cacheDB:         cacheDB,
		cacheReader:     cacheReader,
		apiKeyLastTouch: make(map[string]time.Time),
	}

	if err := s.initAndMigrate(); err != nil {
		_ = s.Close()
		return nil, err
	}
	return s, nil
}

func buildSQLiteDSN(path string, rawQuery string) string {
	// Always use a standards-compliant file URI. In particular, a Windows drive
	// path must be rendered as file:///C:/...; the shorthand file:C:/... can be
	// parsed as a URI with an authority and make the core/cache paths alias on
	// Windows, causing the cache migration runner to see the core schema version.
	slashPath := filepath.ToSlash(path)
	if len(slashPath) >= 2 && slashPath[1] == ':' {
		slashPath = "/" + slashPath
	}
	u := &url.URL{
		Scheme:   "file",
		Path:     slashPath,
		RawQuery: rawQuery,
	}
	return u.String()
}

func (s *Store) initAndMigrate() error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	for _, db := range []*sql.DB{s.writer, s.reader, s.cacheDB, s.cacheReader} {
		if err := db.PingContext(ctx); err != nil {
			return fmt.Errorf("ping sqlite db: %w", err)
		}
	}

	coreVersion, err := schemaVersion(ctx, s.writer)
	if err != nil {
		return fmt.Errorf("read core schema version: %w", err)
	}
	cacheVersion, err := schemaVersion(ctx, s.cacheDB)
	if err != nil {
		return fmt.Errorf("read cache schema version: %w", err)
	}
	if err := applyMigrationsWithVersionCeiling(ctx, s.writer, coreMigrations, false, coreSchemaCompatibilityCeiling); err != nil {
		return fmt.Errorf("migrate core db: %w", err)
	}
	if err := applyMigrations(ctx, s.cacheDB, cacheMigrations, true); err != nil {
		return fmt.Errorf("migrate cache db: %w", err)
	}
	if err := validateCoreSchema(ctx, s.writer); err != nil {
		return fmt.Errorf("validate core db schema: %w", err)
	}
	if err := validateCacheSchema(ctx, s.cacheDB); err != nil {
		return fmt.Errorf("validate cache db schema: %w", err)
	}
	if err := s.rotateCursorGenerations(ctx, coreVersion < maxMigrationVersion(coreMigrations), cacheVersion < maxMigrationVersion(cacheMigrations)); err != nil {
		return fmt.Errorf("rotate cursor generations: %w", err)
	}
	return nil
}

func (s *Store) invalidateCursorGenerations(directory, cache bool) {
	s.cursorGenMu.Lock()
	if directory {
		s.cachedDirGen = ""
	}
	if cache {
		s.cachedCacheGen = ""
	}
	s.cursorGenMu.Unlock()
}

func (s *Store) rotateCursorGenerations(ctx context.Context, directory, cache bool) error {
	if cache {
		cacheTx, err := s.cacheDB.BeginTx(ctx, nil)
		if err != nil {
			return err
		}
		if _, err := cacheTx.ExecContext(ctx, `UPDATE cache_metadata SET cursor_generation=? WHERE id=1`, uuid.NewString()); err != nil {
			_ = cacheTx.Rollback()
			return err
		}
		if err := cacheTx.Commit(); err != nil {
			return err
		}
		s.invalidateCursorGenerations(false, true)
	}
	if directory {
		coreTx, err := s.writer.BeginTx(ctx, nil)
		if err != nil {
			return err
		}
		if _, err := coreTx.ExecContext(ctx, `UPDATE directory_metadata SET cursor_generation=? WHERE id=1`, uuid.NewString()); err != nil {
			_ = coreTx.Rollback()
			return err
		}
		if err := coreTx.Commit(); err != nil {
			return err
		}
		s.invalidateCursorGenerations(true, false)
	}
	return nil
}

// InvalidateCursorsAfterRestore must be called before serving requests after a
// database restore that can rewind cache or directory sequence positions.
func (s *Store) InvalidateCursorsAfterRestore(ctx context.Context) error {
	return s.rotateCursorGenerations(ctx, true, true)
}

func schemaVersion(ctx context.Context, db *sql.DB) (int, error) {
	var version int
	err := db.QueryRowContext(ctx, "PRAGMA user_version").Scan(&version)
	return version, err
}

func maxMigrationVersion(migrations []migration) int {
	maxVersion := 0
	for _, item := range migrations {
		if item.version > maxVersion {
			maxVersion = item.version
		}
	}
	return maxVersion
}

func validateCoreSchema(ctx context.Context, db *sql.DB) error {
	if err := requireSQLiteObjects(ctx, db, []string{
		"table:sessions", "table:commands", "table:prompt_queue", "table:turn_results", "table:session_message_operations",
		"table:session_directory", "table:directory_metadata", "table:pending_session_questions", "table:pending_approvals",
	}); err != nil {
		return err
	}
	if err := requireSQLiteColumns(ctx, db, "sessions", []string{"id", "node_id", "native_id", "work_dir", "updated_at", "client_version", "native_started_at", "native_ended_at", "evidence_json", "capture_quality", "account_slot_explicit", "pinned"}); err != nil {
		return err
	}
	if err := requireSQLiteColumns(ctx, db, "turn_results", []string{"checkpoint_ref", "checkpoint_tree", "checkpoint_state"}); err != nil {
		return err
	}
	if err := requireSQLiteColumns(ctx, db, "session_message_operations", []string{"operation_id", "token_hash", "operator_id", "session_id", "request_digest", "receipt_state", "projection_pending"}); err != nil {
		return err
	}
	if err := requireSQLiteColumns(ctx, db, "pending_session_questions", []string{"session_id", "request_id", "question_generation", "question_json", "created_at", "updated_at"}); err != nil {
		return err
	}
	if err := requireSQLiteColumns(ctx, db, "pending_approvals", []string{"session_id", "request_id", "approval_json", "created_at", "updated_at"}); err != nil {
		return err
	}
	return requireSQLiteColumns(ctx, db, "session_directory", []string{"seq", "session_id"})
}

func validateCacheSchema(ctx context.Context, db *sql.DB) error {
	if err := requireSQLiteObjects(ctx, db, []string{
		"table:cached_events", "table:cache_metadata", "table:cached_events_fts",
		"trigger:cached_events_ai", "trigger:cached_events_ad", "trigger:cached_events_au",
	}); err != nil {
		return err
	}
	return requireSQLiteColumns(ctx, db, "cached_events", []string{"hub_cursor", "session_id", "capture_class", "ingestion_key", "payload_json"})
}

func requireSQLiteObjects(ctx context.Context, db *sql.DB, objects []string) error {
	for _, object := range objects {
		kind, name, ok := strings.Cut(object, ":")
		if !ok {
			return errors.New("invalid required sqlite object")
		}
		var exists int
		if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM sqlite_master WHERE type=? AND name=?`, kind, name).Scan(&exists); err != nil {
			return fmt.Errorf("inspect sqlite object %s: %w", name, err)
		}
		if exists != 1 {
			return fmt.Errorf("required sqlite %s %s is missing", kind, name)
		}
	}
	return nil
}

func requireSQLiteColumns(ctx context.Context, db *sql.DB, table string, required []string) error {
	rows, err := db.QueryContext(ctx, `PRAGMA table_info(`+table+`)`)
	if err != nil {
		return fmt.Errorf("inspect sqlite table %s: %w", table, err)
	}
	columns := make(map[string]struct{}, len(required))
	for rows.Next() {
		var cid, notnull, pk int
		var name, typ string
		var defaultValue sql.NullString
		if err := rows.Scan(&cid, &name, &typ, &notnull, &defaultValue, &pk); err != nil {
			_ = rows.Close()
			return fmt.Errorf("scan sqlite table %s columns: %w", table, err)
		}
		columns[name] = struct{}{}
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		return fmt.Errorf("read sqlite table %s columns: %w", table, err)
	}
	if err := rows.Close(); err != nil {
		return err
	}
	for _, name := range required {
		if _, ok := columns[name]; !ok {
			return fmt.Errorf("required sqlite column %s.%s is missing", table, name)
		}
	}
	return nil
}

func applyMigrations(ctx context.Context, db *sql.DB, migrations []migration, ensureIncrementalVacuum bool) error {
	return applyMigrationsWithVersionCeiling(ctx, db, migrations, ensureIncrementalVacuum, maxMigrationVersion(migrations))
}

// applyMigrationsWithVersionCeiling lets rollback-compatible binaries accept
// one known additive schema version while applying only migrations they know.
func applyMigrationsWithVersionCeiling(ctx context.Context, db *sql.DB, migrations []migration, ensureIncrementalVacuum bool, versionCeiling int) error {
	var currentVersion int
	if err := db.QueryRowContext(ctx, "PRAGMA user_version").Scan(&currentVersion); err != nil {
		return fmt.Errorf("read user_version: %w", err)
	}
	maxVersion := 0
	for _, migration := range migrations {
		if migration.version > maxVersion {
			maxVersion = migration.version
		}
	}
	if versionCeiling > maxVersion {
		maxVersion = versionCeiling
	}
	if currentVersion > maxVersion {
		return fmt.Errorf("unsupported sqlite schema version %d (maximum supported %d)", currentVersion, maxVersion)
	}
	if currentVersion == 0 {
		var userObjects int
		if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM sqlite_master WHERE type IN ('table', 'view', 'trigger', 'index') AND name NOT LIKE 'sqlite_%'`).Scan(&userObjects); err != nil {
			return fmt.Errorf("validate unversioned sqlite schema: %w", err)
		}
		if userObjects != 0 {
			return fmt.Errorf("unversioned sqlite database contains %d schema objects", userObjects)
		}
	}

	if ensureIncrementalVacuum && currentVersion == 0 {
		var av int
		if err := db.QueryRowContext(ctx, "PRAGMA auto_vacuum").Scan(&av); err != nil {
			return fmt.Errorf("read auto_vacuum: %w", err)
		}
		if av != 2 {
			if _, err := db.ExecContext(ctx, "PRAGMA auto_vacuum = INCREMENTAL; VACUUM;"); err != nil {
				return fmt.Errorf("enable incremental auto_vacuum: %w", err)
			}
		}
	}

	for _, m := range migrations {
		if m.version <= currentVersion {
			continue
		}
		rawSQL, err := migrationsFS.ReadFile(m.file)
		if err != nil {
			return fmt.Errorf("read migration %s: %w", m.file, err)
		}
		if err := executeMigrationSQL(ctx, db, m.version, string(rawSQL)); err != nil {
			return fmt.Errorf("migration %s: %w", m.file, err)
		}
		currentVersion = m.version
	}
	return nil
}

// executeMigrationSQL keeps the SQL and schema-version commit indivisible. Its
// narrow seam also lets recovery tests inject failures at actual SQL boundaries.
func executeMigrationSQL(ctx context.Context, db *sql.DB, version int, rawSQL string) error {
	tx, err := db.BeginTx(ctx, nil)
	if err != nil {
		return err
	}
	defer tx.Rollback()
	if _, err = tx.ExecContext(ctx, rawSQL); err != nil {
		return err
	}
	if _, err = tx.ExecContext(ctx, fmt.Sprintf("PRAGMA user_version = %d", version)); err != nil {
		return err
	}
	return tx.Commit()
}

// CheckpointCoreWAL performs a passive WAL checkpoint on fleet.db to keep WAL growth bounded.
func (s *Store) CheckpointCoreWAL(ctx context.Context) error {
	if s == nil || s.writer == nil {
		return nil
	}
	var busy, logPages, checkpointed int
	return s.writer.QueryRowContext(ctx, "PRAGMA wal_checkpoint(PASSIVE)").Scan(&busy, &logPages, &checkpointed)
}

// Close closes all database connection pools held by Store.
func (s *Store) Close() error {
	if s == nil {
		return nil
	}
	var errs []error
	if s.reader != nil {
		errs = append(errs, s.reader.Close())
	}
	if s.writer != nil {
		errs = append(errs, s.writer.Close())
	}
	if s.cacheReader != nil {
		errs = append(errs, s.cacheReader.Close())
	}
	if s.cacheDB != nil {
		errs = append(errs, s.cacheDB.Close())
	}
	return errors.Join(errs...)
}

// SnapshotCoreDB creates an atomic consistent snapshot of fleet.db at destPath via VACUUM INTO
// and verifies the snapshot with PRAGMA quick_check before moving it into place.
func (s *Store) SnapshotCoreDB(destPath string) error {
	if strings.TrimSpace(destPath) == "" {
		return errors.New("destPath must not be empty")
	}
	destDir := filepath.Dir(destPath)
	if err := os.MkdirAll(destDir, 0o750); err != nil {
		return fmt.Errorf("mkdir snapshot dir: %w", err)
	}

	tmpPath := filepath.Join(destDir, ".snapshot-"+uuid.NewString()+".db")
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpPath)
		}
	}()

	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()

	if _, err := s.writer.ExecContext(ctx, "VACUUM INTO ?", tmpPath); err != nil {
		return fmt.Errorf("vacuum into snapshot: %w", err)
	}

	snapDB, err := sql.Open(sqliteDriver, buildSQLiteDSN(tmpPath, "_pragma=busy_timeout(5000)"))
	if err != nil {
		return fmt.Errorf("open snapshot for verification: %w", err)
	}
	rows, err := snapDB.QueryContext(ctx, "PRAGMA quick_check")
	if err != nil {
		_ = snapDB.Close()
		return fmt.Errorf("run quick_check on snapshot: %w", err)
	}
	var results []string
	for rows.Next() {
		var r string
		if scanErr := rows.Scan(&r); scanErr != nil {
			_ = rows.Close()
			_ = snapDB.Close()
			return fmt.Errorf("scan quick_check result: %w", scanErr)
		}
		results = append(results, r)
	}
	if err := rows.Err(); err != nil {
		_ = rows.Close()
		_ = snapDB.Close()
		return fmt.Errorf("iterate quick_check results: %w", err)
	}
	_ = rows.Close()
	if err := snapDB.Close(); err != nil {
		return fmt.Errorf("close snapshot db: %w", err)
	}

	if len(results) != 1 || results[0] != "ok" {
		return fmt.Errorf("snapshot quick_check failed: %v", results)
	}

	if err := os.Rename(tmpPath, destPath); err != nil {
		return fmt.Errorf("rename snapshot: %w", err)
	}
	cleanup = false
	return nil
}

// PruneCoreTables deletes expired operational records and clears aged diff patches in fleet.db.
func (s *Store) PruneCoreTables(ctx context.Context, now time.Time) (int64, error) {
	if now.IsZero() {
		now = time.Now().UTC()
	} else {
		now = now.UTC()
	}

	cutoff30d := formatTime(now.Add(-30 * 24 * time.Hour))
	cutoff90d := formatTime(now.Add(-90 * 24 * time.Hour))
	cutoff24h := formatTime(now.Add(-24 * time.Hour))
	cutoff7d := formatTime(now.Add(-7 * 24 * time.Hour))

	tx, err := s.writer.BeginTx(ctx, nil)
	if err != nil {
		return 0, fmt.Errorf("begin prune core tables: %w", err)
	}
	defer func() {
		_ = tx.Rollback()
	}()

	var totalAffected int64
	stmts := []struct {
		name  string
		query string
		args  []any
	}{
		{
			name:  "commands",
			query: `DELETE FROM commands WHERE status IN ('succeeded', 'failed', 'cancelled', 'timed_out', 'rejected', 'dispatch_unknown') AND COALESCE(finished_at, updated_at, created_at) < ? AND NOT EXISTS (SELECT 1 FROM session_message_operations op WHERE op.command_id = commands.id AND op.projection_pending = 1)`,
			args:  []any{cutoff30d},
		},
		{
			name:  "prompt_queue",
			query: `DELETE FROM prompt_queue WHERE status IN ('dispatched', 'done', 'cancelled', 'failed') AND updated_at < ?`,
			args:  []any{cutoff30d},
		},
		{
			name:  "incidents",
			query: `DELETE FROM incidents WHERE status = 'resolved' AND COALESCE(resolved_at, opened_at) < ?`,
			args:  []any{cutoff90d},
		},
		{
			name:  "audit_log",
			query: `DELETE FROM audit_log WHERE created_at < ?`,
			args:  []any{cutoff90d},
		},
		{
			name:  "turn_results",
			query: `UPDATE turn_results SET diff_patch = '' WHERE diff_patch != '' AND created_at < ?`,
			args:  []any{cutoff30d},
		},
		{
			name:  "cli_auth_grants",
			query: `DELETE FROM cli_auth_grants WHERE expires_at < ?`,
			args:  []any{cutoff24h},
		},
		{
			name:  "enroll_tokens",
			query: `DELETE FROM enroll_tokens WHERE (consumed_at IS NOT NULL AND consumed_at < ?) OR expires_at < ?`,
			args:  []any{cutoff7d, cutoff7d},
		},
	}

	for _, st := range stmts {
		res, err := tx.ExecContext(ctx, st.query, st.args...)
		if err != nil {
			return totalAffected, fmt.Errorf("prune %s: %w", st.name, err)
		}
		if n, err := res.RowsAffected(); err == nil {
			totalAffected += n
		}
	}

	if err := tx.Commit(); err != nil {
		return totalAffected, fmt.Errorf("commit prune core tables: %w", err)
	}
	return totalAffected, nil
}

func formatTime(t time.Time) string {
	return t.UTC().Format(timeFormat)
}

func formatNullTime(t *time.Time) sql.NullString {
	if t == nil || t.IsZero() {
		return sql.NullString{}
	}
	return sql.NullString{String: formatTime(*t), Valid: true}
}

func parseTime(s string) (time.Time, error) {
	t, err := time.Parse(time.RFC3339Nano, s)
	if err != nil {
		return time.Time{}, fmt.Errorf("parse timestamp %q: %w", s, err)
	}
	return t.UTC(), nil
}

func parseNullTime(ns sql.NullString) (*time.Time, error) {
	if !ns.Valid || ns.String == "" {
		return nil, nil
	}
	t, err := parseTime(ns.String)
	if err != nil {
		return nil, err
	}
	return &t, nil
}

func nullString(s string) sql.NullString {
	if s == "" {
		return sql.NullString{}
	}
	return sql.NullString{String: s, Valid: true}
}

func isUniqueConstraintErr(err error) bool {
	if err == nil {
		return false
	}
	msg := err.Error()
	return strings.Contains(msg, "UNIQUE constraint failed") || strings.Contains(msg, "constraint failed: UNIQUE")
}
