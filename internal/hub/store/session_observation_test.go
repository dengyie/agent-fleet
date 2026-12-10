package store

import (
	"context"
	"database/sql"
	"github.com/dengyie/agent-fleet/internal/protocol"
	"path/filepath"
	"testing"
	"time"
)

func TestDiscoveredObservationRoundTripAndUnknownPreservation(t *testing.T) {
	st := openTestStore(t)
	seedMessageOperation(t, st)
	ctx := context.Background()
	start := time.Date(2026, 12, 9, 1, 0, 0, 0, time.UTC)
	end := start.Add(5 * time.Minute)
	entry := DiscoveredSessionInput{NativeID: "observed-native", Engine: protocol.EngineCodex, Title: "Native title", Model: "observed-model", Effort: "high", RotationGroup: "owner-profile", ClientVersion: "0.160", StartedAt: &start, EndedAt: &end, CaptureQuality: "bounded_recent", Evidence: protocol.SessionMetadataEvidence{ClientVersion: "native_metadata", StartedAt: "native_metadata", EndedAt: "native_metadata", Model: "native_transcript"}}
	sess, _, err := st.UpsertDiscoveredSession(ctx, "node-operations", entry)
	if err != nil {
		t.Fatal(err)
	}
	loaded, err := st.GetSession(ctx, sess.ID)
	if err != nil {
		t.Fatal(err)
	}
	if loaded.ClientVersion != "0.160" || loaded.StartedAt == nil || !loaded.StartedAt.Equal(start) || loaded.Evidence.Model != "native_transcript" || loaded.CaptureQuality != "bounded_recent" {
		t.Fatalf("observation lost: %+v", loaded)
	}
	_, _, err = st.UpsertDiscoveredSession(ctx, "node-operations", DiscoveredSessionInput{NativeID: entry.NativeID, Engine: entry.Engine, Title: entry.Title})
	if err != nil {
		t.Fatal(err)
	}
	loaded, err = st.GetSession(ctx, sess.ID)
	if err != nil || loaded.ClientVersion != "0.160" || loaded.Evidence.StartedAt != "native_metadata" {
		t.Fatalf("unknown update erased observations: %+v err=%v", loaded, err)
	}
}

func TestObservationMigrationFromPublishedV6AndAtomicRollback(t *testing.T) {
	ctx := context.Background()
	for _, failColumn := range []string{"", "client_version", "native_started_at", "native_ended_at", "evidence_json", "capture_quality"} {
		t.Run("boundary-"+failColumn, func(t *testing.T) {
			dir := t.TempDir()
			db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(dir, "fleet.db"), "_pragma=foreign_keys(ON)"))
			if err != nil {
				t.Fatal(err)
			}
			defer db.Close()
			if err := applyMigrations(ctx, db, coreMigrations[:6], false); err != nil {
				t.Fatal(err)
			}
			if _, err := db.ExecContext(ctx, `INSERT INTO users(id,username,password_hash,role,disabled,created_at,updated_at) VALUES ('preserved','preserved','hash','admin',0,'2026-12-09T00:00:00Z','2026-12-09T00:00:00Z')`); err != nil {
				t.Fatal(err)
			}
			if err := applyMigrations(ctx, db, coreMigrations[:8], false); err != nil {
				t.Fatal(err)
			}
			if failColumn != "" {
				if _, err := db.ExecContext(ctx, `ALTER TABLE sessions ADD COLUMN `+failColumn+` TEXT`); err != nil {
					t.Fatal(err)
				}
			}
			err = applyMigrations(ctx, db, coreMigrations, false)
			if failColumn != "" {
				if err == nil {
					t.Fatal("expected duplicate-column migration failure")
				}
				var v int
				if err := db.QueryRowContext(ctx, `PRAGMA user_version`).Scan(&v); err != nil || v != 8 {
					t.Fatalf("rollback version=%d err=%v", v, err)
				}
				for _, column := range []string{"client_version", "native_started_at", "native_ended_at", "evidence_json", "capture_quality"} {
					var n int
					if err := db.QueryRowContext(ctx, `SELECT COUNT(*) FROM pragma_table_info('sessions') WHERE name=?`, column).Scan(&n); err != nil {
						t.Fatal(err)
					}
					want := 0
					if column == failColumn {
						want = 1
					}
					if n != want {
						t.Fatalf("partial DDL survived rollback: %s=%d", column, n)
					}
				}
			} else if err != nil {
				t.Fatal(err)
			}
			var user string
			if err := db.QueryRowContext(ctx, `SELECT username FROM users WHERE id='preserved'`).Scan(&user); err != nil || user != "preserved" {
				t.Fatalf("migration lost source row: %q err=%v", user, err)
			}
			var integrity string
			if err := db.QueryRowContext(ctx, `PRAGMA integrity_check`).Scan(&integrity); err != nil || integrity != "ok" {
				t.Fatalf("integrity=%s err=%v", integrity, err)
			}
			rows, err := db.QueryContext(ctx, `PRAGMA foreign_key_check`)
			if err != nil {
				t.Fatal(err)
			}
			defer rows.Close()
			if rows.Next() {
				t.Fatal("foreign key violations")
			}
		})
	}
}
