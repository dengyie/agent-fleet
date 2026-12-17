package agents

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"math/rand/v2"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"sort"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	agyQuotaCacheFileName         = "quota-cache.json"
	agyQuotaProbeTimeout          = 30 * time.Second // Matches t3code antigravityUsageLimits.ts (30s for Windows unpack).
	agyModelsPrefix               = "Models within this group:"
	defaultAGYQuotaProbeJitterSec = 12
	maxAGYQuotaProbeJitterSec     = 120
)

var (
	agyQuotaCacheMu            sync.Mutex
	agyQuotaProbeJitterMu      sync.Mutex
	agyQuotaProbeJitterSeconds = defaultAGYQuotaProbeJitterSec
	agyQuotaProbeJitterFn      = sleepAGYQuotaProbeJitter
	agyProbeSlotQuotaFn        = ProbeAGYSlotQuota
	agyQuotaNowFn              = time.Now
)

// SetAGYQuotaProbeJitterSeconds configures the default inter-slot jitter upper bound in seconds
// used by RefreshAGYQuota (0 disables jitter, <0 restores default 12s, clamped to [0, 120]).
func SetAGYQuotaProbeJitterSeconds(n int) {
	if n < 0 {
		n = defaultAGYQuotaProbeJitterSec
	} else if n > maxAGYQuotaProbeJitterSec {
		n = maxAGYQuotaProbeJitterSec
	}
	agyQuotaProbeJitterMu.Lock()
	agyQuotaProbeJitterSeconds = n
	agyQuotaProbeJitterMu.Unlock()
}

// GetAGYQuotaProbeJitterSeconds returns the configured inter-slot quota probe jitter upper bound in seconds.
func GetAGYQuotaProbeJitterSeconds() int {
	agyQuotaProbeJitterMu.Lock()
	defer agyQuotaProbeJitterMu.Unlock()
	if agyQuotaProbeJitterSeconds < 0 {
		return defaultAGYQuotaProbeJitterSec
	}
	return agyQuotaProbeJitterSeconds
}

func sleepAGYQuotaProbeJitter(ctx context.Context, jitterSeconds int) error {
	if jitterSeconds <= 0 {
		return nil
	}
	if jitterSeconds > maxAGYQuotaProbeJitterSec {
		jitterSeconds = maxAGYQuotaProbeJitterSec
	}
	minSec := jitterSeconds / 2
	spanMs := (jitterSeconds - minSec) * 1000
	delay := time.Duration(minSec) * time.Second
	if spanMs > 0 {
		delay += time.Duration(rand.IntN(spanMs+1)) * time.Millisecond
	}
	if delay <= 0 {
		return nil
	}
	timer := time.NewTimer(delay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return ctx.Err()
	case <-timer.C:
		return nil
	}
}

type rawAGYUsageEnvelope struct {
	ConversationID string             `json:"conversation_id"`
	Status         string             `json:"status"`
	Message        string             `json:"message"`
	Error          any                `json:"error"`
	Groups         []rawAGYUsageGroup `json:"groups"`
	Command        *struct {
		Name string `json:"name"`
		Data *struct {
			TierID   string             `json:"tier_id"`
			TierName string             `json:"tier_name"`
			Groups   []rawAGYUsageGroup `json:"groups"`
		} `json:"data"`
	} `json:"command"`
}

type rawAGYUsageGroup struct {
	Name        string              `json:"name"`
	Description string              `json:"description"`
	Buckets     []rawAGYUsageBucket `json:"buckets"`
}

type rawAGYUsageBucket struct {
	ID                string  `json:"id"`
	Window            string  `json:"window"`
	RemainingFraction float64 `json:"remaining_fraction"`
	ResetTime         string  `json:"reset_time"`
}

// ParseAGYUsageJSON parses `agy usage --json` stdout into a structured AGYSlotQuota.
// It tolerates non-JSON prefix/suffix lines by locating the JSON object containing "command" or "groups",
// and classifies known account/auth/region errors.
func ParseAGYUsageJSON(raw []byte) (*protocol.AGYSlotQuota, error) {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 {
		return nil, errors.New("empty agy usage output")
	}

	env, foundJSON := extractAGYUsageEnvelope(trimmed)
	if foundJSON {
		var groups []rawAGYUsageGroup
		var tierID, tierName string
		if env.Command != nil && env.Command.Data != nil {
			groups = env.Command.Data.Groups
			tierID = strings.TrimSpace(env.Command.Data.TierID)
			tierName = strings.TrimSpace(env.Command.Data.TierName)
		} else if len(env.Groups) > 0 {
			groups = env.Groups
		}

		if len(groups) > 0 {
			return buildQuotaFromGroups(groups, tierID, tierName), nil
		}

		errMsg := extractAGYEnvelopeError(env)
		if status := classifyAGYQuotaError(errMsg); status != "" {
			return &protocol.AGYSlotQuota{
				Status:    status,
				Message:   protocol.RedactText(errMsg),
				UpdatedAt: time.Now().UTC(),
			}, nil
		}
		if strings.EqualFold(strings.TrimSpace(env.Status), "ERROR") || strings.EqualFold(strings.TrimSpace(env.Status), "FAILED") || env.Error != nil {
			if errMsg == "" {
				errMsg = "agy usage returned status " + env.Status
			}
			return &protocol.AGYSlotQuota{
				Status:    "error",
				Message:   protocol.RedactText(errMsg),
				UpdatedAt: time.Now().UTC(),
			}, nil
		}
	}

	rawStr := string(trimmed)
	if status := classifyAGYQuotaError(rawStr); status != "" {
		return &protocol.AGYSlotQuota{
			Status:    status,
			Message:   protocol.RedactText(strings.TrimSpace(rawStr)),
			UpdatedAt: time.Now().UTC(),
		}, nil
	}

	return nil, errors.New("agy usage output did not contain valid quota JSON")
}

func extractAGYUsageEnvelope(raw []byte) (rawAGYUsageEnvelope, bool) {
	var fallback rawAGYUsageEnvelope
	var hasFallback bool

	for i := 0; i < len(raw); i++ {
		if raw[i] != '{' {
			continue
		}
		dec := json.NewDecoder(bytes.NewReader(raw[i:]))
		var obj rawAGYUsageEnvelope
		if err := dec.Decode(&obj); err != nil {
			continue
		}
		// Require complete JSON object with relevant AGY usage fields.
		if obj.Command != nil || len(obj.Groups) > 0 {
			return obj, true
		}
		if !hasFallback && (obj.Status != "" || obj.Error != nil || obj.Message != "") {
			fallback = obj
			hasFallback = true
		}
	}
	return fallback, hasFallback
}

func extractAGYEnvelopeError(env rawAGYUsageEnvelope) string {
	var parts []string
	if s := strings.TrimSpace(env.Message); s != "" {
		parts = append(parts, s)
	}
	switch e := env.Error.(type) {
	case string:
		if strings.TrimSpace(e) != "" {
			parts = append(parts, strings.TrimSpace(e))
		}
	case map[string]any:
		if s := extractString(e, "message", "error", "reason", "code", "status"); s != "" {
			parts = append(parts, s)
		}
	}
	return strings.Join(parts, ": ")
}

func buildQuotaFromGroups(groups []rawAGYUsageGroup, tierID, tierName string) *protocol.AGYSlotQuota {
	q := &protocol.AGYSlotQuota{
		Status:    "ok",
		TierID:    tierID,
		TierName:  tierName,
		UpdatedAt: time.Now().UTC(),
	}
	models := make(map[string][]string)

	for _, g := range groups {
		family := detectAGYGroupFamily(g)
		if extracted := extractAGYGroupModels(g.Description); len(extracted) > 0 && family != "" {
			models[family] = append(models[family], extracted...)
		}

		for _, b := range g.Buckets {
			pct := int(math.Round(b.RemainingFraction * 100))
			if pct < 0 {
				pct = 0
			} else if pct > 100 {
				pct = 100
			}
			bucket := &protocol.AGYQuotaBucket{
				Pct:         pct,
				ResetTime:   strings.TrimSpace(b.ResetTime),
				Description: strings.TrimSpace(g.Description),
			}
			assignAGYBucket(q, family, b.ID, b.Window, bucket)
		}
	}

	if len(models) > 0 {
		q.Models = models
	}
	return q
}

func detectAGYGroupFamily(g rawAGYUsageGroup) string {
	lowerName := strings.ToLower(g.Name)
	if strings.Contains(lowerName, "gemini") {
		return "gemini"
	}
	if strings.Contains(lowerName, "claude") || strings.Contains(lowerName, "gpt") || strings.Contains(lowerName, "3p") {
		return "claude"
	}
	for _, b := range g.Buckets {
		id := strings.ToLower(b.ID)
		if strings.HasPrefix(id, "gemini") {
			return "gemini"
		}
		if strings.HasPrefix(id, "3p") || strings.HasPrefix(id, "claude") {
			return "claude"
		}
	}
	return ""
}

func assignAGYBucket(q *protocol.AGYSlotQuota, family, id, window string, bucket *protocol.AGYQuotaBucket) {
	lowerID := strings.ToLower(strings.TrimSpace(id))
	lowerWin := strings.ToLower(strings.TrimSpace(window))

	switch lowerID {
	case "gemini-weekly":
		q.GeminiWeekly = bucket
		return
	case "gemini-5h":
		q.Gemini5h = bucket
		return
	case "3p-weekly", "claude-weekly":
		q.ClaudeWeekly = bucket
		return
	case "3p-5h", "claude-5h":
		q.Claude5h = bucket
		return
	}

	switch family {
	case "gemini":
		if lowerWin == "weekly" || strings.Contains(lowerID, "weekly") {
			q.GeminiWeekly = bucket
		} else if lowerWin == "5h" || strings.Contains(lowerID, "5h") {
			q.Gemini5h = bucket
		}
	case "claude":
		if lowerWin == "weekly" || strings.Contains(lowerID, "weekly") {
			q.ClaudeWeekly = bucket
		} else if lowerWin == "5h" || strings.Contains(lowerID, "5h") {
			q.Claude5h = bucket
		}
	}
}

func extractAGYGroupModels(description string) []string {
	idx := strings.Index(strings.ToLower(description), strings.ToLower(agyModelsPrefix))
	if idx < 0 {
		return nil
	}
	rest := strings.TrimSpace(description[idx+len(agyModelsPrefix):])
	if rest == "" {
		return nil
	}
	parts := strings.Split(rest, ",")
	out := make([]string, 0, len(parts))
	for _, p := range parts {
		m := strings.TrimSpace(p)
		if m != "" {
			out = append(out, m)
		}
	}
	return out
}

func classifyAGYQuotaError(msg string) string {
	lower := strings.ToLower(msg)
	if lower == "" {
		return ""
	}
	// Check region/location errors before generic "not eligible" so "location is not eligible"
	// classifies accurately as unsupported_region.
	if strings.Contains(lower, "unsupported_region") ||
		strings.Contains(lower, "unsupported region") ||
		strings.Contains(lower, "region not supported") ||
		strings.Contains(lower, "not available in your region") ||
		(strings.Contains(lower, "region") && strings.Contains(lower, "unsupported")) ||
		strings.Contains(lower, "location_not_eligible") ||
		strings.Contains(lower, "location is not eligible") ||
		strings.Contains(lower, "user location is not supported") ||
		strings.Contains(lower, "not currently available in your location") {
		return "unsupported_region"
	}
	if strings.Contains(lower, "ineligible") ||
		strings.Contains(lower, "not eligible") ||
		strings.Contains(lower, "validation_required") ||
		strings.Contains(lower, "verify your account") ||
		strings.Contains(lower, "terms of service") ||
		strings.Contains(lower, "disabled in this account") ||
		strings.Contains(lower, "account_suspended") ||
		strings.Contains(lower, "account_disabled") ||
		strings.Contains(lower, "submit an appeal") {
		return "ineligible"
	}
	if strings.Contains(lower, "auth_failed") ||
		strings.Contains(lower, "unauthenticated") ||
		strings.Contains(lower, "unauthorized") ||
		strings.Contains(lower, "not logged in") ||
		strings.Contains(lower, "login required") ||
		strings.Contains(lower, "invalid_grant") ||
		strings.Contains(lower, "authentication failed") {
		return "auth_failed"
	}
	return ""
}

func isAGYQuotaAutoProbePaused(q *protocol.AGYSlotQuota) bool {
	return q != nil && (q.Status == "ineligible" || q.Status == "auth_failed")
}

func isAGYQuotaFresh(q *protocol.AGYSlotQuota, now time.Time, minCooldown time.Duration) bool {
	if q == nil || minCooldown <= 0 || q.UpdatedAt.IsZero() {
		return false
	}
	nowUTC := now.UTC()
	updatedAt := q.UpdatedAt.UTC()
	if updatedAt.After(nowUTC.Add(2 * time.Minute)) {
		return false
	}
	return nowUTC.Sub(updatedAt) < minCooldown
}

func isAGYSlotTOSDisabled(q *protocol.AGYSlotQuota) bool {
	if q == nil || !strings.EqualFold(strings.TrimSpace(q.Status), "ineligible") {
		return false
	}
	lower := strings.ToLower(q.Message)
	return strings.Contains(lower, "terms of service") ||
		strings.Contains(lower, "tos_disabled") ||
		strings.Contains(lower, "submit an appeal")
}

func syncAGYSlotInstallationIDs(slot int) {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return
	}
	cliDir, err1 := AGYSlotCLIDir(slot)
	acpDir, err2 := AGYSlotACPDir(slot)
	usageHome, err3 := AGYSlotUsageHome(slot)
	if err1 != nil || err2 != nil || err3 != nil {
		return
	}
	agySlotEnvLocks[slot].Lock()
	defer agySlotEnvLocks[slot].Unlock()
	syncAGYSlotInstallationIDsLocked(cliDir, acpDir, usageHome)
}

const (
	maxAGYUsageHomeLogs    = 10
	maxAGYUsageHomeCrashes = 5
)

func pruneAGYUsageHomeLogs(usageHome string) {
	if strings.TrimSpace(usageHome) == "" {
		return
	}
	cliDir := filepath.Join(usageHome, ".gemini", "antigravity-cli")
	pruneDirNewestRegularFiles(filepath.Join(cliDir, "log"), maxAGYUsageHomeLogs)
	pruneDirNewestRegularFiles(filepath.Join(cliDir, "crashes"), maxAGYUsageHomeCrashes)
}

func pruneDirNewestRegularFiles(dir string, keep int) {
	if keep < 0 {
		keep = 0
	}
	entries, err := os.ReadDir(dir)
	if err != nil {
		return
	}
	type fileEntry struct {
		path    string
		modTime time.Time
		name    string
	}
	files := make([]fileEntry, 0, len(entries))
	for _, entry := range entries {
		if entry.IsDir() || entry.Type()&os.ModeSymlink != 0 {
			continue
		}
		fullPath := filepath.Join(dir, entry.Name())
		info, lerr := os.Lstat(fullPath)
		if lerr != nil || info.IsDir() || info.Mode()&os.ModeSymlink != 0 || !info.Mode().IsRegular() {
			continue
		}
		files = append(files, fileEntry{
			path:    fullPath,
			modTime: info.ModTime(),
			name:    entry.Name(),
		})
	}
	if len(files) <= keep {
		return
	}
	sort.Slice(files, func(i, j int) bool {
		if !files[i].modTime.Equal(files[j].modTime) {
			return files[i].modTime.After(files[j].modTime)
		}
		return files[i].name > files[j].name
	})
	for _, stale := range files[keep:] {
		_ = os.Remove(stale.path)
	}
}

// ProbeAGYSlotQuota mirrors t3code's antigravityUsageLimits.ts:
// `agy usage` ignores GEMINI_HOME and reads its sign-in under `$HOME/.gemini/antigravity-cli/antigravity-oauth-token`.
// For isolated slots (1..10), we copy the slot's active token into `<usageHome>/.gemini/antigravity-cli/antigravity-oauth-token`
// and execute `agy usage --json` with HOME=USERPROFILE=<usageHome> and AGY_CLI_FORCE_FILE_TOKEN_STORAGE=1.
// For slot 0 without an isolated token file, we leave HOME untouched so OS Keychain works natively.
func ProbeAGYSlotQuota(ctx context.Context, slot int) *protocol.AGYSlotQuota {
	if ctx == nil {
		ctx = context.Background()
	}

	var usageHome string
	var proxyURL string
	forceFileStorage := slot > 0
	if slot > 0 {
		proxyURL = GetAGYSlotConfig(slot).ProxyURL
		geminiHome, err := AGYSlotGeminiDir(slot)
		if err != nil {
			return &protocol.AGYSlotQuota{
				Status:    "error",
				Message:   err.Error(),
				UpdatedAt: time.Now().UTC(),
			}
		}
		uh, err := AGYSlotUsageHome(slot)
		if err != nil {
			return &protocol.AGYSlotQuota{
				Status:    "error",
				Message:   err.Error(),
				UpdatedAt: time.Now().UTC(),
			}
		}
		usageHome = uh
		usageCLIDir := filepath.Join(usageHome, ".gemini", "antigravity-cli")
		usageTokenPath := filepath.Join(usageCLIDir, "antigravity-oauth-token")
		if mkErr := os.MkdirAll(usageCLIDir, 0o700); mkErr != nil {
			return &protocol.AGYSlotQuota{
				Status:    "error",
				Message:   mkErr.Error(),
				UpdatedAt: time.Now().UTC(),
			}
		}
		_ = ensureAGYKeyringUnavailableMarker(filepath.Join(usageCLIDir, "cache"))
		SyncAGYSlotTokens(slot)
		if srcToken := findAGYTokenFile(geminiHome); srcToken != "" {
			if raw, rErr := os.ReadFile(srcToken); rErr == nil {
				_ = writePrivateAtomicFile(usageTokenPath, raw)
			}
		} else {
			_ = os.Remove(usageTokenPath)
		}
		syncAGYSlotInstallationIDs(slot)
		defer syncAGYSlotInstallationIDs(slot)
		defer pruneAGYUsageHomeLogs(usageHome)
	} else if strings.TrimSpace(os.Getenv("AGF_AGY_DEFAULT_HOME")) != "" {
		usageHome = agyDefaultUserHome()
	}
	if slot == 0 && usageHome != "" {
		if defaultHome := agyDefaultUserHome(); defaultHome != "" {
			srcID := filepath.Join(defaultHome, ".gemini", "antigravity-cli", "installation_id")
			dstID := filepath.Join(usageHome, ".gemini", "antigravity-cli", "installation_id")
			_ = syncAGYInstallationIDFile(srcID, dstID)
		}
	}

	caBundle := resolveAntigravityCABundle(os.Environ())
	probeEnv := buildAGYUsageEnvironment(os.Environ(), usageHome, forceFileStorage, caBundle, proxyURL)

	probeCtx, cancel := context.WithTimeout(ctx, agyQuotaProbeTimeout)
	defer cancel()

	bin := ResolveAGYBinary()
	cmd := exec.CommandContext(probeCtx, bin, "usage", "--json")
	procutil.HideConsoleWindow(cmd)
	if usageHome != "" {
		cmd.Dir = usageHome
	} else if slot == 0 {
		if defaultHome := agyDefaultUserHome(); defaultHome != "" {
			if info, statErr := os.Stat(defaultHome); statErr == nil && info.IsDir() {
				cmd.Dir = defaultHome
			}
		}
	}
	cmd.Env = probeEnv

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return &protocol.AGYSlotQuota{
			Status:    "error",
			Message:   fmt.Sprintf("stdout pipe: %v", err),
			UpdatedAt: time.Now().UTC(),
		}
	}
	var stderrBuf cappedBuffer
	stderrBuf.limit = maxStderrBytes
	cmd.Stderr = &stderrBuf

	if err := cmd.Start(); err != nil {
		return &protocol.AGYSlotQuota{
			Status:    "error",
			Message:   protocol.RedactText(err.Error()),
			UpdatedAt: time.Now().UTC(),
		}
	}

	var stdoutBuf bytes.Buffer
	buf := make([]byte, 4096)
	var parsedQuota *protocol.AGYSlotQuota
	var readErr error

	for {
		n, rerr := stdout.Read(buf)
		if n > 0 {
			stdoutBuf.Write(buf[:n])
			if q, perr := ParseAGYUsageJSON(stdoutBuf.Bytes()); perr == nil && q != nil {
				parsedQuota = q
				break
			}
		}
		if rerr != nil {
			if !errors.Is(rerr, io.EOF) {
				readErr = rerr
			}
			break
		}
	}

	if parsedQuota != nil {
		// Kill immediately to prevent agy helper/node background handle teardown stalls.
		if cmd.Process != nil {
			_ = cmd.Process.Kill()
		}
		_ = stdout.Close()
		waitCh := make(chan error, 1)
		go func() {
			waitCh <- cmd.Wait()
		}()
		select {
		case <-waitCh:
		case <-time.After(500 * time.Millisecond):
		}
		return parsedQuota
	}

	waitErr := cmd.Wait()
	combined := strings.TrimSpace(stdoutBuf.String() + "\n" + stderrBuf.String())
	if q, perr := ParseAGYUsageJSON([]byte(combined)); perr == nil && q != nil {
		return q
	}
	if status := classifyAGYQuotaError(combined); status != "" {
		return &protocol.AGYSlotQuota{
			Status:    status,
			Message:   protocol.RedactText(combined),
			UpdatedAt: time.Now().UTC(),
		}
	}

	errMsg := combined
	if errMsg == "" && probeCtx.Err() != nil {
		errMsg = probeCtx.Err().Error()
	}
	if errMsg == "" && readErr != nil {
		errMsg = readErr.Error()
	}
	if errMsg == "" && waitErr != nil {
		errMsg = waitErr.Error()
	}
	if errMsg == "" {
		errMsg = "agy usage probe failed"
	}
	return &protocol.AGYSlotQuota{
		Status:    "error",
		Message:   protocol.RedactText(errMsg),
		UpdatedAt: time.Now().UTC(),
	}
}

func agyQuotaCachePath() string {
	return filepath.Join(AGYSlotsRoot(), agyQuotaCacheFileName)
}

// LoadQuotaCache loads cached AGY slot quotas from disk without spawning subprocesses.
func LoadQuotaCache() map[int]*protocol.AGYSlotQuota {
	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()
	return loadQuotaCacheLocked()
}

func loadQuotaCacheLocked() map[int]*protocol.AGYSlotQuota {
	out := make(map[int]*protocol.AGYSlotQuota)
	data, err := os.ReadFile(agyQuotaCachePath())
	if err != nil {
		return out
	}
	var raw map[string]*protocol.AGYSlotQuota
	if err := json.Unmarshal(data, &raw); err != nil {
		return out
	}
	for k, v := range raw {
		slot, err := strconv.Atoi(strings.TrimSpace(k))
		if err != nil || slot < 0 || slot > agyMaxSlot || v == nil {
			continue
		}
		out[slot] = v
	}
	return out
}

// SaveQuotaCache persists the AGY quota cache atomically with 0600 permissions.
func SaveQuotaCache(cache map[int]*protocol.AGYSlotQuota) error {
	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()
	return saveQuotaCacheLocked(cache)
}

func saveQuotaCacheLocked(cache map[int]*protocol.AGYSlotQuota) error {
	serializable := make(map[string]*protocol.AGYSlotQuota, len(cache))
	for slot, q := range cache {
		if slot >= 0 && slot <= agyMaxSlot && q != nil {
			serializable[strconv.Itoa(slot)] = q
		}
	}
	data, err := json.MarshalIndent(serializable, "", "  ")
	if err != nil {
		return fmt.Errorf("marshal quota cache: %w", err)
	}
	data = append(data, '\n')
	return writePrivateAtomicFile(agyQuotaCachePath(), data)
}

// DeleteSlotQuotaCache removes any cached quota entry for slot (0..10) from quota-cache.json.
func DeleteSlotQuotaCache(slot int) error {
	if slot < 0 || slot > agyMaxSlot {
		return fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}
	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()
	cache := loadQuotaCacheLocked()
	if _, exists := cache[slot]; !exists {
		return nil
	}
	delete(cache, slot)
	return saveQuotaCacheLocked(cache)
}

func pruneQuotaCacheSlotsLocked(cache map[int]*protocol.AGYSlotQuota, slotsToDelete []int) bool {
	changed := false
	for _, sl := range slotsToDelete {
		if _, ok := cache[sl]; ok {
			delete(cache, sl)
			changed = true
		}
	}
	return changed
}

func pruneLoggedOutSlotQuotas(slots []protocol.AGYSlotSummary) {
	var stale []int
	for _, s := range slots {
		if s.Slot >= agyMinSlot && s.Slot <= agyMaxSlot && !s.LoggedIn {
			stale = append(stale, s.Slot)
		}
	}
	if len(stale) == 0 {
		return
	}
	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()
	cache := loadQuotaCacheLocked()
	if pruneQuotaCacheSlotsLocked(cache, stale) {
		_ = saveQuotaCacheLocked(cache)
	}
}

// RefreshAGYQuota probes quota sequentially for a single slot (1..10) or all logged-in OAuth slots (slot == 0),
// persists the updated cache, prunes stale logged-out isolated caches, and returns the updated ListAGYSlots() summary.
func RefreshAGYQuota(ctx context.Context, slot int) ([]protocol.AGYSlotSummary, error) {
	return refreshAGYQuota(ctx, slot, slot > 0, GetAGYQuotaProbeJitterSeconds(), false, 0)
}

// RefreshAGYQuotaSlot probes quota for a single explicit slot (0..10), including Slot 0,
// persists the updated cache, prunes stale logged-out isolated caches, and returns the updated ListAGYSlots() summary.
func RefreshAGYQuotaSlot(ctx context.Context, slot int) ([]protocol.AGYSlotSummary, error) {
	if slot < 0 || slot > agyMaxSlot {
		return nil, fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}
	return refreshAGYQuota(ctx, slot, true, 0, false, 0)
}

// RefreshAGYQuotaWithOptions probes quota sequentially with configurable inter-slot jitter seconds (clamped to [0, 120]).
func RefreshAGYQuotaWithOptions(ctx context.Context, slot int, jitterSeconds int) ([]protocol.AGYSlotSummary, error) {
	return refreshAGYQuota(ctx, slot, slot > 0, jitterSeconds, false, 0)
}

// RefreshAGYQuotaAuto probes all logged-in OAuth slots sequentially with jitter while skipping slots
// paused by the auto-probe circuit breaker (ineligible or auth_failed).
func RefreshAGYQuotaAuto(ctx context.Context, jitterSeconds int) ([]protocol.AGYSlotSummary, error) {
	return refreshAGYQuota(ctx, 0, false, jitterSeconds, true, 0)
}

// RefreshAGYQuotaAutoWithCooldown probes all logged-in OAuth slots sequentially with jitter while skipping
// paused slots and slots whose cached quota UpdatedAt is fresher than minCooldown.
func RefreshAGYQuotaAutoWithCooldown(ctx context.Context, jitterSeconds int, minCooldown time.Duration) ([]protocol.AGYSlotSummary, error) {
	return refreshAGYQuota(ctx, 0, false, jitterSeconds, true, minCooldown)
}

func refreshAGYQuota(ctx context.Context, slot int, slotExplicit bool, jitterSeconds int, skipPaused bool, minCooldown time.Duration) ([]protocol.AGYSlotSummary, error) {
	if slot < 0 || slot > agyMaxSlot {
		return nil, fmt.Errorf("agy account slot %d out of range [0, %d]", slot, agyMaxSlot)
	}
	if ctx == nil {
		ctx = context.Background()
	}
	if jitterSeconds < 0 {
		jitterSeconds = GetAGYQuotaProbeJitterSeconds()
	}
	if jitterSeconds > maxAGYQuotaProbeJitterSec {
		jitterSeconds = maxAGYQuotaProbeJitterSec
	}

	currentSlots := ListAGYSlots()
	var cachedQuotas map[int]*protocol.AGYSlotQuota
	if skipPaused {
		cachedQuotas = LoadQuotaCache()
	}
	var now time.Time
	if skipPaused && minCooldown > 0 {
		now = agyQuotaNowFn().UTC()
	}
	var staleSlots []int
	for _, s := range currentSlots {
		if s.Slot >= agyMinSlot && s.Slot <= agyMaxSlot && !s.LoggedIn {
			staleSlots = append(staleSlots, s.Slot)
		}
	}

	var targetSlots []int
	if slotExplicit {
		if (!skipPaused || !isAGYQuotaAutoProbePaused(cachedQuotas[slot])) &&
			!(skipPaused && minCooldown > 0 && isAGYQuotaFresh(cachedQuotas[slot], now, minCooldown)) {
			targetSlots = []int{slot}
		}
	} else {
		agyAvailable := commandAvailable(ResolveAGYBinary())
		for _, s := range currentSlots {
			if skipPaused && isAGYQuotaAutoProbePaused(cachedQuotas[s.Slot]) {
				continue
			}
			if skipPaused && minCooldown > 0 && isAGYQuotaFresh(cachedQuotas[s.Slot], now, minCooldown) {
				continue
			}
			if s.Slot == 0 {
				defaultGeminiExists := false
				if s.GeminiDir != "" {
					if info, err := os.Stat(s.GeminiDir); err == nil && info.IsDir() {
						defaultGeminiExists = true
					}
				}
				if s.LoggedIn || (defaultGeminiExists && agyAvailable) {
					targetSlots = append(targetSlots, 0)
				}
				continue
			}
			if s.LoggedIn && (s.AuthMethod == "" || s.AuthMethod == string(AGYAuthOAuthPersonal) || s.AuthMethod == string(AGYAuthOAuthBusiness)) {
				targetSlots = append(targetSlots, s.Slot)
			}
		}
	}

	results := make(map[int]*protocol.AGYSlotQuota, len(targetSlots))
	for i, sl := range targetSlots {
		if ctx.Err() != nil {
			break
		}
		if i > 0 && jitterSeconds > 0 && agyQuotaProbeJitterFn != nil {
			if jErr := agyQuotaProbeJitterFn(ctx, jitterSeconds); jErr != nil {
				break
			}
		}
		if ctx.Err() != nil {
			break
		}
		results[sl] = agyProbeSlotQuotaFn(ctx, sl)
	}

	agyQuotaCacheMu.Lock()
	cache := loadQuotaCacheLocked()
	changed := pruneQuotaCacheSlotsLocked(cache, staleSlots)
	for sl, q := range results {
		if prev := cache[sl]; isAGYSlotTOSDisabled(prev) && q != nil && strings.EqualFold(strings.TrimSpace(q.Status), "ok") {
			// `agy usage --json` / `loadCodeAssist` still returns HTTP 200 ok on
			// ToS-disabled Google accounts; only a successful generation turn or
			// logout/login clears TOS_DISABLED.
			qCopy := *q
			qCopy.Status = prev.Status
			qCopy.Message = prev.Message
			q = &qCopy
		}
		cache[sl] = q
		changed = true
	}
	var saveErr error
	if changed {
		saveErr = saveQuotaCacheLocked(cache)
	}
	agyQuotaCacheMu.Unlock()
	if saveErr != nil {
		return nil, saveErr
	}

	return ListAGYSlots(), nil
}

func markAGYSlotExhausted(slot int, model string) {
	markAGYSlotExhaustedWithReset(slot, model, "")
}

func markAGYSlotExhaustedWithReset(slot int, model, resetAt string) {
	if slot < agyMinSlot || slot > agyMaxSlot {
		return
	}
	family := targetAGYModelFamily(model)

	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()

	cache := loadQuotaCacheLocked()
	q := cache[slot]
	if q == nil {
		q = &protocol.AGYSlotQuota{Status: "ok"}
	} else {
		copyQ := *q
		q = &copyQ
	}
	if q.Status == "" || q.Status == "error" {
		q.Status = "ok"
	}
	q.UpdatedAt = time.Now().UTC()

	if family == "claude" {
		if q.Claude5h != nil {
			b := *q.Claude5h
			b.Pct = 0
			if resetAt != "" {
				b.ResetTime = resetAt
			}
			q.Claude5h = &b
		} else {
			q.Claude5h = &protocol.AGYQuotaBucket{Pct: 0, ResetTime: resetAt}
		}
	} else {
		if q.Gemini5h != nil {
			b := *q.Gemini5h
			b.Pct = 0
			if resetAt != "" {
				b.ResetTime = resetAt
			}
			q.Gemini5h = &b
		} else {
			q.Gemini5h = &protocol.AGYQuotaBucket{Pct: 0, ResetTime: resetAt}
		}
	}

	cache[slot] = q
	_ = saveQuotaCacheLocked(cache)
}

func markAGYSlotIneligible(slot int, reason string) {
	if slot < 0 || slot > agyMaxSlot {
		return
	}

	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()

	cache := loadQuotaCacheLocked()
	var q protocol.AGYSlotQuota
	if existing := cache[slot]; existing != nil {
		q = *existing
	}
	q.Status = "ineligible"
	q.Message = protocol.RedactText(strings.TrimSpace(reason))
	q.UpdatedAt = time.Now().UTC()

	cache[slot] = &q
	_ = saveQuotaCacheLocked(cache)
}

func clearAGYSlotIneligibleOnSuccess(slot int) {
	if slot < 0 || slot > agyMaxSlot {
		return
	}

	agyQuotaCacheMu.Lock()
	defer agyQuotaCacheMu.Unlock()

	cache := loadQuotaCacheLocked()
	existing := cache[slot]
	if existing == nil {
		return
	}
	switch strings.ToLower(strings.TrimSpace(existing.Status)) {
	case "ineligible", "unsupported_region", "auth_failed":
		delete(cache, slot)
		_ = saveQuotaCacheLocked(cache)
	}
}

func writePrivateAtomicFile(targetPath string, data []byte) error {
	if err := verifyNotReparseOrSymlink(targetPath); err != nil {
		return err
	}
	dir := filepath.Dir(targetPath)
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return fmt.Errorf("create dir %q: %w", dir, err)
	}
	tmp, err := os.CreateTemp(dir, ".tmp-*")
	if err != nil {
		return fmt.Errorf("create temp file in %q: %w", dir, err)
	}
	tmpPath := tmp.Name()
	cleanup := true
	defer func() {
		if cleanup {
			_ = os.Remove(tmpPath)
		}
	}()

	if runtime.GOOS != "windows" {
		if err := tmp.Chmod(0o600); err != nil {
			_ = tmp.Close()
			return fmt.Errorf("chmod temp file: %w", err)
		}
	}
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		return fmt.Errorf("write temp file: %w", err)
	}
	if err := tmp.Close(); err != nil {
		return fmt.Errorf("close temp file: %w", err)
	}
	if err := os.Rename(tmpPath, targetPath); err != nil {
		return fmt.Errorf("rename temp file to %q: %w", targetPath, err)
	}
	cleanup = false
	if runtime.GOOS != "windows" {
		_ = os.Chmod(targetPath, 0o600)
	}
	return nil
}
