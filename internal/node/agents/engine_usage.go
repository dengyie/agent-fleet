package agents

import (
	"bufio"
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"math"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"time"

	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	engineUsageCacheTTL    = 5 * time.Minute
	maxUsageFileReadBytes  = 4 * 1024 * 1024
	maxUsageLineScanBytes  = 2 * 1024 * 1024
	maxUsagePerFileEntries = 256
)

type codexUsageEntry struct {
	ts        time.Time
	tokens    int64
	isRequest bool
}

type codexUsageFileCacheEntry struct {
	size         int64
	modNano      int64
	latestUpdate time.Time
	latestRL     map[string]any
	latestRLTime time.Time
	events       []codexUsageEntry
	lastAccess   int64
}

type claudeUsageEntry struct {
	ts     time.Time
	tokens int64
	cost   float64
}

type claudeUsageFileCacheEntry struct {
	size         int64
	modNano      int64
	latestUpdate time.Time
	events       []claudeUsageEntry
	lastAccess   int64
}

var (
	engineUsageCacheMu sync.Mutex
	engineUsageCache   struct {
		key       string
		cachedAt  time.Time
		summaries map[protocol.Engine]protocol.EngineQuotaSummary
	}
	usageFileCacheSeq int64
	codexFileCache    = make(map[string]codexUsageFileCacheEntry)
	claudeFileCache   = make(map[string]claudeUsageFileCacheEntry)
)

// InvalidateEngineUsageCache clears the in-memory engine usage cache (used by tests).
func InvalidateEngineUsageCache() {
	engineUsageCacheMu.Lock()
	engineUsageCache.key = ""
	engineUsageCache.cachedAt = time.Time{}
	engineUsageCache.summaries = nil
	clear(codexFileCache)
	clear(claudeFileCache)
	engineUsageCacheMu.Unlock()
}

// CollectEngineUsageSummaries collects strictly read-only local quota and usage summaries
// across AGY, Codex, and Claude Code, cached in memory for 5 minutes.
func CollectEngineUsageSummaries(ctx context.Context) map[protocol.Engine]protocol.EngineQuotaSummary {
	if ctx == nil {
		ctx = context.Background()
	}

	key := engineUsageEnvKey()
	now := time.Now()

	engineUsageCacheMu.Lock()
	if engineUsageCache.summaries != nil &&
		engineUsageCache.key == key &&
		now.Sub(engineUsageCache.cachedAt) < engineUsageCacheTTL {
		out := cloneEngineQuotaMap(engineUsageCache.summaries)
		engineUsageCacheMu.Unlock()
		return out
	}
	engineUsageCacheMu.Unlock()

	nowUTC := now.UTC()
	summaries := map[protocol.Engine]protocol.EngineQuotaSummary{
		protocol.EngineAGY:        collectAGYUsageSummary(nowUTC),
		protocol.EngineCodex:      collectCodexUsageSummary(ctx, nowUTC),
		protocol.EngineClaudeCode: collectClaudeUsageSummary(ctx, nowUTC),
	}

	engineUsageCacheMu.Lock()
	engineUsageCache.key = key
	engineUsageCache.cachedAt = time.Now()
	engineUsageCache.summaries = cloneEngineQuotaMap(summaries)
	engineUsageCacheMu.Unlock()

	return summaries
}

func engineUsageEnvKey() string {
	return strings.Join([]string{
		os.Getenv("AGF_AGY_SLOTS_DIR"),
		os.Getenv("AGF_AGY_DEFAULT_HOME"),
		os.Getenv("AGF_CODEX_HOME"),
		os.Getenv("AGF_CLAUDE_HOME"),
		os.Getenv("HOME"),
		os.Getenv("USERPROFILE"),
	}, "\x00")
}

func cloneEngineQuotaMap(src map[protocol.Engine]protocol.EngineQuotaSummary) map[protocol.Engine]protocol.EngineQuotaSummary {
	out := make(map[protocol.Engine]protocol.EngineQuotaSummary, len(src))
	for eng, sum := range src {
		if sum.PrimaryWindow != nil {
			w := cloneQuotaWindow(*sum.PrimaryWindow)
			sum.PrimaryWindow = &w
		}
		if sum.SecondaryWindow != nil {
			w := cloneQuotaWindow(*sum.SecondaryWindow)
			sum.SecondaryWindow = &w
		}
		out[eng] = sum
	}
	return out
}

func cloneQuotaWindow(w protocol.EngineQuotaWindow) protocol.EngineQuotaWindow {
	if w.RemainingPct != nil {
		v := *w.RemainingPct
		w.RemainingPct = &v
	}
	if w.UsedPct != nil {
		v := *w.UsedPct
		w.UsedPct = &v
	}
	return w
}

func collectAGYUsageSummary(now time.Time) protocol.EngineQuotaSummary {
	slots := ListAGYSlots()
	sum := protocol.EngineQuotaSummary{
		Engine:    protocol.EngineAGY,
		Source:    "agy_usage_cli",
		Status:    "unobserved",
		UpdatedAt: now,
	}

	loggedIn := 0
	var firstHint string
	var latestUpdated time.Time
	var unhealthyStatus, unhealthyMsg string

	best5hPct := -1
	var best5hFamily, best5hReset string

	bestWeeklyPct := -1
	var bestWeeklyFamily, bestWeeklyReset string

	for _, s := range slots {
		if !s.LoggedIn {
			continue
		}
		loggedIn++
		if firstHint == "" && strings.TrimSpace(s.AccountHint) != "" {
			firstHint = strings.TrimSpace(s.AccountHint)
		}
		if s.Quota == nil {
			continue
		}
		if s.Quota.UpdatedAt.After(latestUpdated) {
			latestUpdated = s.Quota.UpdatedAt
		}
		if s.Quota.Status != "" && s.Quota.Status != "ok" {
			if unhealthyStatus == "" {
				unhealthyStatus = s.Quota.Status
				unhealthyMsg = s.Quota.Message
			}
			continue
		}

		if s.Quota.Gemini5h != nil && s.Quota.Gemini5h.Pct > best5hPct {
			best5hPct = s.Quota.Gemini5h.Pct
			best5hFamily = "Gemini"
			best5hReset = s.Quota.Gemini5h.ResetTime
		}
		if s.Quota.Claude5h != nil && s.Quota.Claude5h.Pct > best5hPct {
			best5hPct = s.Quota.Claude5h.Pct
			best5hFamily = "Claude"
			best5hReset = s.Quota.Claude5h.ResetTime
		}

		if s.Quota.GeminiWeekly != nil && s.Quota.GeminiWeekly.Pct > bestWeeklyPct {
			bestWeeklyPct = s.Quota.GeminiWeekly.Pct
			bestWeeklyFamily = "Gemini"
			bestWeeklyReset = s.Quota.GeminiWeekly.ResetTime
		}
		if s.Quota.ClaudeWeekly != nil && s.Quota.ClaudeWeekly.Pct > bestWeeklyPct {
			bestWeeklyPct = s.Quota.ClaudeWeekly.Pct
			bestWeeklyFamily = "Claude"
			bestWeeklyReset = s.Quota.ClaudeWeekly.ResetTime
		}
	}

	if !latestUpdated.IsZero() {
		sum.UpdatedAt = latestUpdated.UTC()
	}
	if loggedIn == 1 && firstHint != "" {
		sum.AccountHint = firstHint
	} else if loggedIn > 1 {
		sum.AccountHint = fmt.Sprintf("%d slots logged in", loggedIn)
	}

	if best5hPct >= 0 {
		sum.PrimaryWindow = buildRemainingQuotaWindow(fmt.Sprintf("5h (%s)", best5hFamily), best5hPct, best5hReset)
	}
	if bestWeeklyPct >= 0 {
		sum.SecondaryWindow = buildRemainingQuotaWindow(fmt.Sprintf("Weekly (%s)", bestWeeklyFamily), bestWeeklyPct, bestWeeklyReset)
	}

	switch {
	case loggedIn == 0:
		sum.Status = "unobserved"
		sum.Message = "No logged-in AGY slots"
	case sum.PrimaryWindow != nil || sum.SecondaryWindow != nil:
		sum.Status = "ok"
		sum.Message = fmt.Sprintf("%d logged-in slot(s)", loggedIn)
	case unhealthyStatus != "":
		sum.Status = unhealthyStatus
		sum.Message = protocol.RedactText(unhealthyMsg)
	default:
		sum.Status = "unobserved"
		sum.Message = fmt.Sprintf("%d logged-in slot(s); quota not yet probed", loggedIn)
	}

	return sum
}

func collectCodexUsageSummary(ctx context.Context, now time.Time) protocol.EngineQuotaSummary {
	sum := protocol.EngineQuotaSummary{
		Engine:    protocol.EngineCodex,
		Source:    "codex_local_jsonl",
		Status:    "unobserved",
		UpdatedAt: now,
	}

	sessionsRoot := filepath.Join(resolveHomeDir("AGF_CODEX_HOME", ".codex"), "sessions")
	files := collectRecentFiles(ctx, sessionsRoot, []string{".jsonl"}, nil, discoveryMaxFiles, discoveryMaxAge())
	if len(files) == 0 {
		return sum
	}

	cutoff24h := now.Add(-24 * time.Hour)
	cutoff7d := now.Add(-7 * 24 * time.Hour)

	var latestRL map[string]any
	var latestRLTime time.Time
	var latestUpdated time.Time

	for _, path := range files {
		if ctx.Err() != nil {
			break
		}
		info, statErr := os.Stat(path)
		if statErr != nil {
			continue
		}
		fileSize := info.Size()
		fileModNano := info.ModTime().UnixNano()
		fileModTime := info.ModTime().UTC()

		engineUsageCacheMu.Lock()
		cached, hit := codexFileCache[path]
		if hit && cached.size == fileSize && cached.modNano == fileModNano {
			usageFileCacheSeq++
			cached.lastAccess = usageFileCacheSeq
			codexFileCache[path] = cached
			engineUsageCacheMu.Unlock()
		} else {
			engineUsageCacheMu.Unlock()
			var prevTotal int64
			var sawTokenCount bool
			cached = codexUsageFileCacheEntry{size: fileSize, modNano: fileModNano}

			_ = readJSONLBoundedTailFiltered(path, maxUsageFileReadBytes, codexUsageLineFilter, func(obj map[string]any) {
				ts := parseTimestampAny(obj["timestamp"])
				if ts.IsZero() {
					ts = fileModTime
				}
				if ts.After(cached.latestUpdate) {
					cached.latestUpdate = ts
				}

				if rl := extractCodexRateLimits(obj); rl != nil {
					if cached.latestRL == nil || !ts.Before(cached.latestRLTime) {
						cached.latestRL = rl
						cached.latestRLTime = ts
					}
				}

				typ := extractString(obj, "type")
				payload, _ := obj["payload"].(map[string]any)

				if typ == "event_msg" && payload != nil && extractString(payload, "type") == "token_count" {
					sawTokenCount = true
					infoMap, _ := payload["info"].(map[string]any)
					if infoMap == nil {
						return
					}
					totalMap, _ := infoMap["total_token_usage"].(map[string]any)
					lastMap, _ := infoMap["last_token_usage"].(map[string]any)

					curTotal := extractCodexTokenCount(totalMap)
					stepTokens := extractCodexTokenCount(lastMap)

					if totalMap != nil {
						if curTotal > 0 && curTotal == prevTotal {
							return
						}
						if stepTokens == 0 && curTotal > prevTotal {
							stepTokens = curTotal - prevTotal
						}
						if curTotal > prevTotal {
							prevTotal = curTotal
						}
					}

					if stepTokens > 0 && !ts.IsZero() {
						cached.events = append(cached.events, codexUsageEntry{ts: ts, tokens: stepTokens, isRequest: true})
					}
					return
				}

				if typ == "turn.completed" && !sawTokenCount {
					usageMap, _ := obj["usage"].(map[string]any)
					if usageMap == nil && payload != nil {
						usageMap, _ = payload["usage"].(map[string]any)
					}
					stepTokens := extractCodexTokenCount(usageMap)
					if stepTokens > 0 && !ts.IsZero() {
						cached.events = append(cached.events, codexUsageEntry{ts: ts, tokens: stepTokens, isRequest: true})
					}
				}
			})

			engineUsageCacheMu.Lock()
			if len(codexFileCache) >= maxUsagePerFileEntries {
				var oldestPath string
				var oldestSeq int64
				for k, v := range codexFileCache {
					if oldestPath == "" || v.lastAccess < oldestSeq {
						oldestPath = k
						oldestSeq = v.lastAccess
					}
				}
				if oldestPath != "" {
					delete(codexFileCache, oldestPath)
				}
			}
			usageFileCacheSeq++
			cached.lastAccess = usageFileCacheSeq
			codexFileCache[path] = cached
			engineUsageCacheMu.Unlock()
		}

		if cached.latestUpdate.After(latestUpdated) {
			latestUpdated = cached.latestUpdate
		}
		if cached.latestRL != nil && (latestRL == nil || !cached.latestRLTime.Before(latestRLTime)) {
			latestRL = cached.latestRL
			latestRLTime = cached.latestRLTime
		}
		for _, ev := range cached.events {
			if !ev.ts.Before(cutoff7d) {
				sum.Tokens7d += ev.tokens
				if ev.isRequest {
					sum.Requests7d++
				}
			}
			if !ev.ts.Before(cutoff24h) {
				sum.Tokens24h += ev.tokens
				if ev.isRequest {
					sum.Requests24h++
				}
			}
		}
	}

	if latestRL != nil {
		if prim, ok := latestRL["primary"].(map[string]any); ok {
			sum.PrimaryWindow = parseCodexRateLimitWindow(prim, "5h")
		}
		if sec, ok := latestRL["secondary"].(map[string]any); ok {
			sum.SecondaryWindow = parseCodexRateLimitWindow(sec, "Weekly")
		}
	}

	if !latestUpdated.IsZero() {
		sum.UpdatedAt = latestUpdated.UTC()
	}
	sum.Status = "ok"
	return sum
}

func collectClaudeUsageSummary(ctx context.Context, now time.Time) protocol.EngineQuotaSummary {
	sum := protocol.EngineQuotaSummary{
		Engine:    protocol.EngineClaudeCode,
		Source:    "claude_local_jsonl",
		Status:    "unobserved",
		UpdatedAt: now,
	}

	claudeHome := resolveHomeDir("AGF_CLAUDE_HOME", ".claude")
	projectsRoot := filepath.Join(claudeHome, "projects")
	files := collectRecentFiles(ctx, projectsRoot, []string{".jsonl"}, claudeSkipDirs, discoveryMaxFiles, discoveryMaxAge())

	cutoff24h := now.Add(-24 * time.Hour)
	cutoff7d := now.Add(-7 * 24 * time.Hour)
	var latestUpdated time.Time

	type msgUsage struct {
		ts     time.Time
		tokens int64
		cost   float64
	}

	for _, path := range files {
		if ctx.Err() != nil {
			break
		}
		info, statErr := os.Stat(path)
		if statErr != nil {
			continue
		}
		fileSize := info.Size()
		fileModNano := info.ModTime().UnixNano()
		fileModTime := info.ModTime().UTC()

		engineUsageCacheMu.Lock()
		cached, hit := claudeFileCache[path]
		if hit && cached.size == fileSize && cached.modNano == fileModNano {
			usageFileCacheSeq++
			cached.lastAccess = usageFileCacheSeq
			claudeFileCache[path] = cached
			engineUsageCacheMu.Unlock()
		} else {
			engineUsageCacheMu.Unlock()
			byMsgID := make(map[string]msgUsage)
			var anonymous []msgUsage
			cached = claudeUsageFileCacheEntry{size: fileSize, modNano: fileModNano}

			_ = readJSONLBoundedTailFiltered(path, maxUsageFileReadBytes, claudeUsageLineFilter, func(obj map[string]any) {
				ts := parseTimestampAny(obj["timestamp"])
				if ts.IsZero() {
					ts = fileModTime
				}
				if ts.After(cached.latestUpdate) {
					cached.latestUpdate = ts
				}

				msg, _ := obj["message"].(map[string]any)
				var usageMap map[string]any
				if msg != nil {
					usageMap, _ = msg["usage"].(map[string]any)
				}
				if usageMap == nil {
					usageMap, _ = obj["usage"].(map[string]any)
				}

				var tok int64
				if usageMap != nil {
					tok = extractInt64(usageMap, "input_tokens", "tokens_in") +
						extractInt64(usageMap, "cache_creation_input_tokens") +
						extractInt64(usageMap, "cache_read_input_tokens") +
						extractInt64(usageMap, "output_tokens", "tokens_out")
				}

				cost := extractFloat64(obj, "costUSD", "cost_usd", "total_cost_usd")
				if cost == 0 && msg != nil {
					cost = extractFloat64(msg, "costUSD", "cost_usd", "total_cost_usd")
				}
				if cost == 0 && usageMap != nil {
					cost = extractFloat64(usageMap, "costUSD", "cost_usd", "total_cost_usd")
				}

				if tok == 0 && cost == 0 {
					return
				}

				msgID := ""
				if msg != nil {
					msgID = extractString(msg, "id")
				}
				if msgID == "" {
					msgID = extractString(obj, "requestId", "request_id")
				}

				entry := msgUsage{ts: ts, tokens: tok, cost: cost}
				if msgID == "" {
					anonymous = append(anonymous, entry)
					return
				}
				prev, exists := byMsgID[msgID]
				if !exists || entry.tokens >= prev.tokens {
					if entry.cost == 0 {
						entry.cost = prev.cost
					}
					if entry.ts.IsZero() {
						entry.ts = prev.ts
					}
					byMsgID[msgID] = entry
				}
			})

			cached.events = make([]claudeUsageEntry, 0, len(byMsgID)+len(anonymous))
			for _, u := range byMsgID {
				if !u.ts.IsZero() {
					cached.events = append(cached.events, claudeUsageEntry{ts: u.ts, tokens: u.tokens, cost: u.cost})
				}
			}
			for _, u := range anonymous {
				if !u.ts.IsZero() {
					cached.events = append(cached.events, claudeUsageEntry{ts: u.ts, tokens: u.tokens, cost: u.cost})
				}
			}

			engineUsageCacheMu.Lock()
			if len(claudeFileCache) >= maxUsagePerFileEntries {
				var oldestPath string
				var oldestSeq int64
				for k, v := range claudeFileCache {
					if oldestPath == "" || v.lastAccess < oldestSeq {
						oldestPath = k
						oldestSeq = v.lastAccess
					}
				}
				if oldestPath != "" {
					delete(claudeFileCache, oldestPath)
				}
			}
			usageFileCacheSeq++
			cached.lastAccess = usageFileCacheSeq
			claudeFileCache[path] = cached
			engineUsageCacheMu.Unlock()
		}

		if cached.latestUpdate.After(latestUpdated) {
			latestUpdated = cached.latestUpdate
		}
		for _, u := range cached.events {
			if !u.ts.Before(cutoff7d) {
				sum.Tokens7d += u.tokens
				sum.Cost7dUSD += u.cost
				sum.Requests7d++
			}
			if !u.ts.Before(cutoff24h) {
				sum.Tokens24h += u.tokens
				sum.Requests24h++
			}
		}
	}

	if !latestUpdated.IsZero() {
		sum.UpdatedAt = latestUpdated.UTC()
	}
	if sum.Cost7dUSD > 0 {
		sum.Cost7dUSD = math.Round(sum.Cost7dUSD*1_000_000) / 1_000_000
	}
	if len(files) > 0 || sum.Requests7d > 0 || claudeConfigFileExists(claudeHome) {
		sum.Status = "ok"
	}
	return sum
}

func claudeConfigFileExists(claudeHome string) bool {
	candidates := []string{
		filepath.Join(claudeHome, ".claude.json"),
	}
	if strings.EqualFold(filepath.Base(filepath.Clean(claudeHome)), ".claude") {
		candidates = append(candidates, filepath.Join(filepath.Dir(filepath.Clean(claudeHome)), ".claude.json"))
	}
	for _, p := range candidates {
		if info, err := os.Stat(p); err == nil && !info.IsDir() {
			return true
		}
	}
	return false
}

func extractCodexRateLimits(obj map[string]any) map[string]any {
	if rl, ok := obj["rate_limits"].(map[string]any); ok && hasRateLimitWindow(rl) {
		return rl
	}
	if payload, ok := obj["payload"].(map[string]any); ok {
		if rl, ok := payload["rate_limits"].(map[string]any); ok && hasRateLimitWindow(rl) {
			return rl
		}
		if info, ok := payload["info"].(map[string]any); ok {
			if rl, ok := info["rate_limits"].(map[string]any); ok && hasRateLimitWindow(rl) {
				return rl
			}
		}
	}
	return nil
}

func hasRateLimitWindow(rl map[string]any) bool {
	if rl == nil {
		return false
	}
	_, hasPrimary := rl["primary"].(map[string]any)
	_, hasSecondary := rl["secondary"].(map[string]any)
	return hasPrimary || hasSecondary
}

func parseCodexRateLimitWindow(win map[string]any, fallbackLabel string) *protocol.EngineQuotaWindow {
	if win == nil {
		return nil
	}
	usedPct, ok := extractAnyFloat64(win, "used_percent", "used_pct")
	if !ok {
		if remPct, rok := extractAnyFloat64(win, "remaining_percent", "remaining_pct"); rok {
			usedPct = 100 - remPct
			ok = true
		}
	}
	if !ok {
		return nil
	}

	used := clampPct(int(math.Round(usedPct)))
	rem := 100 - used

	label := fallbackLabel
	if mins := extractInt64(win, "window_minutes"); mins > 0 {
		label = formatRateLimitWindowLabel(mins, fallbackLabel)
	}

	resetStr := formatRateLimitResetTime(win["resets_at"])
	return &protocol.EngineQuotaWindow{
		Label:        label,
		RemainingPct: &rem,
		UsedPct:      &used,
		ResetTime:    resetStr,
	}
}

func formatRateLimitWindowLabel(windowMinutes int64, fallback string) string {
	switch {
	case windowMinutes == 10080:
		return "Weekly"
	case windowMinutes > 0 && windowMinutes%1440 == 0:
		return fmt.Sprintf("%dd", windowMinutes/1440)
	case windowMinutes > 0 && windowMinutes%60 == 0:
		return fmt.Sprintf("%dh", windowMinutes/60)
	case windowMinutes > 0:
		return fmt.Sprintf("%dm", windowMinutes)
	default:
		return fallback
	}
}

func formatRateLimitResetTime(raw any) string {
	if raw == nil {
		return ""
	}
	switch v := raw.(type) {
	case string:
		return strings.TrimSpace(v)
	default:
		ts := parseTimestampAny(v)
		if !ts.IsZero() {
			return ts.UTC().Format(time.RFC3339)
		}
	}
	return ""
}

func extractCodexTokenCount(m map[string]any) int64 {
	if m == nil {
		return 0
	}
	if total := extractInt64(m, "total_tokens"); total > 0 {
		return total
	}
	return extractInt64(m, "input_tokens", "tokens_in") + extractInt64(m, "output_tokens", "tokens_out")
}

func extractAnyFloat64(m map[string]any, keys ...string) (float64, bool) {
	for _, k := range keys {
		v, ok := m[k]
		if !ok || v == nil {
			continue
		}
		switch x := v.(type) {
		case float64:
			return x, true
		case int64:
			return float64(x), true
		case int:
			return float64(x), true
		}
	}
	return 0, false
}

func buildRemainingQuotaWindow(label string, remaining int, resetTime string) *protocol.EngineQuotaWindow {
	rem := clampPct(remaining)
	used := 100 - rem
	return &protocol.EngineQuotaWindow{
		Label:        label,
		RemainingPct: &rem,
		UsedPct:      &used,
		ResetTime:    strings.TrimSpace(resetTime),
	}
}

func clampPct(v int) int {
	if v < 0 {
		return 0
	}
	if v > 100 {
		return 100
	}
	return v
}

func codexUsageLineFilter(line []byte) bool {
	return bytes.Contains(line, []byte("token_count")) ||
		bytes.Contains(line, []byte("rate_limits")) ||
		bytes.Contains(line, []byte("turn.completed")) ||
		bytes.Contains(line, []byte("total_token_usage"))
}

func claudeUsageLineFilter(line []byte) bool {
	return bytes.Contains(line, []byte(`"usage"`)) ||
		bytes.Contains(line, []byte("input_tokens")) ||
		bytes.Contains(line, []byte("costUSD")) ||
		bytes.Contains(line, []byte("cost_usd"))
}

func readJSONLBoundedTail(path string, maxBytes int64, fn func(map[string]any)) error {
	return readJSONLBoundedTailFiltered(path, maxBytes, nil, fn)
}

func readJSONLBoundedTailFiltered(path string, maxBytes int64, filter func([]byte) bool, fn func(map[string]any)) error {
	f, err := os.Open(path)
	if err != nil {
		return err
	}
	defer f.Close()

	info, err := f.Stat()
	if err != nil {
		return err
	}
	size := info.Size()
	skipPartialFirstLine := false
	if maxBytes > 0 && size > maxBytes {
		if _, err := f.Seek(size-maxBytes, io.SeekStart); err != nil {
			return err
		}
		skipPartialFirstLine = true
	}

	reader := bufio.NewReaderSize(f, 64*1024)
	if skipPartialFirstLine {
		_, _ = reader.ReadBytes('\n')
	}

	for {
		line, readErr := reader.ReadBytes('\n')
		if len(line) > 0 && len(line) <= maxUsageLineScanBytes {
			trimmed := bytes.TrimSpace(line)
			if len(trimmed) > 0 && (filter == nil || filter(trimmed)) {
				var obj map[string]any
				if err := json.Unmarshal(trimmed, &obj); err == nil && obj != nil {
					fn(obj)
				}
			}
		}
		if readErr != nil {
			if errors.Is(readErr, io.EOF) {
				return nil
			}
			return readErr
		}
	}
}
