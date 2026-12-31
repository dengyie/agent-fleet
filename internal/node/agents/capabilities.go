package agents

import (
	"context"
	"flag"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
	"unicode/utf8"

	"github.com/dengyie/agent-fleet/internal/node/procutil"
	"github.com/dengyie/agent-fleet/internal/protocol"
)

const (
	capabilityProbeTimeout        = 2 * time.Second
	capabilityProbeTimeoutWindows = 5 * time.Second
	capabilityMaxOutputBytes      = 4096
	capabilityMaxVersionLen       = 64

	brokerDisabledReason = "Managed file/terminal capability broker is not enabled; execution delegates to local CLI sandbox"
	brokerEnabledReason  = "Node-owned bounded interactive PTY broker enabled"
	activeSteerReason    = "Live stdin steering supported on bidirectional stream-json turns; one-shot turns fall back to priority queue"
	missingBinaryReason  = "CLI binary not detected on node"
)

// AllT3CapabilityDimensions lists the 17 canonical T3 capability ledger dimensions.
var AllT3CapabilityDimensions = []string{
	"native_terminal",
	"slot_isolation",
	"exact_resume",
	"streaming_text",
	"tool_timeline",
	"permission_approval",
	"generic_question",
	"active_steer",
	"cancel_interrupt",
	"model_mode_control",
	"usage_cost",
	"plan_checkpoint",
	"subagent_background",
	"per_turn_diff",
	"file_broker",
	"terminal_broker",
	"capture_quality",
}

func resolveEngineBinary(engine protocol.Engine) (string, bool) {
	switch engine {
	case protocol.EngineAGY:
		return ResolveAGYBinary(), true
	case protocol.EngineClaudeCode:
		return resolveBinary("AGF_CLAUDE_BIN", "claude"), true
	case protocol.EngineCodex:
		return resolveBinary("AGF_CODEX_BIN", "codex"), true
	case protocol.EngineZCode:
		return resolveBinary("AGF_ZCODE_BIN", "zcode"), true
	case protocol.EngineHermes:
		return resolveBinary("AGF_HERMES_BIN", "hermes"), true
	case protocol.EnginePi:
		return resolveBinary("AGF_PI_BIN", "pi"), true
	default:
		return "", false
	}
}

func isSelfTestBinary(resolvedPath string) bool {
	if strings.TrimSpace(resolvedPath) == "" {
		return false
	}
	cleanResolved := filepath.Clean(resolvedPath)
	resolvedInfo, resolvedErr := os.Stat(cleanResolved)

	for _, selfCandidate := range []string{os.Args[0], executablePath()} {
		if strings.TrimSpace(selfCandidate) == "" {
			continue
		}
		cleanSelf := filepath.Clean(selfCandidate)
		if strings.EqualFold(cleanResolved, cleanSelf) {
			return true
		}
		if resolvedErr == nil {
			if selfInfo, err := os.Stat(cleanSelf); err == nil && os.SameFile(resolvedInfo, selfInfo) {
				return true
			}
		}
	}
	return isGoTestBinaryPath(cleanResolved)
}

func isGoTestBinaryPath(path string) bool {
	lower := strings.ToLower(filepath.Base(strings.TrimSpace(path)))
	return strings.HasSuffix(lower, ".test") || strings.HasSuffix(lower, ".test.exe")
}

// isRunningInGoTest reports whether the current process is a `go test` binary.
// Uses flag.Lookup("test.v") rather than importing "testing" in production code,
// with a binary-name fallback for go test executables.
func isRunningInGoTest() bool {
	if flag.Lookup("test.v") != nil {
		return true
	}
	return isGoTestBinaryPath(os.Args[0]) || isGoTestBinaryPath(executablePath())
}

func executablePath() string {
	p, err := os.Executable()
	if err != nil {
		return ""
	}
	return p
}

func inTestHelperEnvironment() bool {
	return os.Getenv("GO_WANT_HELPER_PROCESS") == "1" ||
		os.Getenv("AGF_TEST_HELPER_MODE") == "1" ||
		os.Getenv("AGF_SERVICE_TEST_HELPER") == "1"
}

type versionProbeCacheEntry struct {
	size            int64
	modTimeUnixNano int64
	version         string
}

var (
	versionProbeCacheMu sync.RWMutex
	versionProbeCache   = make(map[string]versionProbeCacheEntry)
)

func engineProbeTimeout() time.Duration {
	if runtime.GOOS == "windows" {
		return capabilityProbeTimeoutWindows
	}
	return capabilityProbeTimeout
}

func versionProbeCacheKey(resolvedPath string) string {
	clean := filepath.Clean(resolvedPath)
	if abs, err := filepath.Abs(clean); err == nil {
		clean = abs
	}
	if runtime.GOOS == "windows" {
		return strings.ToLower(clean)
	}
	return clean
}

// ProbeEngineVersion checks whether engine's CLI binary is present and executable on the host
// and safely probes `<bin> --version` (2s timeout on Unix, 5s on Windows), caching non-empty
// results by binary file fingerprint (path, size, modtime) and returning a redacted version string.
func ProbeEngineVersion(ctx context.Context, engine protocol.Engine) (installed bool, version string) {
	bin, ok := resolveEngineBinary(engine)
	if !ok || strings.TrimSpace(bin) == "" {
		return false, ""
	}
	resolvedPath, err := exec.LookPath(bin)
	if err != nil || strings.TrimSpace(resolvedPath) == "" {
		return false, ""
	}
	info, statErr := os.Stat(resolvedPath)
	if statErr != nil || info.IsDir() {
		return false, ""
	}

	allowHelperProbe := os.Getenv("AGF_TEST_VERSION_PROBE") == "1"
	if isSelfTestBinary(resolvedPath) {
		if !(os.Getenv("GO_WANT_HELPER_PROCESS") == "1" && allowHelperProbe) {
			return true, ""
		}
	} else if inTestHelperEnvironment() && !allowHelperProbe {
		return true, ""
	}

	cacheKey := versionProbeCacheKey(resolvedPath)
	size := info.Size()
	modTime := info.ModTime().UnixNano()
	// AGF_TEST_VERSION_PROBE=1 bypasses the file-fingerprint cache to avoid cross-test
	// interference when tests reuse the os.Args[0] helper binary with changing env vars.
	if !allowHelperProbe {
		versionProbeCacheMu.RLock()
		entry, cached := versionProbeCache[cacheKey]
		versionProbeCacheMu.RUnlock()
		if cached && entry.size == size && entry.modTimeUnixNano == modTime && entry.version != "" {
			return true, entry.version
		}
	}

	if ctx == nil {
		ctx = context.Background()
	}
	probeCtx, cancel := context.WithTimeout(ctx, engineProbeTimeout())
	defer cancel()

	cmd := exec.CommandContext(probeCtx, resolvedPath, "--version")
	procutil.HideConsoleWindow(cmd)
	cmd.Stdin = nil
	stdoutBuf := &cappedBuffer{limit: capabilityMaxOutputBytes}
	stderrBuf := &cappedBuffer{limit: capabilityMaxOutputBytes}
	cmd.Stdout = stdoutBuf
	cmd.Stderr = stderrBuf

	runErr := cmd.Run()
	if probeCtx.Err() != nil {
		return true, ""
	}

	raw := strings.TrimSpace(stdoutBuf.String())
	if raw == "" {
		raw = strings.TrimSpace(stderrBuf.String())
	}
	if raw == "" && runErr != nil {
		return true, ""
	}

	ver := sanitizeProbedVersion(raw, resolvedPath)
	if !allowHelperProbe {
		versionProbeCacheMu.Lock()
		if ver != "" {
			versionProbeCache[cacheKey] = versionProbeCacheEntry{
				size:            size,
				modTimeUnixNano: modTime,
				version:         ver,
			}
		} else {
			delete(versionProbeCache, cacheKey)
		}
		versionProbeCacheMu.Unlock()
	}
	return true, ver
}

func sanitizeProbedVersion(raw, resolvedPath string) string {
	clean := stripANSI(raw)
	var firstLine string
	for _, line := range strings.Split(strings.ReplaceAll(clean, "\r\n", "\n"), "\n") {
		trimmed := strings.TrimSpace(line)
		if trimmed != "" {
			firstLine = trimmed
			break
		}
	}
	if firstLine == "" {
		return ""
	}

	if resolvedPath != "" {
		firstLine = strings.ReplaceAll(firstLine, resolvedPath, "")
		firstLine = strings.ReplaceAll(firstLine, filepath.Dir(resolvedPath), "")
	}

	fields := strings.Fields(firstLine)
	kept := make([]string, 0, len(fields))
	for _, tok := range fields {
		if looksLikeHostPathToken(tok) {
			continue
		}
		kept = append(kept, tok)
	}
	if len(kept) == 0 {
		return ""
	}

	joined := protocol.RedactText(strings.Join(kept, " "))
	joined = strings.TrimSpace(joined)
	if len(joined) <= capabilityMaxVersionLen {
		return joined
	}

	cut := capabilityMaxVersionLen
	for cut > 0 && !utf8.RuneStart(joined[cut]) {
		cut--
	}
	return strings.TrimSpace(joined[:cut])
}

func looksLikeHostPathToken(tok string) bool {
	s := strings.Trim(tok, `"'()[]{},;`)
	if s == "" {
		return false
	}
	if strings.HasPrefix(s, "/") || strings.HasPrefix(s, "~/") || strings.HasPrefix(s, `\`) {
		return true
	}
	if len(s) >= 3 && ((s[0] >= 'A' && s[0] <= 'Z') || (s[0] >= 'a' && s[0] <= 'z')) && s[1] == ':' && (s[2] == '\\' || s[2] == '/') {
		return true
	}
	return false
}

func engineWireProtocol(engine protocol.Engine) string {
	switch engine {
	case protocol.EngineAGY:
		return "acp"
	case protocol.EngineClaudeCode:
		return "stream_json"
	case protocol.EngineCodex:
		return "jsonl"
	default:
		return "cli"
	}
}

// BuildEngineCapabilityEntry constructs a truthful 17-dimension capability ledger entry for engine.
func BuildEngineCapabilityEntry(engine protocol.Engine, installed bool, version string) protocol.EngineCapabilityEntry {
	return BuildEngineCapabilityEntryWithBroker(engine, installed, version, false)
}

// BuildEngineCapabilityEntryWithBroker constructs a truthful 17-dimension capability ledger
// entry for engine, reflecting whether the node-owned interactive terminal broker is enabled.
func BuildEngineCapabilityEntryWithBroker(engine protocol.Engine, installed bool, version string, terminalBrokerEnabled bool) protocol.EngineCapabilityEntry {
	caps := make(map[string]protocol.CapabilityEvidence, len(AllT3CapabilityDimensions))

	if !installed {
		for _, dim := range AllT3CapabilityDimensions {
			if dim == "file_broker" || dim == "terminal_broker" {
				caps[dim] = protocol.CapabilityEvidence{
					Status: protocol.CapUnsupported,
					Source: "adapter_contract",
					Reason: brokerDisabledReason,
				}
				continue
			}
			caps[dim] = protocol.CapabilityEvidence{
				Status: protocol.CapUnsupported,
				Source: "binary_probe",
				Reason: missingBinaryReason,
			}
		}
		return protocol.EngineCapabilityEntry{
			Engine:       engine,
			Installed:    false,
			Version:      "",
			Protocol:     engineWireProtocol(engine),
			Capabilities: caps,
			CheckedAt:    time.Now().UTC(),
		}
	}

	// Base truthful adapter contract for implemented local CLI engines.
	setEvidence := func(dim string, status protocol.CapabilityStatus, source, reason string) {
		caps[dim] = protocol.CapabilityEvidence{
			Status: status,
			Source: source,
			Reason: reason,
		}
	}

	setEvidence("file_broker", protocol.CapUnsupported, "adapter_contract", brokerDisabledReason)
	if terminalBrokerEnabled {
		setEvidence("terminal_broker", protocol.CapSupported, "adapter_contract", brokerEnabledReason)
	} else {
		setEvidence("terminal_broker", protocol.CapUnsupported, "adapter_contract", brokerDisabledReason)
	}

	switch engine {
	case protocol.EngineAGY:
		setEvidence("native_terminal", protocol.CapSupported, "adapter_contract", "Interactive agy CLI available for native terminal execution")
		setEvidence("slot_isolation", protocol.CapSupported, "adapter_contract", agySlotIsolationReason())
		setEvidence("exact_resume", protocol.CapSupported, "adapter_contract", "Persistent t3code-mode ACP session/resume with exact native session identity")
		setEvidence("streaming_text", protocol.CapSupported, "adapter_contract", "Streams agent_message_chunk and agent_thought_chunk over persistent ACP JSON-RPC")
		setEvidence("tool_timeline", protocol.CapSupported, "adapter_contract", "Normalizes ACP tool_call/tool_call_update with non-zero exitCode repair and client read repair")
		setEvidence("permission_approval", protocol.CapPartial, "adapter_contract", "Manager confirm-mode and ACP permission handling are implemented; installed vendor wire acceptance remains separate")
		setEvidence("generic_question", protocol.CapPartial, "adapter_contract", "Handles ACP interaction questions and elicitation forms through the Hub question flow; installed vendor wire acceptance remains separate")
		setEvidence("active_steer", protocol.CapSupported, "adapter_contract", "Mid-turn concurrent ACP session/prompt steering on agy >= 1.5.0 with queue fallback")
		setEvidence("cancel_interrupt", protocol.CapSupported, "adapter_contract", "Supports ACP session/cancel with graceful prompt wait and process tree cleanup")
		setEvidence("model_mode_control", protocol.CapSupported, "adapter_contract", "Live ACP session configuration and model/mode mapping")
		setEvidence("usage_cost", protocol.CapSupported, "adapter_contract", "Captures ACP usage_update tokens/cost")
		setEvidence("plan_checkpoint", protocol.CapSupported, "adapter_contract", "Converts ACP plan updates into per-turn timeline")
		setEvidence("subagent_background", protocol.CapSupported, "adapter_contract", "Classifies native subagent launches and tracks detached child work")
		setEvidence("per_turn_diff", protocol.CapSupported, "adapter_contract", "Captures bounded git diff with capture_state per turn")
		setEvidence("file_broker", protocol.CapPartial, "adapter_contract", "Serves workspace-contained read-only ACP fs/read_text_file")
		setEvidence("capture_quality", protocol.CapPartial, "adapter_contract", "Live persistent ACP turns capture full stream; discovery uses bounded summaries")

	case protocol.EngineClaudeCode:
		setEvidence("native_terminal", protocol.CapSupported, "adapter_contract", "Interactive claude CLI available for native terminal execution")
		setEvidence("slot_isolation", protocol.CapUnsupported, "adapter_contract", "Isolated multi-slot HOME/ACL accounts are only implemented for AGY")
		setEvidence("exact_resume", protocol.CapSupported, "adapter_contract", "Supports --resume with native Claude session ID")
		setEvidence("streaming_text", protocol.CapSupported, "adapter_contract", "Streams partial text_delta and assistant messages over stream-json")
		setEvidence("tool_timeline", protocol.CapSupported, "adapter_contract", "Emits tool_call and tool_result transcript events")
		setEvidence("permission_approval", protocol.CapSupported, "adapter_contract", "Supports manager confirm-mode pre-approval and Claude SDK can_use_tool control requests")
		setEvidence("generic_question", protocol.CapPartial, "adapter_contract", "Supports single-question Claude SDK AskUserQuestionPermissionDialog requests; other dialog kinds and multi-question requests are cancelled")
		setEvidence("active_steer", protocol.CapPartial, "adapter_contract", activeSteerReason)
		setEvidence("cancel_interrupt", protocol.CapSupported, "adapter_contract", "Supports context cancellation and session.stop interruption")
		setEvidence("model_mode_control", protocol.CapSupported, "adapter_contract", "Supports --model flag and manager confirm/ask mode controls")
		setEvidence("usage_cost", protocol.CapSupported, "adapter_contract", "Extracts token usage including cache tokens and total_cost_usd")
		setEvidence("plan_checkpoint", protocol.CapSupported, "adapter_contract", "Collects plan_update/todo/checkpoint events into per-turn timeline")
		setEvidence("subagent_background", protocol.CapSupported, "adapter_contract", "Collects subagent_event and background_task updates into per-turn timeline")
		setEvidence("per_turn_diff", protocol.CapSupported, "adapter_contract", "Captures bounded git diff with capture_state per turn")
		setEvidence("capture_quality", protocol.CapPartial, "adapter_contract", "Live stream-json turns capture full output; JSONL discovery uses bounded summaries")

	case protocol.EngineCodex:
		setEvidence("native_terminal", protocol.CapSupported, "adapter_contract", "Interactive codex CLI available for native terminal execution")
		setEvidence("slot_isolation", protocol.CapUnsupported, "adapter_contract", "Isolated multi-slot HOME/ACL accounts are only implemented for AGY")
		setEvidence("exact_resume", protocol.CapSupported, "adapter_contract", "Supports codex exec resume <thread_id> --json")
		setEvidence("streaming_text", protocol.CapSupported, "adapter_contract", "Streams item.updated deltas and item.completed messages over JSONL")
		setEvidence("tool_timeline", protocol.CapSupported, "adapter_contract", "Emits tool_call and tool_result for command_execution, mcp_tool_call, and file_change items")
		setEvidence("permission_approval", protocol.CapPartial, "adapter_contract", "Supports confirm-mode pre-approval and stream approval hooks; codex exec --json is non-interactive by default")
		setEvidence("generic_question", protocol.CapPartial, "adapter_contract", "Supports stream question hooks when emitted; codex exec --json rarely emits interactive questions")
		setEvidence("active_steer", protocol.CapPartial, "adapter_contract", activeSteerReason)
		setEvidence("cancel_interrupt", protocol.CapSupported, "adapter_contract", "Supports context cancellation and session.stop interruption")
		setEvidence("model_mode_control", protocol.CapPartial, "adapter_contract", "Supports --model flag; mode/effort rely on manager controls and CLI defaults")
		setEvidence("usage_cost", protocol.CapPartial, "adapter_contract", "Reports input/output tokens on turn.completed; cost_usd depends on CLI event output")
		setEvidence("plan_checkpoint", protocol.CapPartial, "adapter_contract", "Normalizes plan/todo/checkpoint JSONL events when emitted by CLI")
		setEvidence("subagent_background", protocol.CapPartial, "adapter_contract", "Normalizes subagent/background_task JSONL events when emitted by CLI")
		setEvidence("per_turn_diff", protocol.CapSupported, "adapter_contract", "Captures bounded git diff with capture_state per turn")
		setEvidence("capture_quality", protocol.CapPartial, "adapter_contract", "Live JSONL turns capture streamed items; session discovery uses bounded summaries")

	case protocol.EngineZCode, protocol.EngineHermes:
		modelControlReason := "Supports --model flag"
		if engine == protocol.EngineZCode {
			modelControlReason = "Supports mode flags; --model is omitted for zcode CLI compatibility"
		}
		setEvidence("native_terminal", protocol.CapSupported, "adapter_contract", "Interactive CLI available for native terminal execution")
		setEvidence("slot_isolation", protocol.CapUnsupported, "adapter_contract", "Isolated multi-slot HOME/ACL accounts are only implemented for AGY")
		setEvidence("exact_resume", protocol.CapSupported, "adapter_contract", "Supports --resume with native session ID")
		setEvidence("streaming_text", protocol.CapSupported, "adapter_contract", "Streams assistant_delta and assistant_message JSON events")
		setEvidence("tool_timeline", protocol.CapSupported, "adapter_contract", "Emits tool_call and tool_result events")
		setEvidence("permission_approval", protocol.CapPartial, "adapter_contract", "Supports confirm-mode pre-approval and CLI stream approval hooks")
		setEvidence("generic_question", protocol.CapPartial, "adapter_contract", "Supports CLI stream question hooks when emitted")
		setEvidence("active_steer", protocol.CapPartial, "adapter_contract", activeSteerReason)
		setEvidence("cancel_interrupt", protocol.CapSupported, "adapter_contract", "Supports context cancellation and session.stop interruption")
		setEvidence("model_mode_control", protocol.CapPartial, "adapter_contract", modelControlReason)
		setEvidence("usage_cost", protocol.CapSupported, "adapter_contract", "Extracts input/output tokens and cost_usd from CLI JSON events")
		setEvidence("plan_checkpoint", protocol.CapPartial, "adapter_contract", "Normalizes plan/todo/checkpoint JSON events when emitted")
		setEvidence("subagent_background", protocol.CapPartial, "adapter_contract", "Normalizes subagent/background_task JSON events when emitted")
		setEvidence("per_turn_diff", protocol.CapSupported, "adapter_contract", "Captures bounded git diff with capture_state per turn")
		setEvidence("capture_quality", protocol.CapPartial, "adapter_contract", "Live CLI JSON turns capture streamed events; rollout discovery uses bounded summaries")

	case protocol.EnginePi:
		setEvidence("native_terminal", protocol.CapPartial, "adapter_contract", "Pi CLI binary detected; no headless Go adapter registered in node manager")
		for _, dim := range []string{
			"slot_isolation",
			"exact_resume",
			"streaming_text",
			"tool_timeline",
			"permission_approval",
			"generic_question",
			"active_steer",
			"cancel_interrupt",
			"model_mode_control",
			"usage_cost",
			"plan_checkpoint",
			"subagent_background",
			"per_turn_diff",
			"capture_quality",
		} {
			setEvidence(dim, protocol.CapUnsupported, "adapter_contract", "Pi adapter is not implemented in node agent manager")
		}
	}

	// Ensure every one of the 17 dimensions is populated.
	for _, dim := range AllT3CapabilityDimensions {
		if _, exists := caps[dim]; !exists {
			caps[dim] = protocol.CapabilityEvidence{
				Status: protocol.CapUnknown,
				Source: "adapter_contract",
				Reason: "Dimension not mapped",
			}
		}
	}

	return protocol.EngineCapabilityEntry{
		Engine:       engine,
		Installed:    true,
		Version:      protocol.RedactText(strings.TrimSpace(version)),
		Protocol:     engineWireProtocol(engine),
		Capabilities: caps,
		CheckedAt:    time.Now().UTC(),
	}
}

func agySlotIsolationReason() string {
	if runtime.GOOS == "windows" {
		return "Isolated slot homes enforced with owner-only NTFS ACL and reparse-point check"
	}
	return "Isolated slot homes enforced with private HOME (0700) and symlink check"
}
