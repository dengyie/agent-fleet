package migrate

import (
	"bufio"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hmac"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"math"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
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

func migratePlatformMemories(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	existingKeys := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListMemories(ctx, "", "", "")
		if err != nil {
			return fmt.Errorf("list existing v6 memories: %w", err)
		}
		for _, m := range existing {
			existingKeys[memoryKey(m.Scope, m.ScopeID, m.Key)] = true
		}
	}

	foundAnyTable := false

	if has, err := tableExists(ctx, db, "platform_memory_items"); err != nil {
		return fmt.Errorf("inspect platform_memory_items: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateMemoryItemsTable(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if has, err := tableExists(ctx, db, "memories"); err != nil {
		return fmt.Errorf("inspect memories: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateLegacyMemoriesTable(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if has, err := tableExists(ctx, db, "workspaces"); err != nil {
		return fmt.Errorf("inspect workspaces: %w", err)
	} else if has {
		foundAnyTable = true
		if err := migrateWorkspacesAsMemories(ctx, db, st, existingKeys, report); err != nil {
			return err
		}
	}

	if !foundAnyTable {
		report.Warnings = append(report.Warnings, "platform.db missing optional memory/workspace tables")
	}
	return nil
}

func migrateMemoryItemsTable(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "platform_memory_items")
	if err != nil {
		return fmt.Errorf("inspect platform_memory_items columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "memory_id"),
		colOrEmpty(cols, "kind"),
		colOrEmpty(cols, "title"),
		colOrEmpty(cols, "content"),
		colOrDefault(cols, "tags", "'[]'"),
		colOrDefault(cols, "created_at", "0"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM platform_memory_items ORDER BY owner_id, memory_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform_memory_items: %w", err)
	}
	defer rows.Close()

	usedKeys := make(map[string]bool)
	for k, v := range existingKeys {
		usedKeys[k] = v
	}

	for rows.Next() {
		var (
			ownerID, memID, kind, title, content, tagsRaw sql.NullString
			createdAt, updatedAt                          sql.NullFloat64
		)
		if err := rows.Scan(&ownerID, &memID, &kind, &title, &content, &tagsRaw, &createdAt, &updatedAt); err != nil {
			return fmt.Errorf("scan platform_memory_items: %w", err)
		}

		key := firstNonEmpty(title.String, memID.String)
		body := strings.TrimSpace(content.String)
		if key == "" || body == "" {
			continue
		}
		report.MemoriesFound++

		if report.DryRun {
			continue
		}

		mk := memoryKey("global", "", key)
		if existingKeys[mk] {
			continue
		}
		if usedKeys[mk] && strings.TrimSpace(ownerID.String) != "" {
			key = key + " (" + strings.TrimSpace(ownerID.String) + ")"
			mk = memoryKey("global", "", key)
			if existingKeys[mk] || usedKeys[mk] {
				continue
			}
		}
		usedKeys[mk] = true

		tags := parseStringSliceJSON(tagsRaw.String)
		if k := strings.TrimSpace(kind.String); k != "" && !containsString(tags, k) {
			tags = append(tags, k)
		}

		createdTime := unixFloatToTime(createdAt.Float64)
		updatedTime := unixFloatToTime(updatedAt.Float64)
		if updatedAt.Float64 <= 0 {
			updatedTime = createdTime
		}

		_, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:     "global",
			ScopeID:   "",
			Key:       key,
			Content:   body,
			Tags:      tags,
			CreatedAt: createdTime,
			UpdatedAt: updatedTime,
		})
		if err != nil {
			return fmt.Errorf("import memory %q: %w", key, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migrateLegacyMemoriesTable(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "memories")
	if err != nil {
		return fmt.Errorf("inspect memories columns: %w", err)
	}
	if !cols["key"] || !cols["content"] {
		return nil
	}
	tagsCol := "'[]'"
	if cols["tags_json"] {
		tagsCol = "tags_json"
	} else if cols["tags"] {
		tagsCol = "tags"
	}
	query := "SELECT " + strings.Join([]string{
		colOrDefault(cols, "scope", "'global'"),
		colOrEmpty(cols, "scope_id"),
		"key",
		"content",
		tagsCol,
	}, ", ") + " FROM memories ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query memories: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var scope, scopeID, key, content, tagsRaw sql.NullString
		if err := rows.Scan(&scope, &scopeID, &key, &content, &tagsRaw); err != nil {
			return fmt.Errorf("scan memory: %w", err)
		}
		k := strings.TrimSpace(key.String)
		body := strings.TrimSpace(content.String)
		if k == "" || body == "" {
			continue
		}
		sc := strings.TrimSpace(scope.String)
		if sc == "" {
			sc = "global"
		}
		scID := strings.TrimSpace(scopeID.String)
		report.MemoriesFound++

		if report.DryRun {
			continue
		}
		mk := memoryKey(sc, scID, k)
		if existingKeys[mk] {
			continue
		}
		if _, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:   sc,
			ScopeID: scID,
			Key:     k,
			Content: body,
			Tags:    parseStringSliceJSON(tagsRaw.String),
		}); err != nil {
			return fmt.Errorf("import legacy memory %q: %w", k, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migrateWorkspacesAsMemories(ctx context.Context, db *sql.DB, st *store.Store, existingKeys map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "workspaces")
	if err != nil {
		return fmt.Errorf("inspect workspaces columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "workspace_id"),
		colOrEmpty(cols, "name"),
		colOrDefault(cols, "backend", "'directory'"),
		colOrEmpty(cols, "root_path"),
		colOrEmpty(cols, "default_node_id"),
		colOrDefault(cols, "enabled", "1"),
	}, ", ") + " FROM workspaces ORDER BY owner_id, workspace_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query workspaces: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			ownerID, wsID, name, backend, rootPath, defaultNodeID sql.NullString
			enabled                                               sql.NullInt64
		)
		if err := rows.Scan(&ownerID, &wsID, &name, &backend, &rootPath, &defaultNodeID, &enabled); err != nil {
			return fmt.Errorf("scan workspace: %w", err)
		}
		id := strings.TrimSpace(wsID.String)
		wsName := firstNonEmpty(name.String, id)
		if wsName == "" || strings.TrimSpace(rootPath.String) == "" {
			continue
		}
		report.MemoriesFound++

		if report.DryRun {
			continue
		}
		mk := memoryKey("workspace", id, wsName)
		if existingKeys[mk] {
			continue
		}

		isEnabled := !enabled.Valid || enabled.Int64 != 0
		content := fmt.Sprintf("backend=%s root_path=%s default_node_id=%s owner_id=%s enabled=%t",
			strings.TrimSpace(backend.String),
			strings.TrimSpace(rootPath.String),
			strings.TrimSpace(defaultNodeID.String),
			strings.TrimSpace(ownerID.String),
			isEnabled,
		)
		tags := []string{"workspace"}
		if b := strings.TrimSpace(backend.String); b != "" {
			tags = append(tags, b)
		}

		if _, err := st.UpsertMemory(ctx, store.MemoryRecord{
			Scope:   "workspace",
			ScopeID: id,
			Key:     wsName,
			Content: content,
			Tags:    tags,
		}); err != nil {
			return fmt.Errorf("import workspace %q as memory: %w", wsName, err)
		}
		existingKeys[mk] = true
		report.MemoriesImported++
	}
	return rows.Err()
}

func migratePlatformSchedules(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	existingByName := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListSchedules(ctx)
		if err != nil {
			return fmt.Errorf("list existing v6 schedules: %w", err)
		}
		for _, sch := range existing {
			existingByName[sch.Name] = true
		}
	}

	hasPlatformSched, err := tableExists(ctx, db, "platform_schedules")
	if err != nil {
		return fmt.Errorf("inspect platform_schedules: %w", err)
	}
	if hasPlatformSched {
		return migratePlatformSchedulesTable(ctx, db, st, existingByName, report)
	}

	hasLegacySched, err := tableExists(ctx, db, "schedules")
	if err != nil {
		return fmt.Errorf("inspect schedules: %w", err)
	}
	if hasLegacySched {
		return migrateLegacySchedulesTable(ctx, db, st, existingByName, report)
	}

	report.Warnings = append(report.Warnings, "platform.db missing optional schedule tables")
	return nil
}

func migratePlatformSchedulesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "platform_schedules")
	if err != nil {
		return fmt.Errorf("inspect platform_schedules columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner_id"),
		colOrEmpty(cols, "schedule_id"),
		colOrEmpty(cols, "name"),
		colOrEmpty(cols, "action"),
		colOrDefault(cols, "target", "'{}'"),
		colOrDefault(cols, "interval_s", "60"),
		colOrDefault(cols, "enabled", "1"),
		colOrNullFloat(cols, "last_run_at"),
		colOrNullFloat(cols, "next_run_at"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM platform_schedules ORDER BY owner_id, schedule_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform_schedules: %w", err)
	}
	defer rows.Close()

	usedNames := make(map[string]bool)
	for k, v := range existingByName {
		usedNames[k] = v
	}

	for rows.Next() {
		var (
			ownerID, schedID, name, action, targetRaw sql.NullString
			intervalS                                 sql.NullFloat64
			enabled                                   sql.NullInt64
			lastRunAt, nextRunAt                      sql.NullFloat64
			updatedAt                                 sql.NullFloat64
		)
		if err := rows.Scan(&ownerID, &schedID, &name, &action, &targetRaw, &intervalS, &enabled, &lastRunAt, &nextRunAt, &updatedAt); err != nil {
			return fmt.Errorf("scan platform_schedule: %w", err)
		}

		schedName := firstNonEmpty(name.String, schedID.String)
		if schedName == "" {
			continue
		}
		report.SchedulesFound++

		if report.DryRun {
			continue
		}
		if existingByName[schedName] {
			continue
		}
		if usedNames[schedName] && strings.TrimSpace(ownerID.String) != "" {
			schedName = schedName + " (" + strings.TrimSpace(ownerID.String) + ")"
			if existingByName[schedName] || usedNames[schedName] {
				continue
			}
		}
		usedNames[schedName] = true

		cronExpr := intervalToCron(intervalS.Float64)
		parsedCron, err := assistant.ParseCron(cronExpr)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("schedule %q invalid cron %q: %v", schedName, cronExpr, err))
			continue
		}

		v6Action := mapV5ScheduleAction(action.String)
		payloadMap := map[string]any{
			"v5_action": action.String,
		}
		if raw := strings.TrimSpace(targetRaw.String); raw != "" {
			var targetObj any
			if json.Unmarshal([]byte(raw), &targetObj) == nil {
				payloadMap["target"] = targetObj
			}
		}
		payloadBytes, _ := json.Marshal(payloadMap)

		var lastRunPtr *time.Time
		if lastRunAt.Valid && lastRunAt.Float64 > 0 {
			t := unixFloatToTime(lastRunAt.Float64)
			lastRunPtr = &t
		}
		var nextRunPtr *time.Time
		if nextRunAt.Valid && nextRunAt.Float64 > 0 {
			t := unixFloatToTime(nextRunAt.Float64)
			nextRunPtr = &t
		} else if next, err := parsedCron.NextRun(time.Now().UTC()); err == nil {
			nextRunPtr = &next
		}
		updated := unixFloatToTime(updatedAt.Float64)

		if _, err := st.CreateSchedule(ctx, store.ScheduleRecord{
			Name:      schedName,
			CronExpr:  cronExpr,
			Action:    v6Action,
			Payload:   payloadBytes,
			Enabled:   !enabled.Valid || enabled.Int64 != 0,
			LastRunAt: lastRunPtr,
			NextRunAt: nextRunPtr,
			CreatedAt: updated,
			UpdatedAt: updated,
		}); err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import schedule %q: %w", schedName, err)
		}
		existingByName[schedName] = true
		report.SchedulesImported++
	}
	return rows.Err()
}

func migrateLegacySchedulesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "schedules")
	if err != nil {
		return fmt.Errorf("inspect schedules columns: %w", err)
	}
	if !cols["name"] || !cols["cron_expr"] || !cols["action"] {
		return nil
	}
	payloadCol := "'{}'"
	if cols["payload_json"] {
		payloadCol = "payload_json"
	} else if cols["payload"] {
		payloadCol = "payload"
	}
	query := "SELECT " + strings.Join([]string{
		"name",
		"cron_expr",
		"action",
		payloadCol,
		colOrEmpty(cols, "node_id"),
		colOrDefault(cols, "enabled", "1"),
	}, ", ") + " FROM schedules ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query schedules: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			name, cronExpr, action, payload, nodeID sql.NullString
			enabled                                 sql.NullInt64
		)
		if err := rows.Scan(&name, &cronExpr, &action, &payload, &nodeID, &enabled); err != nil {
			return fmt.Errorf("scan schedule: %w", err)
		}
		schedName := strings.TrimSpace(name.String)
		cronStr := strings.TrimSpace(cronExpr.String)
		if schedName == "" || cronStr == "" {
			continue
		}
		report.SchedulesFound++
		if report.DryRun || existingByName[schedName] {
			continue
		}

		parsedCron, err := assistant.ParseCron(cronStr)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("schedule %q invalid cron %q: %v", schedName, cronStr, err))
			continue
		}
		next, _ := parsedCron.NextRun(time.Now().UTC())
		targetNode := strings.TrimSpace(nodeID.String)
		if targetNode != "" {
			if _, err := st.GetNode(ctx, targetNode); err != nil {
				targetNode = ""
			}
		}
		rawPayload := json.RawMessage("{}")
		if strings.TrimSpace(payload.String) != "" && json.Valid([]byte(payload.String)) {
			rawPayload = json.RawMessage(payload.String)
		}
		if _, err := st.CreateSchedule(ctx, store.ScheduleRecord{
			Name:      schedName,
			CronExpr:  cronStr,
			Action:    mapV5ScheduleAction(action.String),
			Payload:   rawPayload,
			NodeID:    targetNode,
			Enabled:   !enabled.Valid || enabled.Int64 != 0,
			NextRunAt: &next,
		}); err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import legacy schedule %q: %w", schedName, err)
		}
		existingByName[schedName] = true
		report.SchedulesImported++
	}
	return rows.Err()
}

func migratePlatformServices(ctx context.Context, db *sql.DB, st *store.Store, report *V5Report) error {
	if !report.DryRun {
		if err := importPlatformNodes(ctx, db, st); err != nil {
			return err
		}
	}

	existingByID := make(map[string]bool)
	existingByNodeName := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListServices(ctx, "")
		if err != nil {
			return fmt.Errorf("list existing v6 services: %w", err)
		}
		for _, svc := range existing {
			existingByID[svc.ID] = true
			existingByNodeName[svc.NodeID+"\x00"+svc.Name] = true
		}
	}

	hasServiceDefs, err := tableExists(ctx, db, "service_definitions")
	if err != nil {
		return fmt.Errorf("inspect service_definitions: %w", err)
	}
	if hasServiceDefs {
		return migrateServiceDefinitionsTable(ctx, db, st, existingByID, existingByNodeName, report)
	}

	hasLegacyServices, err := tableExists(ctx, db, "services")
	if err != nil {
		return fmt.Errorf("inspect services: %w", err)
	}
	if hasLegacyServices {
		return migrateLegacyServicesTable(ctx, db, st, existingByID, existingByNodeName, report)
	}

	report.Warnings = append(report.Warnings, "platform.db missing optional service tables")
	return nil
}

func importPlatformNodes(ctx context.Context, db *sql.DB, st *store.Store) error {
	hasNodes, err := tableExists(ctx, db, "nodes")
	if err != nil || !hasNodes {
		return err
	}
	cols, err := tableColumns(ctx, db, "nodes")
	if err != nil {
		return err
	}
	if !cols["node_id"] {
		return nil
	}
	query := "SELECT " + strings.Join([]string{
		"node_id",
		colOrEmpty(cols, "label"),
		colOrDefault(cols, "status", "'offline'"),
		colOrNullFloat(cols, "last_seen_at"),
	}, ", ") + " FROM nodes ORDER BY node_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query platform.db nodes: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			nodeID, label, status sql.NullString
			lastSeen              sql.NullFloat64
		)
		if err := rows.Scan(&nodeID, &label, &status, &lastSeen); err != nil {
			return fmt.Errorf("scan platform.db node: %w", err)
		}
		nid := strings.TrimSpace(nodeID.String)
		if nid == "" {
			continue
		}
		if _, err := st.GetNode(ctx, nid); err == nil {
			continue
		} else if !errors.Is(err, store.ErrNotFound) {
			return err
		}
		name := firstNonEmpty(label.String, nid)
		if _, err := st.GetNodeByName(ctx, name); err == nil {
			name = nid
		}
		var seenPtr *time.Time
		if lastSeen.Valid && lastSeen.Float64 > 0 {
			t := unixFloatToTime(lastSeen.Float64)
			seenPtr = &t
		}
		nodeStatus := strings.ToLower(strings.TrimSpace(status.String))
		if nodeStatus == "" || nodeStatus == "unknown" {
			nodeStatus = "offline"
		}
		if _, err := st.UpsertNode(ctx, store.NodeRecord{
			ID:         nid,
			Name:       name,
			PublicKey:  placeholderPublicKey,
			Status:     nodeStatus,
			LastSeenAt: seenPtr,
		}); err != nil && !errors.Is(err, store.ErrConflict) {
			return fmt.Errorf("import platform node %q: %w", nid, err)
		}
	}
	return rows.Err()
}

func ensureNodeForService(ctx context.Context, st *store.Store, nodeID string, report *V5Report) (string, error) {
	if _, err := st.GetNode(ctx, nodeID); err == nil {
		return nodeID, nil
	} else if !errors.Is(err, store.ErrNotFound) {
		return "", err
	}
	if existing, err := st.GetNodeByName(ctx, nodeID); err == nil {
		return existing.ID, nil
	} else if !errors.Is(err, store.ErrNotFound) {
		return "", err
	}

	report.Warnings = append(report.Warnings, fmt.Sprintf("created placeholder node %q for migrated service", nodeID))
	created, err := st.UpsertNode(ctx, store.NodeRecord{
		ID:        nodeID,
		Name:      nodeID,
		PublicKey: placeholderPublicKey,
		Status:    "offline",
	})
	if err != nil {
		return "", fmt.Errorf("create placeholder node %q: %w", nodeID, err)
	}
	return created.ID, nil
}

func migrateServiceDefinitionsTable(ctx context.Context, db *sql.DB, st *store.Store, existingByID, existingByNodeName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "service_definitions")
	if err != nil {
		return fmt.Errorf("inspect service_definitions columns: %w", err)
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "service_id"),
		colOrEmpty(cols, "node_id"),
		colOrEmpty(cols, "name"),
		colOrDefault(cols, "adapter", "'http'"),
		colOrEmpty(cols, "target_alias"),
		colOrDefault(cols, "checks", "'{}'"),
		colOrDefault(cols, "allowed_actions", "'[]'"),
		colOrDefault(cols, "updated_at", "0"),
	}, ", ") + " FROM service_definitions ORDER BY owner_id, service_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query service_definitions: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var (
			svcID, nodeID, name, adapter, targetAlias, checksRaw, actionsRaw sql.NullString
			updatedAt                                                        sql.NullFloat64
		)
		if err := rows.Scan(&svcID, &nodeID, &name, &adapter, &targetAlias, &checksRaw, &actionsRaw, &updatedAt); err != nil {
			return fmt.Errorf("scan service_definition: %w", err)
		}

		sid := strings.TrimSpace(svcID.String)
		nid := strings.TrimSpace(nodeID.String)
		svcName := firstNonEmpty(name.String, sid)
		kind := strings.ToLower(strings.TrimSpace(adapter.String))
		if kind == "" {
			kind = "http"
		}

		checksMap := make(map[string]any)
		if raw := strings.TrimSpace(checksRaw.String); raw != "" {
			_ = json.Unmarshal([]byte(raw), &checksMap)
		}
		target := resolveV5ServiceTarget(kind, targetAlias.String, checksMap)
		if nid == "" || svcName == "" || target == "" {
			report.Warnings = append(report.Warnings, fmt.Sprintf("skipped v5 service %q missing node_id, name, or target", sid))
			continue
		}
		report.ServicesFound++

		if report.DryRun {
			continue
		}

		resolvedNodeID, err := ensureNodeForService(ctx, st, nid, report)
		if err != nil {
			return err
		}
		if (sid != "" && existingByID[sid]) || existingByNodeName[resolvedNodeID+"\x00"+svcName] {
			continue
		}

		meta := map[string]any{}
		if kind == "http" && strings.HasPrefix(strings.ToLower(target), "http") {
			meta["external_url"] = target
		} else if kind == "systemd" || kind == "supervisor" || kind == "docker" {
			meta["process_name"] = strings.TrimSpace(targetAlias.String)
		}
		if len(checksMap) > 0 {
			meta["v5_checks"] = checksMap
		}
		if actions := parseStringSliceJSON(actionsRaw.String); len(actions) > 0 {
			meta["v5_allowed_actions"] = actions
		}
		metaBytes, _ := json.Marshal(meta)
		updated := unixFloatToTime(updatedAt.Float64)

		saved, err := st.UpsertService(ctx, store.ServiceRecord{
			ID:        sid,
			NodeID:    resolvedNodeID,
			Name:      svcName,
			Kind:      kind,
			Target:    target,
			Status:    "unknown",
			MetaJSON:  metaBytes,
			CreatedAt: updated,
			UpdatedAt: updated,
		})
		if err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import service %q: %w", svcName, err)
		}
		existingByID[saved.ID] = true
		existingByNodeName[saved.NodeID+"\x00"+saved.Name] = true
		report.ServicesImported++
	}
	return rows.Err()
}

func migrateLegacyServicesTable(ctx context.Context, db *sql.DB, st *store.Store, existingByID, existingByNodeName map[string]bool, report *V5Report) error {
	cols, err := tableColumns(ctx, db, "services")
	if err != nil {
		return fmt.Errorf("inspect services columns: %w", err)
	}
	if !cols["node_id"] || !cols["name"] || !cols["target"] {
		return nil
	}
	metaCol := "'{}'"
	if cols["meta_json"] {
		metaCol = "meta_json"
	} else if cols["meta"] {
		metaCol = "meta"
	}
	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "id"),
		"node_id",
		"name",
		colOrDefault(cols, "kind", "'http'"),
		"target",
		metaCol,
	}, ", ") + " FROM services ORDER BY rowid ASC"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query services: %w", err)
	}
	defer rows.Close()

	for rows.Next() {
		var id, nodeID, name, kind, target, meta sql.NullString
		if err := rows.Scan(&id, &nodeID, &name, &kind, &target, &meta); err != nil {
			return fmt.Errorf("scan service: %w", err)
		}
		sid := strings.TrimSpace(id.String)
		nid := strings.TrimSpace(nodeID.String)
		svcName := strings.TrimSpace(name.String)
		svcTarget := strings.TrimSpace(target.String)
		if nid == "" || svcName == "" || svcTarget == "" {
			continue
		}
		report.ServicesFound++
		if report.DryRun {
			continue
		}
		resolvedNodeID, err := ensureNodeForService(ctx, st, nid, report)
		if err != nil {
			return err
		}
		if (sid != "" && existingByID[sid]) || existingByNodeName[resolvedNodeID+"\x00"+svcName] {
			continue
		}
		metaBytes := json.RawMessage("{}")
		if strings.TrimSpace(meta.String) != "" && json.Valid([]byte(meta.String)) {
			metaBytes = json.RawMessage(meta.String)
		}
		saved, err := st.UpsertService(ctx, store.ServiceRecord{
			ID:       sid,
			NodeID:   resolvedNodeID,
			Name:     svcName,
			Kind:     firstNonEmpty(kind.String, "http"),
			Target:   svcTarget,
			Status:   "unknown",
			MetaJSON: metaBytes,
		})
		if err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import legacy service %q: %w", svcName, err)
		}
		existingByID[saved.ID] = true
		existingByNodeName[saved.NodeID+"\x00"+saved.Name] = true
		report.ServicesImported++
	}
	return rows.Err()
}

func migratePlatformSettings(ctx context.Context, db *sql.DB, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	hasSettings, err := tableExists(ctx, db, "settings")
	if err != nil || !hasSettings {
		return err
	}
	if report.DryRun {
		return nil
	}
	rows, err := db.QueryContext(ctx, `SELECT key, value FROM settings`)
	if err != nil {
		// Different column names in custom settings tables should not abort migration.
		report.Warnings = append(report.Warnings, fmt.Sprintf("skipped platform.db settings table: %v", err))
		return nil
	}
	defer rows.Close()

	kv := make(map[string]string)
	for rows.Next() {
		var k, v sql.NullString
		if scanErr := rows.Scan(&k, &v); scanErr == nil {
			kv[strings.TrimSpace(k.String)] = strings.TrimSpace(v.String)
		}
	}
	if rawKomari, ok := kv[monitor.SettingsKeyKomari]; ok && rawKomari != "" {
		var cfg monitor.KomariConfig
		if json.Unmarshal([]byte(rawKomari), &cfg) == nil {
			existing, err := monitor.LoadKomariConfig(ctx, st, kr)
			if err == nil && !existing.Enabled && existing.BaseURL == "" {
				if saveErr := monitor.SaveKomariConfig(ctx, st, kr, cfg); saveErr != nil {
					return saveErr
				}
			}
		}
	}
	if rawNotif, ok := kv[monitor.SettingsKeyNotifications]; ok && rawNotif != "" {
		var cfg monitor.NotificationSettings
		if json.Unmarshal([]byte(rawNotif), &cfg) == nil {
			existing, err := monitor.LoadNotificationSettings(ctx, st, kr)
			if err == nil && existing.TelegramBotToken == "" && existing.WebhookURL == "" {
				if saveErr := monitor.SaveNotificationSettings(ctx, st, kr, cfg); saveErr != nil {
					return saveErr
				}
			}
		}
	}
	return nil
}

func migrateGateSettings(ctx context.Context, v5Dir string, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	confPath := findFirstFile(v5Dir,
		"fleet-gates.conf",
		filepath.Join("var", "fleet-gates.conf"),
		filepath.Join("data", "fleet-gates.conf"),
		filepath.Join("config", "fleet-gates.conf"),
	)
	if confPath == "" || report.DryRun {
		return nil
	}

	vals, err := parseEnvConfFile(confPath)
	if err != nil {
		report.Warnings = append(report.Warnings, fmt.Sprintf("failed to parse %s: %v", confPath, err))
		return nil
	}

	komariEnabled := vals["AGENT_FLEET_KOMARI_ENABLED"] == "1" || strings.EqualFold(vals["AGENT_FLEET_KOMARI_ENABLED"], "true")
	komariURL := strings.TrimRight(strings.TrimSpace(vals["AGENT_FLEET_KOMARI_BASE_URL"]), "/")
	if komariEnabled || komariURL != "" {
		existing, err := monitor.LoadKomariConfig(ctx, st, kr)
		if err == nil && !existing.Enabled && existing.BaseURL == "" {
			if err := monitor.SaveKomariConfig(ctx, st, kr, monitor.KomariConfig{
				Enabled: komariEnabled,
				BaseURL: komariURL,
			}); err != nil {
				return fmt.Errorf("save migrated komari config: %w", err)
			}
		}
	}
	return nil
}

func migrateMuseDB(ctx context.Context, v5Dir, path string, st *store.Store, kr *hubcrypto.KeyRing, report *V5Report) error {
	db, err := openReadOnlySQLite(path)
	if err != nil {
		return err
	}
	defer db.Close()

	exists, err := tableExists(ctx, db, "accounts")
	if err != nil {
		return fmt.Errorf("inspect muse.db accounts: %w", err)
	}
	if !exists {
		report.Warnings = append(report.Warnings, "muse.db has no accounts table; skipping Muse accounts")
		return nil
	}

	cols, err := tableColumns(ctx, db, "accounts")
	if err != nil {
		return fmt.Errorf("inspect muse.db accounts columns: %w", err)
	}
	if !cols["login"] {
		report.Warnings = append(report.Warnings, "muse.db accounts table missing login column; skipping Muse accounts")
		return nil
	}

	query := "SELECT " + strings.Join([]string{
		colOrEmpty(cols, "owner"),
		colOrDefault(cols, "account_id", "'default'"),
		colOrDefault(cols, "label", "'Muse'"),
		"login",
		colOrDefault(cols, "settings", "'{}'"),
		colOrDefault(cols, "updated", "0"),
	}, ", ") + " FROM accounts ORDER BY owner, account_id"

	rows, err := db.QueryContext(ctx, query)
	if err != nil {
		return fmt.Errorf("query muse.db accounts: %w", err)
	}
	defer rows.Close()

	keyPath := findFirstFile(filepath.Dir(path), "credentials.key")
	if keyPath == "" {
		keyPath = findFirstFile(v5Dir,
			"credentials.key",
			filepath.Join("var", "muse", "credentials.key"),
			filepath.Join("state", "muse", "credentials.key"),
			filepath.Join("var", "credentials.key"),
			filepath.Join("data", "muse", "credentials.key"),
			filepath.Join("data", "credentials.key"),
			filepath.Join("muse", "credentials.key"),
		)
	}

	var fKey *fernetKey
	if keyPath != "" {
		rawKey, readErr := os.ReadFile(keyPath)
		if readErr != nil {
			return fmt.Errorf("read %s: %w", keyPath, readErr)
		}
		parsedKey, parseErr := parseFernetKey(rawKey)
		if parseErr != nil {
			return fmt.Errorf("parse Fernet key %s: %w", keyPath, parseErr)
		}
		fKey = &parsedKey
	}

	existingByName := make(map[string]bool)
	if !report.DryRun {
		existing, err := st.ListMuseAccounts(ctx)
		if err != nil {
			return fmt.Errorf("list existing v6 muse accounts: %w", err)
		}
		for _, a := range existing {
			existingByName[a.Name] = true
		}
	}
	seenV5Names := make(map[string]bool)

	for rows.Next() {
		var (
			owner, accountID, label, settingsRaw sql.NullString
			loginBlob                            []byte
			updated                              sql.NullFloat64
		)
		if err := rows.Scan(&owner, &accountID, &label, &loginBlob, &settingsRaw, &updated); err != nil {
			return fmt.Errorf("scan muse.db account: %w", err)
		}
		report.MuseAccountsFound++

		if fKey == nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("credentials.key not found; cannot decrypt Muse account %q/%q", owner.String, accountID.String))
			continue
		}

		plain, err := decryptFernet(*fKey, loginBlob)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("failed to decrypt Muse account %q/%q: %v", owner.String, accountID.String, err))
			continue
		}

		cookieHeader, err := extractCookieHeader(plain)
		if err != nil {
			report.Warnings = append(report.Warnings, fmt.Sprintf("invalid decrypted Muse cookies for %q/%q: %v", owner.String, accountID.String, err))
			continue
		}

		if report.DryRun {
			continue
		}

		name := firstNonEmpty(label.String, accountID.String, owner.String, "Muse")
		if seenV5Names[name] {
			suffix := strings.TrimSpace(owner.String)
			if aid := strings.TrimSpace(accountID.String); aid != "" {
				if suffix != "" {
					suffix += "/" + aid
				} else {
					suffix = aid
				}
			}
			if suffix != "" {
				name = fmt.Sprintf("%s (%s)", name, suffix)
			}
		}
		seenV5Names[name] = true

		if existingByName[name] {
			continue
		}

		cfg := muse.AccountConfig{
			AutoApprove: parseMuseAutoApprove(settingsRaw.String),
			BaseURL:     muse.DefaultBaseURL,
		}
		cfgBytes, err := json.Marshal(cfg)
		if err != nil {
			return fmt.Errorf("marshal muse config: %w", err)
		}

		credPlain, err := json.Marshal(struct {
			Cookie string `json:"cookie"`
		}{Cookie: cookieHeader})
		if err != nil {
			return fmt.Errorf("marshal muse credentials: %w", err)
		}
		credEnc, err := kr.Encrypt(credPlain, museCredentialsAAD)
		if err != nil {
			return fmt.Errorf("re-encrypt muse credentials: %w", err)
		}

		ts := unixFloatToTime(updated.Float64)
		if _, err := st.UpsertMuseAccount(ctx, store.MuseAccountRecord{
			Name:           name,
			Provider:       "muse",
			CredentialsEnc: credEnc,
			ConfigJSON:     cfgBytes,
			Status:         "active",
			CreatedAt:      ts,
			UpdatedAt:      ts,
		}); err != nil {
			if errors.Is(err, store.ErrConflict) {
				continue
			}
			return fmt.Errorf("import muse account %q: %w", name, err)
		}
		existingByName[name] = true
		report.MuseAccountsImported++
	}
	return rows.Err()
}

// parseFernetKey decodes a 44-char URL-safe base64 Fernet key into 16-byte signing and 16-byte encryption keys.
func parseFernetKey(raw []byte) (fernetKey, error) {
	var out fernetKey
	trimmed := strings.TrimSpace(string(raw))
	if trimmed == "" {
		return out, errors.New("empty fernet key")
	}
	decoded, err := base64.URLEncoding.DecodeString(trimmed)
	if err != nil {
		decoded, err = base64.RawURLEncoding.DecodeString(trimmed)
		if err != nil {
			return out, fmt.Errorf("decode base64 fernet key: %w", err)
		}
	}
	if len(decoded) != 32 {
		return out, fmt.Errorf("expected 32-byte fernet key, got %d bytes", len(decoded))
	}
	copy(out.signingKey[:], decoded[:16])
	copy(out.encKey[:], decoded[16:])
	return out, nil
}

// decryptFernet verifies HMAC-SHA256 and decrypts an AES-128-CBC + PKCS7 Fernet token (version 0x80).
func decryptFernet(key fernetKey, tokenBytes []byte) ([]byte, error) {
	trimmed := strings.TrimSpace(string(tokenBytes))
	if trimmed == "" {
		return nil, errors.New("empty fernet token")
	}

	raw, err := base64.URLEncoding.DecodeString(trimmed)
	if err != nil {
		raw, err = base64.RawURLEncoding.DecodeString(trimmed)
		if err != nil {
			if len(tokenBytes) >= fernetMinTokenLen && tokenBytes[0] == fernetVersion {
				raw = tokenBytes
			} else {
				return nil, fmt.Errorf("decode base64 fernet token: %w", err)
			}
		}
	}

	if len(raw) < fernetMinTokenLen {
		return nil, fmt.Errorf("fernet token too short (%d bytes)", len(raw))
	}
	if raw[0] != fernetVersion {
		return nil, fmt.Errorf("unsupported fernet version 0x%02x", raw[0])
	}

	macOffset := len(raw) - sha256.Size
	signedPart := raw[:macOffset]
	gotMAC := raw[macOffset:]

	mac := hmac.New(sha256.New, key.signingKey[:])
	mac.Write(signedPart)
	expectedMAC := mac.Sum(nil)
	if !hmac.Equal(gotMAC, expectedMAC) {
		return nil, errors.New("fernet HMAC verification failed")
	}

	iv := raw[9 : 9+aes.BlockSize]
	ciphertext := raw[9+aes.BlockSize : macOffset]
	if len(ciphertext) == 0 || len(ciphertext)%aes.BlockSize != 0 {
		return nil, fmt.Errorf("invalid fernet ciphertext length %d", len(ciphertext))
	}

	block, err := aes.NewCipher(key.encKey[:])
	if err != nil {
		return nil, fmt.Errorf("create aes-128 cipher: %w", err)
	}

	plaintext := make([]byte, len(ciphertext))
	cipher.NewCBCDecrypter(block, iv).CryptBlocks(plaintext, ciphertext)
	return pkcs7Unpad(plaintext, aes.BlockSize)
}

func pkcs7Unpad(data []byte, blockSize int) ([]byte, error) {
	if len(data) == 0 || len(data)%blockSize != 0 {
		return nil, errors.New("invalid padded data length")
	}
	padLen := int(data[len(data)-1])
	if padLen == 0 || padLen > blockSize || padLen > len(data) {
		return nil, errors.New("invalid PKCS7 padding length")
	}
	var diff byte
	for i := len(data) - padLen; i < len(data); i++ {
		diff |= data[i] ^ byte(padLen)
	}
	if diff != 0 {
		return nil, errors.New("invalid PKCS7 padding bytes")
	}
	return data[:len(data)-padLen], nil
}

func extractCookieHeader(plain []byte) (string, error) {
	trimmed := strings.TrimSpace(string(plain))
	if trimmed == "" {
		return "", errors.New("empty cookie payload")
	}

	if cookies, err := muse.NormalizeLogin(trimmed); err == nil && len(cookies) > 0 {
		parts := make([]string, 0, len(cookies))
		for _, c := range cookies {
			parts = append(parts, c.Name+"="+c.Value)
		}
		return strings.Join(parts, "; "), nil
	}

	// Fallback for legacy cookie arrays/objects/strings where domain or expiry differs.
	if strings.HasPrefix(trimmed, "[") {
		var items []struct {
			Name  string `json:"name"`
			Value string `json:"value"`
		}
		if err := json.Unmarshal([]byte(trimmed), &items); err != nil {
			return "", err
		}
		return joinCookieItems(items)
	}
	if strings.HasPrefix(trimmed, "{") {
		var obj struct {
			Cookie  string `json:"cookie"`
			Cookies []struct {
				Name  string `json:"name"`
				Value string `json:"value"`
			} `json:"cookies"`
		}
		if err := json.Unmarshal([]byte(trimmed), &obj); err != nil {
			return "", err
		}
		if strings.TrimSpace(obj.Cookie) != "" {
			return strings.TrimSpace(obj.Cookie), nil
		}
		if len(obj.Cookies) > 0 {
			return joinCookieItems(obj.Cookies)
		}
		return "", errors.New("json object contained no cookies")
	}
	if strings.Contains(trimmed, "=") {
		return trimmed, nil
	}
	return "hatch_sess=" + trimmed, nil
}

func joinCookieItems(items []struct {
	Name  string `json:"name"`
	Value string `json:"value"`
}) (string, error) {
	parts := make([]string, 0, len(items))
	for _, it := range items {
		n := strings.TrimSpace(it.Name)
		v := strings.TrimSpace(it.Value)
		if n != "" && v != "" {
			parts = append(parts, n+"="+v)
		}
	}
	if len(parts) == 0 {
		return "", errors.New("no valid cookie pairs found")
	}
	return strings.Join(parts, "; "), nil
}

func parseMuseAutoApprove(raw string) bool {
	if strings.TrimSpace(raw) == "" {
		return false
	}
	var obj struct {
		AutoApproveAll      bool     `json:"auto_approve_all"`
		AutoApproveSessions []string `json:"auto_approve_sessions"`
	}
	if err := json.Unmarshal([]byte(raw), &obj); err != nil {
		return false
	}
	return obj.AutoApproveAll || len(obj.AutoApproveSessions) > 0
}

func colOrEmpty(cols map[string]bool, name string) string {
	if cols[strings.ToLower(name)] {
		return name
	}
	return "'' AS " + name
}

func colOrDefault(cols map[string]bool, name, defExpr string) string {
	if cols[strings.ToLower(name)] {
		return name
	}
	return defExpr + " AS " + name
}

func colOrNullFloat(cols map[string]bool, name string) string {
	if cols[strings.ToLower(name)] {
		return name
	}
	return "NULL AS " + name
}

func firstNonEmpty(vals ...string) string {
	for _, v := range vals {
		if s := strings.TrimSpace(v); s != "" {
			return s
		}
	}
	return ""
}

func unixFloatToTime(sec float64) time.Time {
	if sec <= 0 || math.IsNaN(sec) || math.IsInf(sec, 0) {
		return time.Now().UTC()
	}
	whole := int64(sec)
	fracNano := int64((sec - float64(whole)) * 1e9)
	return time.Unix(whole, fracNano).UTC()
}

func normalizeModelProvider(raw string) string {
	p := strings.ToLower(strings.TrimSpace(raw))
	switch p {
	case "", "openai_compatible", "openai-compatible", "openai", "responses":
		return assistant.ProviderOpenAI
	case "anthropic", "claude":
		return assistant.ProviderAnthropic
	default:
		return p
	}
}

func extractModelBaseURL(cfg map[string]any, provider string) string {
	for _, key := range []string{"base_url", "endpoint"} {
		if v, ok := cfg[key].(string); ok && strings.TrimSpace(v) != "" {
			return strings.TrimRight(strings.TrimSpace(v), "/")
		}
	}
	if ae, ok := cfg["agent_endpoints"].(map[string]any); ok {
		if provider == assistant.ProviderAnthropic {
			if v, ok := ae["anthropic"].(string); ok && strings.TrimSpace(v) != "" {
				return strings.TrimRight(strings.TrimSpace(v), "/")
			}
		}
		if v, ok := ae["responses"].(string); ok && strings.TrimSpace(v) != "" {
			return strings.TrimRight(strings.TrimSpace(v), "/")
		}
	}
	return ""
}

func resolveV5SecretRef(ref string, secretDirs []string) (string, string) {
	ref = strings.TrimSpace(ref)
	if ref == "" {
		return "", ""
	}
	if strings.HasPrefix(ref, "managed://") {
		id := strings.TrimPrefix(ref, "managed://")
		if id == "" || strings.ContainsAny(id, `/\`) || strings.Contains(id, "..") {
			return "", "invalid managed secret reference"
		}
		for _, dir := range secretDirs {
			raw, err := os.ReadFile(filepath.Join(dir, id))
			if err == nil {
				return strings.TrimSpace(string(raw)), ""
			}
		}
		return "", fmt.Sprintf("managed secret %q not found on disk; imported with empty api_key", id)
	}
	if strings.HasPrefix(ref, "env://") {
		envName := strings.TrimPrefix(ref, "env://")
		if val := strings.TrimSpace(os.Getenv(envName)); val != "" {
			return val, ""
		}
		return "", fmt.Sprintf("environment secret %s not set; imported with empty api_key", envName)
	}
	return "", fmt.Sprintf("unrecognized secret_ref scheme %q; imported with empty api_key", ref)
}

func findExistingDirs(base string, candidates ...string) []string {
	var dirs []string
	for _, rel := range candidates {
		p := filepath.Join(base, rel)
		if info, err := os.Stat(p); err == nil && info.IsDir() {
			dirs = append(dirs, p)
		}
	}
	return dirs
}

func memoryKey(scope, scopeID, key string) string {
	return scope + "\x00" + scopeID + "\x00" + key
}

func parseStringSliceJSON(raw string) []string {
	raw = strings.TrimSpace(raw)
	if raw == "" {
		return nil
	}
	var out []string
	if err := json.Unmarshal([]byte(raw), &out); err != nil {
		return nil
	}
	return out
}

func containsString(list []string, target string) bool {
	for _, item := range list {
		if item == target {
			return true
		}
	}
	return false
}

func intervalToCron(intervalS float64) string {
	if intervalS <= 0 || math.IsNaN(intervalS) || math.IsInf(intervalS, 0) {
		return "* * * * *"
	}
	mins := int(math.Round(intervalS / 60.0))
	if mins <= 1 {
		return "* * * * *"
	}
	if mins < 60 {
		return fmt.Sprintf("*/%d * * * *", mins)
	}
	hours := int(math.Round(float64(mins) / 60.0))
	if hours <= 1 {
		return "0 * * * *"
	}
	if hours < 24 {
		return fmt.Sprintf("0 */%d * * *", hours)
	}
	days := int(math.Round(float64(hours) / 24.0))
	if days <= 1 {
		return "0 0 * * *"
	}
	if days > 28 {
		days = 28
	}
	return fmt.Sprintf("0 0 */%d * *", days)
}

func mapV5ScheduleAction(raw string) string {
	switch strings.ToLower(strings.TrimSpace(raw)) {
	case "assistant_prompt", "workflow", "node_command":
		return strings.ToLower(strings.TrimSpace(raw))
	default:
		return "node_command"
	}
}

func resolveV5ServiceTarget(kind, targetAlias string, checks map[string]any) string {
	alias := strings.TrimSpace(targetAlias)
	if kind == "http" {
		if hp, ok := checks["http_probe"].(map[string]any); ok {
			baseURL, _ := hp["base_url"].(string)
			path, _ := hp["path"].(string)
			baseURL = strings.TrimRight(strings.TrimSpace(baseURL), "/")
			if baseURL != "" {
				if path == "" {
					path = "/"
				} else if !strings.HasPrefix(path, "/") {
					path = "/" + path
				}
				return baseURL + path
			}
		}
	}
	return alias
}

func parseEnvConfFile(path string) (map[string]string, error) {
	f, err := os.Open(path)
	if err != nil {
		return nil, err
	}
	defer f.Close()

	out := make(map[string]string)
	scanner := bufio.NewScanner(f)
	for scanner.Scan() {
		line := strings.TrimSpace(scanner.Text())
		if line == "" || strings.HasPrefix(line, "#") || strings.HasPrefix(line, ";") {
			continue
		}
		k, v, ok := strings.Cut(line, "=")
		if !ok {
			continue
		}
		key := strings.TrimSpace(k)
		if _, exists := out[key]; !exists {
			out[key] = strings.TrimSpace(v)
		}
	}
	return out, scanner.Err()
}

// FormatV5Report returns a human-readable summary of a V5Report.
func FormatV5Report(r V5Report) string {
	var sb strings.Builder
	mode := "LIVE"
	if r.DryRun {
		mode = "DRY-RUN"
	}
	fmt.Fprintf(&sb, "v5 migration (%s):\n", mode)
	fmt.Fprintf(&sb, "  users:         %d imported / %d found\n", r.UsersImported, r.UsersFound)
	fmt.Fprintf(&sb, "  models:        %d imported / %d found\n", r.ModelsImported, r.ModelsFound)
	fmt.Fprintf(&sb, "  memories:      %d imported / %d found\n", r.MemoriesImported, r.MemoriesFound)
	fmt.Fprintf(&sb, "  schedules:     %d imported / %d found\n", r.SchedulesImported, r.SchedulesFound)
	fmt.Fprintf(&sb, "  services:      %d imported / %d found\n", r.ServicesImported, r.ServicesFound)
	fmt.Fprintf(&sb, "  muse_accounts: %d imported / %d found\n", r.MuseAccountsImported, r.MuseAccountsFound)
	if r.SkippedTranscriptsPath != "" {
		fmt.Fprintf(&sb, "  skipped_transcripts: %s\n", r.SkippedTranscriptsPath)
	}
	if len(r.Warnings) > 0 {
		sb.WriteString("  warnings:\n")
		for _, w := range r.Warnings {
			fmt.Fprintf(&sb, "    - %s\n", w)
		}
	}
	return sb.String()
}

// ParseFernetTimestamp extracts the 64-bit big-endian timestamp from a Fernet token (for diagnostics/tests).
func ParseFernetTimestamp(tokenBytes []byte) (time.Time, error) {
	trimmed := strings.TrimSpace(string(tokenBytes))
	raw, err := base64.URLEncoding.DecodeString(trimmed)
	if err != nil {
		raw, err = base64.RawURLEncoding.DecodeString(trimmed)
		if err != nil {
			return time.Time{}, err
		}
	}
	if len(raw) < fernetMinTokenLen || raw[0] != fernetVersion {
		return time.Time{}, errors.New("invalid fernet token")
	}
	var ts uint64
	for i := 1; i < 9; i++ {
		ts = (ts << 8) | uint64(raw[i])
	}
	if ts > math.MaxInt64 {
		return time.Time{}, strconv.ErrRange
	}
	return time.Unix(int64(ts), 0).UTC(), nil
}
