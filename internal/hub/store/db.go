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
	"time"

	"github.com/google/uuid"
	_ "modernc.org/sqlite"
)

//go:embed migrations/*.sql
var migrationsFS embed.FS

const (
	sqliteDriver = "sqlite"
	timeFormat   = "2006-01-02T15:04:05.000000000Z"
)

var (
	ErrNotFound           = errors.New("not found")
	ErrConflict           = errors.New("conflict")
	ErrEnrollTokenInvalid = errors.New("enroll token invalid, expired, or already consumed")
	ErrGrantUnavailable   = errors.New("cli auth grant is not pending or has expired")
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
}

var cacheMigrations = []migration{
	{version: 1, file: "migrations/001_cache.sql"},
}

// Store manages the persistent fleet.db (writer + reader pools) and disposable transcript_cache.db.
type Store struct {
	dataDir   string
	corePath  string
	cachePath string
	writer    *sql.DB
	reader    *sql.DB
	cacheDB   *sql.DB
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

	coreQuery := "_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)&_pragma=foreign_keys(ON)"
	coreDSN := buildSQLiteDSN(corePath, coreQuery)

	writer, err := sql.Open(sqliteDriver, coreDSN)
	if err != nil {
		return nil, fmt.Errorf("open core writer db: %w", err)
	}
	writer.SetMaxOpenConns(1)
	writer.SetMaxIdleConns(1)

	reader, err := sql.Open(sqliteDriver, coreDSN)
	if err != nil {
		_ = writer.Close()
		return nil, fmt.Errorf("open core reader db: %w", err)
	}
	reader.SetMaxOpenConns(4)
	reader.SetMaxIdleConns(4)

	cacheQuery := "_pragma=auto_vacuum(INCREMENTAL)&_pragma=journal_mode(WAL)&_pragma=busy_timeout(5000)"
	cacheDSN := buildSQLiteDSN(cachePath, cacheQuery)

	cacheDB, err := sql.Open(sqliteDriver, cacheDSN)
	if err != nil {
		_ = reader.Close()
		_ = writer.Close()
		return nil, fmt.Errorf("open cache db: %w", err)
	}
	cacheDB.SetMaxOpenConns(1)
	cacheDB.SetMaxIdleConns(1)

	s := &Store{
		dataDir:   dataDir,
		corePath:  corePath,
		cachePath: cachePath,
		writer:    writer,
		reader:    reader,
		cacheDB:   cacheDB,
	}

	if err := s.initAndMigrate(); err != nil {
		_ = s.Close()
		return nil, err
	}
	return s, nil
}

func buildSQLiteDSN(path string, rawQuery string) string {
	// Use a file: URI with forward slashes so Windows drive paths (e.g. C:/...) work reliably
	// alongside modernc.org/sqlite _pragma query parameters.
	slashPath := filepath.ToSlash(path)
	if strings.HasPrefix(slashPath, "/") {
		u := &url.URL{
			Scheme:   "file",
			Path:     slashPath,
			RawQuery: rawQuery,
		}
		return u.String()
	}
	return "file:" + slashPath + "?" + rawQuery
}

func (s *Store) initAndMigrate() error {
	ctx, cancel := context.WithTimeout(context.Background(), 30*time.Second)
	defer cancel()

	for _, db := range []*sql.DB{s.writer, s.reader, s.cacheDB} {
		if err := db.PingContext(ctx); err != nil {
			return fmt.Errorf("ping sqlite db: %w", err)
		}
	}

	if err := applyMigrations(ctx, s.writer, coreMigrations, false); err != nil {
		return fmt.Errorf("migrate core db: %w", err)
	}
	if err := applyMigrations(ctx, s.cacheDB, cacheMigrations, true); err != nil {
		return fmt.Errorf("migrate cache db: %w", err)
	}
	return nil
}

func applyMigrations(ctx context.Context, db *sql.DB, migrations []migration, ensureIncrementalVacuum bool) error {
	var currentVersion int
	if err := db.QueryRowContext(ctx, "PRAGMA user_version").Scan(&currentVersion); err != nil {
		return fmt.Errorf("read user_version: %w", err)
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
		tx, err := db.BeginTx(ctx, nil)
		if err != nil {
			return fmt.Errorf("begin migration %d: %w", m.version, err)
		}
		if _, err := tx.ExecContext(ctx, string(rawSQL)); err != nil {
			_ = tx.Rollback()
			return fmt.Errorf("exec migration %s: %w", m.file, err)
		}
		if _, err := tx.ExecContext(ctx, fmt.Sprintf("PRAGMA user_version = %d", m.version)); err != nil {
			_ = tx.Rollback()
			return fmt.Errorf("set user_version %d: %w", m.version, err)
		}
		if err := tx.Commit(); err != nil {
			return fmt.Errorf("commit migration %d: %w", m.version, err)
		}
		currentVersion = m.version
	}
	return nil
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
			query: `DELETE FROM commands WHERE status IN ('succeeded', 'failed', 'cancelled', 'timed_out') AND COALESCE(finished_at, updated_at, created_at) < ?`,
			args:  []any{cutoff30d},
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
