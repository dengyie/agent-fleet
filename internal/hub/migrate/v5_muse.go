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
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"

	"github.com/dengyie/agent-fleet/internal/hub/assistant"
	hubcrypto "github.com/dengyie/agent-fleet/internal/hub/crypto"
	"github.com/dengyie/agent-fleet/internal/hub/muse"
	"github.com/dengyie/agent-fleet/internal/hub/store"
)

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
