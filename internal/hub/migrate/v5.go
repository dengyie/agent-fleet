package migrate

import (
	"context"
	"crypto/aes"
	"crypto/sha256"
	"database/sql"
	"encoding/json"
	"errors"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"strings"

	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	_ "modernc.org/sqlite"
)

const (
	fernetVersion        = 0x80
	fernetMinTokenLen    = 1 + 8 + aes.BlockSize + aes.BlockSize + sha256.Size // 73 bytes
	museCredentialsAAD   = "muse_account_credentials_v1"
	placeholderPublicKey = "migrated-v5-placeholder"
)

// V5Options configures a v5-to-v6 migration run.
type V5Options struct {
	V5Dir   string
	DataDir string
	DryRun  bool
}

// V5Report summarizes discovered and imported entities from a v5 deployment.
type V5Report struct {
	UsersFound             int      `json:"users_found"`
	UsersImported          int      `json:"users_imported"`
	ModelsFound            int      `json:"models_found"`
	ModelsImported         int      `json:"models_imported"`
	MemoriesFound          int      `json:"memories_found"`
	MemoriesImported       int      `json:"memories_imported"`
	SchedulesFound         int      `json:"schedules_found"`
	SchedulesImported      int      `json:"schedules_imported"`
	ServicesFound          int      `json:"services_found"`
	ServicesImported       int      `json:"services_imported"`
	MuseAccountsFound      int      `json:"muse_accounts_found"`
	MuseAccountsImported   int      `json:"muse_accounts_imported"`
	SkippedTranscriptsPath string   `json:"skipped_transcripts_path,omitempty"`
	Warnings               []string `json:"warnings,omitempty"`
	DryRun                 bool     `json:"dry_run"`
}

type fernetKey struct {
	signingKey [16]byte
	encKey     [16]byte
}

// RunV5Migration discovers v5 SQLite databases under opts.V5Dir (opened strictly read-only)
// and imports accounts, platform configs/memories/schedules/services, and Fernet-encrypted
// Muse credentials into the v6 store in opts.DataDir.
func RunV5Migration(ctx context.Context, opts V5Options) (V5Report, error) {
	report := V5Report{DryRun: opts.DryRun}

	v5Dir := strings.TrimSpace(opts.V5Dir)
	if v5Dir == "" {
		return report, errors.New("v5_dir must not be empty")
	}
	info, err := os.Stat(v5Dir)
	if err != nil {
		return report, fmt.Errorf("stat v5_dir %q: %w", v5Dir, err)
	}
	if !info.IsDir() {
		return report, fmt.Errorf("v5_dir %q is not a directory", v5Dir)
	}

	dataDir := strings.TrimSpace(opts.DataDir)
	if !opts.DryRun && dataDir == "" {
		return report, errors.New("data_dir must not be empty")
	}

	var (
		st *store.Store
		kr *hubcrypto.KeyRing
	)
	if !opts.DryRun {
		if err := os.MkdirAll(dataDir, 0o750); err != nil {
			return report, fmt.Errorf("create data_dir: %w", err)
		}
		st, err = store.Open(dataDir)
		if err != nil {
			return report, fmt.Errorf("open v6 store: %w", err)
		}
		defer st.Close()

		kr, err = hubcrypto.LoadOrCreateKeyRing(filepath.Join(dataDir, "hub_aead.key"))
		if err != nil {
			return report, fmt.Errorf("load or create v6 keyring: %w", err)
		}
	}

	if transcriptsPath := findFirstExisting(v5Dir,
		"transcripts.sqlite",
		filepath.Join("var", "sessions", "transcripts"),
		filepath.Join("var", "sessions", "transcripts.sqlite"),
		filepath.Join("data", "sessions", "transcripts"),
		filepath.Join("data", "sessions", "transcripts.sqlite"),
		filepath.Join("data", "transcripts.sqlite"),
		filepath.Join("var", "transcripts.sqlite"),
		filepath.Join("sessions", "transcripts"),
		"transcripts",
	); transcriptsPath != "" {
		report.SkippedTranscriptsPath = transcriptsPath
		report.Warnings = append(report.Warnings, fmt.Sprintf("skipped legacy transcripts at %s (v6 uses disposable transcript_cache.db)", transcriptsPath))
	}

	accountsPath := findFirstFile(v5Dir,
		"accounts.db",
		filepath.Join("var", "accounts", "accounts.db"),
		filepath.Join("var", "accounts.db"),
		filepath.Join("data", "accounts", "accounts.db"),
		filepath.Join("data", "accounts.db"),
		filepath.Join("accounts", "accounts.db"),
		filepath.Join("state", "accounts", "accounts.db"),
	)
	if accountsPath == "" {
		report.Warnings = append(report.Warnings, "accounts.db not found; skipping users migration")
	} else if err := migrateAccountsDB(ctx, accountsPath, st, &report); err != nil {
		return report, err
	}

	platformPath := findFirstFile(v5Dir,
		"platform.db",
		filepath.Join("var", "platform", "platform.db"),
		filepath.Join("var", "platform.db"),
		filepath.Join("data", "platform", "platform.db"),
		filepath.Join("data", "platform.db"),
		filepath.Join("platform", "platform.db"),
		filepath.Join("state", "platform", "platform.db"),
	)
	if platformPath == "" {
		report.Warnings = append(report.Warnings, "platform.db not found; skipping models, memories, schedules, and services migration")
	} else if err := migratePlatformDB(ctx, v5Dir, platformPath, st, kr, &report); err != nil {
		return report, err
	}

	if err := migrateGateSettings(ctx, v5Dir, st, kr, &report); err != nil {
		return report, err
	}

	musePath := findFirstFile(v5Dir,
		"muse.db",
		filepath.Join("var", "muse", "muse.db"),
		filepath.Join("state", "muse", "muse.db"),
		filepath.Join("var", "muse.db"),
		filepath.Join("data", "muse", "muse.db"),
		filepath.Join("data", "muse.db"),
		filepath.Join("muse", "muse.db"),
	)
	if musePath == "" {
		report.Warnings = append(report.Warnings, "muse.db not found; skipping Muse accounts migration")
	} else if err := migrateMuseDB(ctx, v5Dir, musePath, st, kr, &report); err != nil {
		return report, err
	}

	return report, nil
}

func findFirstFile(base string, candidates ...string) string {
	for _, rel := range candidates {
		p := filepath.Join(base, rel)
		info, err := os.Stat(p)
		if err == nil && !info.IsDir() {
			return p
		}
	}
	return ""
}

func findFirstExisting(base string, candidates ...string) string {
	for _, rel := range candidates {
		p := filepath.Join(base, rel)
		if _, err := os.Stat(p); err == nil {
			return p
		}
	}
	return ""
}

func openReadOnlySQLite(path string) (*sql.DB, error) {
	const rawQuery = "mode=ro&_pragma=busy_timeout(2000)&_pragma=immutable=0"
	slashPath := filepath.ToSlash(path)
	dsn := "file:" + slashPath + "?" + rawQuery
	if strings.HasPrefix(slashPath, "/") {
		dsn = (&url.URL{
			Scheme:   "file",
			Path:     slashPath,
			RawQuery: rawQuery,
		}).String()
	}
	db, err := sql.Open("sqlite", dsn)
	if err != nil {
		return nil, fmt.Errorf("open read-only sqlite %s: %w", path, err)
	}
	if _, err := db.Exec("PRAGMA query_only = ON"); err != nil {
		_ = db.Close()
		return nil, fmt.Errorf("enable query_only on %s: %w", path, err)
	}
	return db, nil
}

func tableExists(ctx context.Context, db *sql.DB, name string) (bool, error) {
	var found string
	err := db.QueryRowContext(ctx,
		`SELECT name FROM sqlite_master WHERE type='table' AND name = ?`, name,
	).Scan(&found)
	if errors.Is(err, sql.ErrNoRows) {
		return false, nil
	}
	if err != nil {
		return false, err
	}
	return found == name, nil
}

func tableColumns(ctx context.Context, db *sql.DB, table string) (map[string]bool, error) {
	rows, err := db.QueryContext(ctx, fmt.Sprintf("PRAGMA table_info(%s)", quoteIdent(table)))
	if err != nil {
		return nil, err
	}
	defer rows.Close()

	cols := make(map[string]bool)
	for rows.Next() {
		var (
			cid        int
			name, typ  string
			notNull    int
			dfltValue  sql.NullString
			primaryKey int
		)
		if err := rows.Scan(&cid, &name, &typ, &notNull, &dfltValue, &primaryKey); err != nil {
			return nil, err
		}
		cols[strings.ToLower(name)] = true
	}
	return cols, rows.Err()
}

func quoteIdent(ident string) string {
	return `"` + strings.ReplaceAll(ident, `"`, `""`) + `"`
}

func migrateAccountsDB(ctx context.Context, path string, st *store.Store, report *V5Report) error {
	db, err := openReadOnlySQLite(path)
	if err != nil {
		return err
	}
	defer db.Close()

	exists, err := tableExists(ctx, db, "users")
	if err != nil {
		return fmt.Errorf("inspect accounts.db: %w", err)
	}
	if !exists {
		report.Warnings = append(report.Warnings, "accounts.db has no users table; skipping users")
		return nil
	}

	cols, err := tableColumns(ctx, db, "users")
	if err != nil {
		return fmt.Errorf("inspect accounts.db users columns: %w", err)
	}
	if !cols["password"] {
		report.Warnings = append(report.Warnings, "accounts.db users table missing password column; skipping users")
		return nil
	}

	selectCols := []string{
		colOrEmpty(cols, "id"),
		colOrEmpty(cols, "email"),
		colOrEmpty(cols, "name"),
		colOrEmpty(cols, "username"),
		"password",
		colOrDefault(cols, "role", "'user'"),
		colOrDefault(cols, "active", "1"),
		colOrDefault(cols, "created", "0"),
	}
	query := "SELECT " + strings.Join(selectCols, ", ") + " FROM users ORDER BY rowid ASC"
	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query accounts.db users: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			id, email, name, username sql.NullString
			password, role            sql.NullString
			active                    sql.NullInt64
			created                   sql.NullFloat64
		)
		if err := rows.Scan(&id, &email, &name, &username, &password, &role, &active, &created); err != nil {
			return fmt.Errorf("scan accounts.db user: %w", err)
		}

		uname := firstNonEmpty(username.String, email.String, name.String, id.String)
		pwHash := strings.TrimSpace(password.String)
		if uname == "" || pwHash == "" {
			report.Warnings = append(report.Warnings, fmt.Sprintf("skipped v5 user %q with empty username or password hash", id.String))
			continue
		}
		report.UsersFound++

		if report.DryRun {
			continue
		}

		if _, err := st.GetUserByUsername(ctx, uname); err == nil {
			continue
		} else if !errors.Is(err, store.ErrNotFound) {
			return fmt.Errorf("check existing user %q: %w", uname, err)
		}

		userID := strings.TrimSpace(id.String)
		if userID != "" {
			if _, err := st.GetUserByID(ctx, userID); err == nil {
				userID = ""
			} else if !errors.Is(err, store.ErrNotFound) {
				return fmt.Errorf("check existing user id %q: %w", userID, err)
			}
		}

		createdAt := unixFloatToTime(created.Float64)
		userRole := strings.ToLower(strings.TrimSpace(role.String))
		if userRole != "admin" && userRole != "user" {
			userRole = "user"
		}
		isActive := !active.Valid || active.Int64 != 0

		_, err := st.CreateUser(ctx, store.User{
			ID:           userID,
			Username:     uname,
			PasswordHash: pwHash,
			Role:         userRole,
			Disabled:     !isActive,
			CreatedAt:    createdAt,
			UpdatedAt:    createdAt,
		})
		if err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import user %q: %w", uname, err)
		}
		report.UsersImported++
	}
	return rows.Err()
}

func migratePlatformDB(ctx context.Context, v5Dir, path string, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	db, err := openReadOnlySQLite(path)
	if err != nil {
		return err
	}
	defer db.Close()

	if err := migratePlatformModels(ctx, v5Dir, filepath.Dir(path), db, st, kr, report); err != nil {
		return err
	}
	if err := migratePlatformMemories(ctx, db, st, report); err != nil {
		return err
	}
	if err := migratePlatformSchedules(ctx, db, st, report); err != nil {
		return err
	}
	if err := migratePlatformServices(ctx, db, st, report); err != nil {
		return err
	}
	if err := migratePlatformSettings(ctx, db, st, kr, report); err != nil {
		return err
	}
	return nil
}

func migratePlatformModels(ctx context.Context, v5Dir, platformDir string, db *sql.DB, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	hasProfiles, err := tableExists(ctx, db, "model_profiles")
	if err != nil {
		return fmt.Errorf("inspect platform.db model_profiles: %w", err)
	}
	if !hasProfiles {
		report.Warnings = append(report.Warnings, "platform.db missing optional table model_profiles")
		return nil
	}

	defaultProfileIDs := make(map[string]bool)
	if hasDefaults, err := tableExists(ctx, db, "owner_defaults"); err == nil && hasDefaults {
		dRows, err := db.QueryContext(ctx, `SELECT model_profile_id FROM owner_defaults WHERE model_profile_id IS NOT NULL`)
		if err == nil {
			for dRows.Next() {
				var pid string
				if scanErr := dRows.Scan(&pid); scanErr == nil && strings.TrimSpace(pid) != "" {
					defaultProfileIDs[strings.TrimSpace(pid)] = true
				}
			}
			_ = dRows.Close()
		}
	}

	cols, err := tableColumns(ctx, db, "model_profiles")
	if err != nil {
		return fmt.Errorf("inspect model_profiles columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "profile_id"),
		colOrEmpty(cols, "provider"),
		colOrEmpty(cols, "model"),
		colOrEmpty(cols, "secret_ref"),
		colOrDefault(cols, "provider_config", "'{}'"),
		colOrDefault(cols, "enabled", "1"),
	}, ", ") + " FROM model_profiles ORDER BY owner_id, profile_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query model_profiles: %w", err)
	}
	defer rows.Close()

	secretDirs := findExistingDirs(v5Dir,
		filepath.Join("state", "model-secrets"),
		filepath.Join("var", "model-secrets"),
		filepath.Join("var", "platform", "model-secrets"),
		filepath.Join("data", "model-secrets"),
		"model-secrets",
	)
	if platformDir != "" {
		candidate := filepath.Join(platformDir, "model-secrets")
		if info, statErr := os.Stat(candidate); statErr == nil && info.IsDir() {
			secretDirs = append(secretDirs, candidate)
		}
	}

	var parsedModels []assistant.ModelProfile
	seenIDs := make(map[string]bool)

	for rows.Next() {
		var (
			ownerID, profileID, provider, model, secretRef, providerCfg sql.NullString
			enabled                                                     sql.NullInt64
		)
		if err := rows.Scan(&ownerID, &profileID, &provider, &model, &secretRef, &providerCfg, &enabled); err != nil {
			return fmt.Errorf("scan model_profile: %w", err)
		}

		pid := strings.TrimSpace(profileID.String)
		modelName := strings.TrimSpace(model.String)
		if pid == "" || modelName == "" {
			report.Warnings = append(report.Warnings, "skipped v5 model_profile with empty profile_id or model")
			continue
		}
		report.ModelsFound++

		id := pid
		if seenIDs[id] && strings.TrimSpace(ownerID.String) != "" {
			id = strings.TrimSpace(ownerID.String) + ":" + pid
		}
		seenIDs[id] = true

		cfgMap := make(map[string]any)
		if raw := strings.TrimSpace(providerCfg.String); raw != "" {
			_ = json.Unmarshal([]byte(raw), &cfgMap)
		}

		v6Provider := normalizeModelProvider(provider.String)
		baseURL := extractModelBaseURL(cfgMap, v6Provider)
		displayName := pid
		if pn, ok := cfgMap["provider_name"].(string); ok && strings.TrimSpace(pn) != "" {
			displayName = strings.TrimSpace(pn)
		}

		apiKey, warn := resolveV5SecretRef(secretRef.String, secretDirs)
		if warn != "" {
			report.Warnings = append(report.Warnings, fmt.Sprintf("model %q: %s", id, warn))
		}

		isEnabled := !enabled.Valid || enabled.Int64 != 0
		isDefault := isEnabled && defaultProfileIDs[pid]

		parsedModels = append(parsedModels, assistant.ModelProfile{
			ID:        id,
			Name:      displayName,
			Provider:  v6Provider,
			BaseURL:   baseURL,
			APIKey:    apiKey,
			Model:     modelName,
			IsDefault: isDefault,
		})
	}
	if err := rows.Err(); err != nil {
		return err
	}

	if report.DryRun || len(parsedModels) == 0 {
		return nil
	}

	existing, err := assistant.LoadModels(ctx, st, kr)
	if err != nil {
		return fmt.Errorf("load existing v6 models: %w", err)
	}
	existingByID := make(map[string]bool, len(existing))
	hasDefault := false
	for _, m := range existing {
		existingByID[m.ID] = true
		if m.IsDefault {
			hasDefault = true
		}
	}

	var added []assistant.ModelProfile
	for _, m := range parsedModels {
		if existingByID[m.ID] {
			continue
		}
		existingByID[m.ID] = true
		if m.IsDefault {
			if hasDefault {
				m.IsDefault = false
			} else {
				hasDefault = true
			}
		}
		added = append(added, m)
	}
	if len(added) == 0 {
		return nil
	}
	if !hasDefault {
		added[0].IsDefault = true
	}

	merged := append(existing, added...)
	if err := assistant.SaveModels(ctx, st, kr, merged); err != nil {
		return fmt.Errorf("save migrated models: %w", err)
	}
	report.ModelsImported += len(added)
	return nil
}
