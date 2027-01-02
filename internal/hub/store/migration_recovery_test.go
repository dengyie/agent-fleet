package store

import (
	"context"
	"database/sql"
	"fmt"
	"path/filepath"
	"strings"
	"testing"
)

// Split only these checked-in migrations, accounting for trigger bodies. Each
// boundary is exercised through the same transaction runner used at startup.
func migrationStatementBoundaries(raw string) []string {
	var chunks []string
	var current strings.Builder
	trigger := false
	for _, line := range strings.Split(raw, "\n") {
		current.WriteString(line + "\n")
		clean := strings.TrimSpace(line)
		if strings.HasPrefix(clean, "CREATE TRIGGER ") {
			trigger = true
		}
		if !strings.HasSuffix(clean, ";") {
			continue
		}
		if trigger && clean != "END;" {
			continue
		}
		chunks = append(chunks, current.String())
		current.Reset()
		trigger = false
	}
	return chunks
}
func schemaSnapshot(t *testing.T, db *sql.DB) string {
	t.Helper()
	rows, err := db.Query(`SELECT type,name,COALESCE(sql,'') FROM sqlite_master ORDER BY type,name`)
	if err != nil {
		t.Fatal(err)
	}
	defer rows.Close()
	var b strings.Builder
	for rows.Next() {
		var typ, name, raw string
		if err := rows.Scan(&typ, &name, &raw); err != nil {
			t.Fatal(err)
		}
		fmt.Fprintf(&b, "%s:%s:%s\n", typ, name, raw)
	}
	if err := rows.Err(); err != nil {
		t.Fatal(err)
	}
	return b.String()
}
func TestMigrationRollbackAtEveryDDLAndCopyBoundary(t *testing.T) {
	ctx := context.Background()
	cases := []struct {
		name  string
		list  []migration
		index int
		cache bool
	}{{"receipts", coreMigrations, 6, false}, {"directory", coreMigrations, 7, false}, {"observation", coreMigrations, 8, false}, {"turn-receipt-recovery", coreMigrations, 9, false}, {"account-slot-presence", coreMigrations, 10, false}, {"turn-checkpoints", coreMigrations, 11, false}, {"pending-approvals", coreMigrations, 12, false}, {"session-pinned", coreMigrations, 13, false}, {"cache", cacheMigrations, 1, true}}
	for _, c := range cases {
		t.Run(c.name, func(t *testing.T) {
			raw, err := migrationsFS.ReadFile(c.list[c.index].file)
			if err != nil {
				t.Fatal(err)
			}
			chunks := migrationStatementBoundaries(string(raw))
			if len(chunks) == 0 {
				t.Fatal("no SQL boundaries")
			}
			for boundary := range chunks {
				t.Run(fmt.Sprintf("after-%d", boundary+1), func(t *testing.T) {
					db, err := sql.Open(sqliteDriver, buildSQLiteDSN(filepath.Join(t.TempDir(), "rollback.db"), "_pragma=foreign_keys(ON)"))
					if err != nil {
						t.Fatal(err)
					}
					defer db.Close()
					if err := applyMigrations(ctx, db, c.list[:c.index], c.cache); err != nil {
						t.Fatal(err)
					}
					if c.cache {
						if _, err := db.Exec(`INSERT INTO cached_events(event_id,session_id,seq,kind,payload_json,text_preview,emitted_at,cached_at) VALUES('e','s',1,'assistant_message','{"text":"sentinel"}','sentinel','2026-12-10',1)`); err != nil {
							t.Fatal(err)
						}
					}
					before := schemaSnapshot(t, db)
					injected := strings.Join(chunks[:boundary+1], "\n") + "\nINSERT INTO deliberately_missing_failure_table VALUES (1);\n"
					if err := executeMigrationSQL(ctx, db, c.list[c.index].version, injected); err == nil {
						t.Fatal("fault did not fail")
					}
					if after := schemaSnapshot(t, db); after != before {
						t.Fatal("partial schema survived rollback")
					}
					v, err := schemaVersion(ctx, db)
					if err != nil || v != c.list[c.index-1].version {
						t.Fatalf("version=%d err=%v", v, err)
					}
					var check string
					if err := db.QueryRow(`PRAGMA integrity_check`).Scan(&check); err != nil || check != "ok" {
						t.Fatalf("integrity=%s %v", check, err)
					}
					if c.cache {
						var n int
						if err := db.QueryRow(`SELECT COUNT(*) FROM cached_events_fts WHERE cached_events_fts MATCH 'sentinel'`).Scan(&n); err != nil || n != 1 {
							t.Fatalf("source FTS lost: %d %v", n, err)
						}
					}
					// The original database must remain usable for a later normal startup.
					if err := applyMigrations(ctx, db, c.list, c.cache); err != nil {
						t.Fatalf("retry after rollback: %v", err)
					}
				})
			}
		})
	}
}
