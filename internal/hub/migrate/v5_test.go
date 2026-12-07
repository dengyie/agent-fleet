package migrate

import (
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"database/sql"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/http"
	"net/http/cookiejar"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub"
	"github.com/dengyie/agent-fleet/internal/hub/api"
	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	"github.com/dengyie/agent-fleet/internal/hub/auth"
	"github.com/dengyie/agent-fleet/internal/hub/config"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/monitor"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/store"
	"golang.org/x/crypto/pbkdf2"
	"golang.org/x/crypto/scrypt"
)

func encryptFernetForTest(t *testing.T, rawKey []byte, plaintext []byte, ts time.Time) []byte {
	t.Helper()
	if len(rawKey) != 32 {
		t.Fatalf("fernet key must be 32 bytes, got %d", len(rawKey))
	}
	signingKey := rawKey[:16]
	encKey := rawKey[16:]

	iv := make([]byte, aes.BlockSize)
	if _, err := rand.Read(iv); err != nil {
		t.Fatalf("rand iv: %v", err)
	}

	padLen := aes.BlockSize - (len(plaintext) % aes.BlockSize)
	padded := make([]byte, len(plaintext)+padLen)
	copy(padded, plaintext)
	for i := len(plaintext); i < len(padded); i++ {
		padded[i] = byte(padLen)
	}

	block, err := aes.NewCipher(encKey)
	if err != nil {
		t.Fatalf("aes.NewCipher: %v", err)
	}
	ciphertext := make([]byte, len(padded))
	cipher.NewCBCEncrypter(block, iv).CryptBlocks(ciphertext, padded)

	payload := make([]byte, 0, 1+8+len(iv)+len(ciphertext)+sha256.Size)
	payload = append(payload, fernetVersion)
	var tsBuf [8]byte
	binary.BigEndian.PutUint64(tsBuf[:], uint64(ts.Unix()))
	payload = append(payload, tsBuf[:]...)
	payload = append(payload, iv...)
	payload = append(payload, ciphertext...)

	mac := hmac.New(sha256.New, signingKey)
	mac.Write(payload)
	payload = append(payload, mac.Sum(nil)...)

	return []byte(base64.URLEncoding.EncodeToString(payload))
}

func makeTestScryptHash(t *testing.T, password, salt string) string {
	t.Helper()
	dk, err := scrypt.Key([]byte(password), []byte(salt), 32768, 8, 1, 64)
	if err != nil {
		t.Fatalf("scrypt.Key: %v", err)
	}
	return fmt.Sprintf("scrypt:32768:8:1$%s$%s", salt, hex.EncodeToString(dk))
}

func makeTestPBKDF2Hash(t *testing.T, password, salt string) string {
	t.Helper()
	dk := pbkdf2.Key([]byte(password), []byte(salt), 260000, sha256.Size, sha256.New)
	return fmt.Sprintf("pbkdf2:sha256:260000$%s$%s", salt, hex.EncodeToString(dk))
}

func openWritableTestSQLite(t *testing.T, path string) *sql.DB {
	t.Helper()
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		t.Fatalf("mkdir %s: %v", filepath.Dir(path), err)
	}
	db, err := sql.Open("sqlite", "file:"+filepath.ToSlash(path))
	if err != nil {
		t.Fatalf("open sqlite %s: %v", path, err)
	}
	return db
}

func TestRunV5MigrationDryRunLiveIdempotentAndLogin(t *testing.T) {
	v5Dir := t.TempDir()
	dataDir := filepath.Join(t.TempDir(), "v6-data") // deliberately does not exist yet

	// 1. Create v5 accounts.db in repo-root layout var/accounts/accounts.db
	accountsDBPath := filepath.Join(v5Dir, "var", "accounts", "accounts.db")
	accDB := openWritableTestSQLite(t, accountsDBPath)
	_, err := accDB.Exec(`
		CREATE TABLE users (
			id TEXT PRIMARY KEY,
			email TEXT UNIQUE NOT NULL,
			name TEXT NOT NULL,
			password TEXT NOT NULL,
			role TEXT NOT NULL,
			active INTEGER NOT NULL DEFAULT 1,
			created REAL NOT NULL,
			revision INTEGER NOT NULL DEFAULT 0,
			username TEXT
		);
	`)
	if err != nil {
		t.Fatalf("create v5 users table: %v", err)
	}
	alicePass := "alice-v5-scrypt-password!"
	bobPass := "bob-v5-pbkdf2-password!"
	charliePass := "charlie-disabled-password!"
	if _, err := accDB.Exec(
		`INSERT INTO users (id, email, name, password, role, active, created, revision, username) VALUES
		 (?, ?, ?, ?, ?, ?, ?, 0, ?),
		 (?, ?, ?, ?, ?, ?, ?, 0, NULL),
		 (?, ?, ?, ?, ?, ?, ?, 0, ?)`,
		"acct_alice", "alice@example.com", "Alice", makeTestScryptHash(t, alicePass, "alicesalt1234567"), "admin", 1, 1730000000.5, "alice",
		"acct_bob", "bob@example.com", "Bob", makeTestPBKDF2Hash(t, bobPass, "bobsalt123456789"), "user", 1, 1730000100.0,
		"acct_charlie", "charlie@example.com", "Charlie", makeTestScryptHash(t, charliePass, "charliesalt12345"), "user", 0, 1730000200.0, "charlie",
	); err != nil {
		t.Fatalf("insert v5 users: %v", err)
	}
	_ = accDB.Close()

	// 2. Create v5 platform.db + managed model secret + env secret
	managedID := "0123456789abcdef0123456789abcdef"
	secretDir := filepath.Join(v5Dir, "state", "model-secrets")
	if err := os.MkdirAll(secretDir, 0o700); err != nil {
		t.Fatalf("mkdir model-secrets: %v", err)
	}
	if err := os.WriteFile(filepath.Join(secretDir, managedID), []byte("sk-v5-managed-secret-9999\n"), 0o600); err != nil {
		t.Fatalf("write managed secret: %v", err)
	}
	t.Setenv("TEST_V5_ANTHROPIC_KEY", "sk-ant-v5-env-secret-1234")

	platformDBPath := filepath.Join(v5Dir, "var", "platform", "platform.db")
	platDB := openWritableTestSQLite(t, platformDBPath)
	_, err = platDB.Exec(`
		CREATE TABLE model_profiles (
			owner_id TEXT NOT NULL, profile_id TEXT NOT NULL, provider TEXT NOT NULL,
			model TEXT NOT NULL, secret_ref TEXT, capabilities TEXT NOT NULL,
			provider_config TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
			PRIMARY KEY(owner_id, profile_id)
		);
		CREATE TABLE owner_defaults (
			owner_id TEXT PRIMARY KEY, model_profile_id TEXT, workspace_id TEXT, execution_node_id TEXT
		);
		CREATE TABLE workspaces (
			owner_id TEXT NOT NULL, workspace_id TEXT NOT NULL, name TEXT NOT NULL,
			backend TEXT NOT NULL, root_path TEXT NOT NULL, default_node_id TEXT, enabled INTEGER NOT NULL DEFAULT 1,
			PRIMARY KEY(owner_id, workspace_id)
		);
		CREATE TABLE nodes (
			owner_id TEXT NOT NULL, node_id TEXT NOT NULL, label TEXT NOT NULL,
			capabilities TEXT NOT NULL DEFAULT '{}', enabled INTEGER NOT NULL DEFAULT 1,
			last_seen_at REAL, status TEXT NOT NULL DEFAULT 'unknown',
			PRIMARY KEY(owner_id, node_id)
		);
		CREATE TABLE platform_memory_items (
			owner_id TEXT NOT NULL, memory_id TEXT NOT NULL, kind TEXT NOT NULL,
			title TEXT NOT NULL, content TEXT NOT NULL, tags TEXT NOT NULL DEFAULT '[]',
			source TEXT NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
			revision INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL, updated_at REAL NOT NULL,
			PRIMARY KEY(owner_id, memory_id)
		);
		CREATE TABLE platform_schedules (
			owner_id TEXT NOT NULL, schedule_id TEXT NOT NULL, name TEXT NOT NULL,
			action TEXT NOT NULL, target TEXT NOT NULL, interval_s REAL NOT NULL,
			timezone TEXT NOT NULL, missed_policy TEXT NOT NULL, overlap_policy TEXT NOT NULL,
			next_run_at REAL NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
			last_run_at REAL, updated_at REAL NOT NULL,
			PRIMARY KEY(owner_id, schedule_id)
		);
		CREATE TABLE service_definitions (
			owner_id TEXT NOT NULL, service_id TEXT NOT NULL, node_id TEXT NOT NULL,
			name TEXT NOT NULL, adapter TEXT NOT NULL, target_alias TEXT NOT NULL,
			checks TEXT NOT NULL DEFAULT '{}', allowed_actions TEXT NOT NULL DEFAULT '[]',
			enabled INTEGER NOT NULL DEFAULT 1, updated_at REAL NOT NULL,
			PRIMARY KEY(owner_id, service_id)
		);
	`)
	if err != nil {
		t.Fatalf("create v5 platform tables: %v", err)
	}

	if _, err := platDB.Exec(`
		INSERT INTO model_profiles VALUES
		('acct_alice', 'prof-openai', 'openai_compatible', 'gpt-4o', ?, '{}', '{"provider_name":"Primary OpenAI","base_url":"https://api.openai.com/v1/"}', 1),
		('acct_alice', 'prof-claude', 'anthropic', 'claude-3-7-sonnet', 'env://TEST_V5_ANTHROPIC_KEY', '{}', '{"endpoint":"https://api.anthropic.com"}', 1);
		INSERT INTO owner_defaults VALUES ('acct_alice', 'prof-claude', 'ws-main', 'node-a');
		INSERT INTO workspaces VALUES ('acct_alice', 'ws-main', 'Main Repo', 'directory', '/srv/repo', 'node-a', 1);
		INSERT INTO nodes VALUES ('acct_alice', 'node-a', 'GPU Node A', '{"gpu":true}', 1, 1730000000.0, 'online');
		INSERT INTO platform_memory_items VALUES
		('acct_alice', 'mem-1', 'runbook', 'Deploy Procedure', 'Run systemctl restart fleet', '["ops","prod"]', 'manual', 1, 0, 1730000000.0, 1730000050.0);
		INSERT INTO platform_schedules VALUES
		('acct_alice', 'sched-1', 'Nightly Probe', 'http_probe', '{"service_id":"svc-api"}', 300.0, 'UTC', 'skip', 'skip', 1730000300.0, 1, 1730000000.0, 1730000000.0);
		INSERT INTO service_definitions VALUES
		('acct_alice', 'svc-api', 'node-a', 'Fleet API', 'http', 'api-health', '{"http_probe":{"base_url":"https://status.example.com","path":"/healthz"}}', '["inspect"]', 1, 1730000000.0),
		('acct_alice', 'svc-worker', 'node-missing', 'Worker Daemon', 'systemd', 'fleet-worker', '{}', '["inspect","restart"]', 1, 1730000000.0);
	`, "managed://"+managedID); err != nil {
		t.Fatalf("insert v5 platform data: %v", err)
	}
	_ = platDB.Close()

	// Create fleet-gates.conf with Komari settings
	if err := os.WriteFile(filepath.Join(v5Dir, "fleet-gates.conf"), []byte(
		"# v5 gates\nAGENT_FLEET_KOMARI_ENABLED=1\nAGENT_FLEET_KOMARI_BASE_URL=https://komari.example.com/\n",
	), 0o600); err != nil {
		t.Fatalf("write fleet-gates.conf: %v", err)
	}

	// 3. Create v5 muse.db + Fernet credentials.key
	museDir := filepath.Join(v5Dir, "state", "muse")
	if err := os.MkdirAll(museDir, 0o700); err != nil {
		t.Fatalf("mkdir muse dir: %v", err)
	}
	fernetRawKey := make([]byte, 32)
	if _, err := rand.Read(fernetRawKey); err != nil {
		t.Fatalf("rand fernet key: %v", err)
	}
	if err := os.WriteFile(filepath.Join(museDir, "credentials.key"), []byte(base64.URLEncoding.EncodeToString(fernetRawKey)), 0o600); err != nil {
		t.Fatalf("write credentials.key: %v", err)
	}

	museCookiesJSON := `[{"name":"hatch_sess","value":"muse-v5-secret-cookie-token","domain":"muse.ai","expires":-1}]`
	encryptedCookies := encryptFernetForTest(t, fernetRawKey, []byte(museCookiesJSON), time.Now().Add(-48*time.Hour))

	museDB := openWritableTestSQLite(t, filepath.Join(museDir, "muse.db"))
	if _, err := museDB.Exec(`
		CREATE TABLE accounts (
			owner TEXT NOT NULL, account_id TEXT NOT NULL, label TEXT NOT NULL,
			login BLOB NOT NULL, revision INTEGER NOT NULL, settings TEXT NOT NULL,
			settings_revision INTEGER NOT NULL, updated REAL NOT NULL,
			PRIMARY KEY(owner, account_id)
		);
	`); err != nil {
		t.Fatalf("create muse accounts table: %v", err)
	}
	if _, err := museDB.Exec(
		`INSERT INTO accounts VALUES (?, ?, ?, ?, 3, ?, 2, ?)`,
		"acct_alice", "default", "Alice Muse", encryptedCookies, `{"auto_approve_all":true,"auto_approve_sessions":[]}`, 1730000500.0,
	); err != nil {
		t.Fatalf("insert muse account: %v", err)
	}
	_ = museDB.Close()

	// 4. Create dummy transcripts.sqlite to verify skip & reporting
	transcriptsFile := filepath.Join(v5Dir, "transcripts.sqlite")
	if err := os.WriteFile(transcriptsFile, []byte("dummy-sqlite"), 0o644); err != nil {
		t.Fatalf("write dummy transcripts.sqlite: %v", err)
	}

	ctx := context.Background()

	// --- Step 1: Dry Run (must leave zero side effects in dataDir) ---
	dryReport, err := RunV5Migration(ctx, V5Options{
		V5Dir:   v5Dir,
		DataDir: dataDir,
		DryRun:  true,
	})
	if err != nil {
		t.Fatalf("RunV5Migration dry-run: %v", err)
	}
	if !dryReport.DryRun {
		t.Fatalf("expected DryRun=true")
	}
	if _, statErr := os.Stat(dataDir); !os.IsNotExist(statErr) {
		t.Fatalf("dry-run must not create dataDir %q, stat err=%v", dataDir, statErr)
	}
	if dryReport.UsersFound != 3 || dryReport.UsersImported != 0 ||
		dryReport.ModelsFound != 2 || dryReport.ModelsImported != 0 ||
		dryReport.MemoriesFound != 2 || dryReport.MemoriesImported != 0 ||
		dryReport.SchedulesFound != 1 || dryReport.SchedulesImported != 0 ||
		dryReport.ServicesFound != 2 || dryReport.ServicesImported != 0 ||
		dryReport.MuseAccountsFound != 1 || dryReport.MuseAccountsImported != 0 {
		t.Fatalf("unexpected dry-run report counts: %+v", dryReport)
	}
	if dryReport.SkippedTranscriptsPath != transcriptsFile {
		t.Fatalf("expected SkippedTranscriptsPath=%q, got %q", transcriptsFile, dryReport.SkippedTranscriptsPath)
	}

	// --- Step 2: Live Migration ---
	liveReport, err := RunV5Migration(ctx, V5Options{
		V5Dir:   v5Dir,
		DataDir: dataDir,
		DryRun:  false,
	})
	if err != nil {
		t.Fatalf("RunV5Migration live: %v", err)
	}
	if liveReport.DryRun {
		t.Fatalf("expected DryRun=false")
	}
	if liveReport.UsersFound != 3 || liveReport.UsersImported != 3 ||
		liveReport.ModelsFound != 2 || liveReport.ModelsImported != 2 ||
		liveReport.MemoriesFound != 2 || liveReport.MemoriesImported != 2 ||
		liveReport.SchedulesFound != 1 || liveReport.SchedulesImported != 1 ||
		liveReport.ServicesFound != 2 || liveReport.ServicesImported != 2 ||
		liveReport.MuseAccountsFound != 1 || liveReport.MuseAccountsImported != 1 {
		t.Fatalf("unexpected live report counts: %+v", liveReport)
	}
	if liveReport.SkippedTranscriptsPath != transcriptsFile {
		t.Fatalf("expected SkippedTranscriptsPath=%q, got %q", transcriptsFile, liveReport.SkippedTranscriptsPath)
	}

	// Verify migrated v6 store contents
	st, err := store.Open(dataDir)
	if err != nil {
		t.Fatalf("open migrated store: %v", err)
	}
	kr, err := hubcrypto.LoadOrCreateKeyRing(filepath.Join(dataDir, "hub_aead.key"))
	if err != nil {
		t.Fatalf("load keyring: %v", err)
	}

	models, err := assistant.LoadModels(ctx, st, kr)
	if err != nil || len(models) != 2 {
		t.Fatalf("LoadModels expected 2, got %d (%v)", len(models), err)
	}
	modelMap := map[string]assistant.ModelProfile{}
	for _, m := range models {
		modelMap[m.ID] = m
	}
	if m := modelMap["prof-openai"]; m.Provider != "openai" || m.APIKey != "sk-v5-managed-secret-9999" || m.BaseURL != "https://api.openai.com/v1" {
		t.Fatalf("unexpected migrated openai model: %+v", m)
	}
	if m := modelMap["prof-claude"]; m.Provider != "anthropic" || m.APIKey != "sk-ant-v5-env-secret-1234" || !m.IsDefault {
		t.Fatalf("unexpected migrated anthropic model: %+v", m)
	}

	mems, err := st.ListMemories(ctx, "", "", "")
	if err != nil || len(mems) != 2 {
		t.Fatalf("ListMemories expected 2, got %d (%v)", len(mems), err)
	}

	scheds, err := st.ListSchedules(ctx)
	if err != nil || len(scheds) != 1 || scheds[0].CronExpr != "*/5 * * * *" || scheds[0].Action != "node_command" {
		t.Fatalf("unexpected migrated schedules: %+v (%v)", scheds, err)
	}

	svcs, err := st.ListServices(ctx, "")
	if err != nil || len(svcs) != 2 {
		t.Fatalf("ListServices expected 2, got %d (%v)", len(svcs), err)
	}
	var foundAPI, foundWorker bool
	for _, s := range svcs {
		if s.ID == "svc-api" && s.Target == "https://status.example.com/healthz" && s.Kind == "http" {
			foundAPI = true
		}
		if s.ID == "svc-worker" && s.NodeID == "node-missing" && s.Kind == "systemd" {
			foundWorker = true
		}
	}
	if !foundAPI || !foundWorker {
		t.Fatalf("unexpected migrated services: %+v", svcs)
	}

	komariCfg, err := monitor.LoadKomariConfig(ctx, st, kr)
	if err != nil || !komariCfg.Enabled || komariCfg.BaseURL != "https://komari.example.com" {
		t.Fatalf("unexpected migrated komari config: %+v (%v)", komariCfg, err)
	}

	museAccts, err := st.ListMuseAccounts(ctx)
	if err != nil || len(museAccts) != 1 {
		t.Fatalf("ListMuseAccounts expected 1, got %d (%v)", len(museAccts), err)
	}
	plainCreds, err := kr.Decrypt(museAccts[0].CredentialsEnc, museCredentialsAAD)
	if err != nil {
		t.Fatalf("decrypt re-encrypted muse credentials: %v", err)
	}
	var decodedCreds struct {
		Cookie string `json:"cookie"`
	}
	if err := json.Unmarshal(plainCreds, &decodedCreds); err != nil {
		t.Fatalf("unmarshal muse credentials: %v", err)
	}
	if decodedCreds.Cookie != "hatch_sess=muse-v5-secret-cookie-token" {
		t.Fatalf("unexpected decrypted muse cookie: %q", decodedCreds.Cookie)
	}
	var museCfg muse.AccountConfig
	if err := json.Unmarshal(museAccts[0].ConfigJSON, &museCfg); err != nil || !museCfg.AutoApprove {
		t.Fatalf("expected AutoApprove=true in muse ConfigJSON, got %s (%v)", string(museAccts[0].ConfigJSON), err)
	}
	_ = st.Close()

	// --- Step 3: Idempotent Second Run ---
	secondReport, err := RunV5Migration(ctx, V5Options{
		V5Dir:   v5Dir,
		DataDir: dataDir,
		DryRun:  false,
	})
	if err != nil {
		t.Fatalf("RunV5Migration second run: %v", err)
	}
	if secondReport.UsersFound != 3 || secondReport.UsersImported != 0 ||
		secondReport.ModelsFound != 2 || secondReport.ModelsImported != 0 ||
		secondReport.MemoriesFound != 2 || secondReport.MemoriesImported != 0 ||
		secondReport.SchedulesFound != 1 || secondReport.SchedulesImported != 0 ||
		secondReport.ServicesFound != 2 || secondReport.ServicesImported != 0 ||
		secondReport.MuseAccountsFound != 1 || secondReport.MuseAccountsImported != 0 {
		t.Fatalf("expected 0 imported on idempotent second run, got %+v", secondReport)
	}

	// --- Step 4: Login Verification & Automatic Bcrypt Rehash on Migrated Users ---
	cfg := config.Default()
	cfg.DataDir = dataDir
	cfg.WebDir = t.TempDir()
	app, err := hub.NewApp(cfg, api.BuildInfo{Version: "test-v6"}, nil)
	if err != nil {
		t.Fatalf("NewApp on migrated dataDir: %v", err)
	}
	defer app.Close()

	ts := httptest.NewServer(app.Server())
	defer ts.Close()

	jar, _ := cookiejar.New(nil)
	client := &http.Client{Jar: jar, Timeout: 10 * time.Second}

	// Alice logs in with legacy Werkzeug scrypt hash -> succeeds and upgrades to bcrypt.
	loginAs := func(username, password string, wantStatus int) {
		t.Helper()
		body, _ := json.Marshal(map[string]string{"username": username, "password": password})
		resp, err := client.Post(ts.URL+"/api/v1/auth/login", "application/json", bytes.NewReader(body))
		if err != nil {
			t.Fatalf("login %s: %v", username, err)
		}
		_ = resp.Body.Close()
		if resp.StatusCode != wantStatus {
			t.Fatalf("login %s status=%d, want %d", username, resp.StatusCode, wantStatus)
		}
	}

	loginAs("alice", alicePass, http.StatusOK)
	aliceAfter, err := app.Store().GetUserByUsername(ctx, "alice")
	if err != nil {
		t.Fatalf("GetUserByUsername alice: %v", err)
	}
	if auth.NeedsRehash(aliceAfter.PasswordHash) || !strings.HasPrefix(aliceAfter.PasswordHash, "$2") {
		t.Fatalf("expected alice password hash to be rehashed to bcrypt, got %q", aliceAfter.PasswordHash)
	}
	// Second login uses the newly persisted bcrypt hash.
	loginAs("alice", alicePass, http.StatusOK)

	// Bob logs in via email identifier (pbkdf2:sha256) -> succeeds and upgrades to bcrypt.
	loginAs("bob@example.com", bobPass, http.StatusOK)
	bobAfter, err := app.Store().GetUserByUsername(ctx, "bob@example.com")
	if err != nil {
		t.Fatalf("GetUserByUsername bob: %v", err)
	}
	if auth.NeedsRehash(bobAfter.PasswordHash) || !strings.HasPrefix(bobAfter.PasswordHash, "$2") {
		t.Fatalf("expected bob password hash to be rehashed to bcrypt, got %q", bobAfter.PasswordHash)
	}

	// Disabled user Charlie must be rejected.
	loginAs("charlie", charliePass, http.StatusUnauthorized)
}

func TestRunV5MigrationDockerFlatLayoutAndTamperedFernet(t *testing.T) {
	v5Dir := t.TempDir()
	dataDir := t.TempDir()

	// Flat layout (<v5Dir>/muse.db + <v5Dir>/credentials.key + <v5Dir>/var/sessions/transcripts)
	if err := os.MkdirAll(filepath.Join(v5Dir, "var", "sessions", "transcripts"), 0o755); err != nil {
		t.Fatalf("mkdir transcripts: %v", err)
	}

	fernetRawKey := make([]byte, 32)
	if _, err := rand.Read(fernetRawKey); err != nil {
		t.Fatalf("rand key: %v", err)
	}
	if err := os.WriteFile(filepath.Join(v5Dir, "credentials.key"), []byte(base64.URLEncoding.EncodeToString(fernetRawKey)), 0o600); err != nil {
		t.Fatalf("write credentials.key: %v", err)
	}

	validTok := encryptFernetForTest(t, fernetRawKey, []byte("hatch_sess=flat-cookie-123"), time.Now())
	// Tamper the last byte (MAC) of a second token
	tamperedRaw, err := base64.URLEncoding.DecodeString(string(validTok))
	if err != nil {
		t.Fatalf("decode validTok: %v", err)
	}
	tamperedRaw[len(tamperedRaw)-1] ^= 0xff
	tamperedTok := []byte(base64.URLEncoding.EncodeToString(tamperedRaw))

	museDB := openWritableTestSQLite(t, filepath.Join(v5Dir, "muse.db"))
	if _, err := museDB.Exec(`
		CREATE TABLE accounts (
			owner TEXT NOT NULL, account_id TEXT NOT NULL, label TEXT NOT NULL,
			login BLOB NOT NULL, revision INTEGER NOT NULL, settings TEXT NOT NULL,
			settings_revision INTEGER NOT NULL, updated REAL NOT NULL,
			PRIMARY KEY(owner, account_id)
		);
	`); err != nil {
		t.Fatalf("create muse table: %v", err)
	}
	if _, err := museDB.Exec(
		`INSERT INTO accounts VALUES
		 ('u1', 'default', 'Valid Muse', ?, 1, '{}', 1, 1730000000),
		 ('u2', 'default', 'Tampered Muse', ?, 1, '{}', 1, 1730000000)`,
		validTok, tamperedTok,
	); err != nil {
		t.Fatalf("insert muse accounts: %v", err)
	}
	_ = museDB.Close()

	report, err := RunV5Migration(context.Background(), V5Options{
		V5Dir:   v5Dir,
		DataDir: dataDir,
		DryRun:  false,
	})
	if err != nil {
		t.Fatalf("RunV5Migration: %v", err)
	}
	if report.MuseAccountsFound != 2 || report.MuseAccountsImported != 1 {
		t.Fatalf("expected 2 found / 1 imported muse accounts, got %+v", report)
	}
	if report.SkippedTranscriptsPath == "" {
		t.Fatalf("expected SkippedTranscriptsPath to be populated")
	}

	joinedWarnings := strings.Join(report.Warnings, "\n")
	if !strings.Contains(joinedWarnings, "HMAC verification failed") {
		t.Fatalf("expected HMAC failure warning, got: %v", report.Warnings)
	}
}

func TestRunV5MigrationEmptyDirGracefulWarnings(t *testing.T) {
	v5Dir := t.TempDir()
	dataDir := filepath.Join(t.TempDir(), "empty-dry-run")

	report, err := RunV5Migration(context.Background(), V5Options{
		V5Dir:   v5Dir,
		DataDir: dataDir,
		DryRun:  true,
	})
	if err != nil {
		t.Fatalf("RunV5Migration empty dir: %v", err)
	}
	if len(report.Warnings) < 3 {
		t.Fatalf("expected warnings for missing DBs, got %v", report.Warnings)
	}
	if _, err := os.Stat(dataDir); !os.IsNotExist(err) {
		t.Fatalf("dry-run should not touch dataDir")
	}
}
