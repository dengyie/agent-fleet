"""Fleet-level agent profile registry — single source of truth for agent families.

Mirrors report_schema.py / session_schema.py: stdlib-only, importable by both
hub/ and tools/ without Flask or CLI dependencies.  The runner falls back to
these defaults when a machine's runner.yaml omits a family; the hub and probe
derive their canonical agent-type lists from here.
"""
from __future__ import annotations

from dataclasses import dataclass

DEFAULT_TIMEOUT_S = 1800


@dataclass(frozen=True)
class Profile:
    family: str                              # canonical family id (adapter/connector key)
    default_command: tuple[str, ...] | None  # argv template with {instruction}
    default_timeout_s: int = DEFAULT_TIMEOUT_S
    executable: bool = True                  # has a runner adapter (tools/adapters)
    observable: bool = True                  # probe/connector knows it (report_schema)
    pattern: str | None = None               # generic process match (generic only)
    # Exact process basenames that identify the family (discovery classification).
    # Only for families recognizable by precise basename; ``generic`` keeps its
    # substring ``pattern`` and must NOT be listed here.
    basenames: tuple[str, ...] = ()
    # Native session transcript location (profile-driven discovery fallback for
    # families without a dedicated resolver; codex/claude_code keep theirs).
    native_session_root: str | None = None   # e.g. "~/.pi/agent/sessions"
    native_session_depth: int = 2            # os.walk depth covering the layout
    # Native resume capabilities (supervisor).  ``native_resume``: the CLI can
    # take a follow-up turn on its own native session (supervisor builds a
    # family resume argv and stamps ``resume`` on attach with a native path).
    # ``resume_verifiable``: without an explicit claim, resume may be proven by
    # probing the attached exe (tools.session.probe verify_resume).
    # ``resume_by_session_path``: the resume token is the native session file
    # path rather than an id parsed from it (pi ``--session <path>``).
    native_resume: bool = False
    resume_verifiable: bool = False
    resume_by_session_path: bool = False
    # tools.session.probe keys families by CLI name; set only where that key
    # differs from ``family`` (claude_code is probed as ``claude``).
    probe_family: str | None = None
    # Declarative support only: runtime identity and admission still prove use.
    runner_resume_only: bool = False
    model_protocol: str | None = None
    # Local terminal entrypoint; deliberately distinct from batch/print argv.
    interactive_terminal: bool = False
    interactive_command: tuple[str, ...] | None = None
    interactive_value_options: tuple[str, ...] = ()
    interactive_switches: tuple[str, ...] = ()


PROFILES: dict[str, Profile] = {
    # --approve-for-me 自带 workspace-write sandbox，勿再传显式 --sandbox
    # （codex-cli 0.147.0 起两者互斥）。
    "codex": Profile("codex", (
        "codex", "exec", "--approve-for-me",
        "--json", "{instruction}"),
        basenames=("codex", "codex-cli", "codex.js"),
        native_session_root="~/.codex/sessions", native_session_depth=3,
        native_resume=True, resume_verifiable=True, model_protocol="responses",
        interactive_terminal=True, interactive_command=("codex",),
        interactive_value_options=("--model", "-m", "--sandbox", "-s", "--ask-for-approval", "-a"),
        interactive_switches=("--no-alt-screen", "--approve-for-me", "--full-auto")),
    "claude_code": Profile("claude_code", ("claude", "-p", "--verbose",
        "--output-format", "stream-json", "{instruction}"),
        basenames=("claude",),
        native_session_root="~/.claude/projects", native_session_depth=2,
        native_resume=True, resume_verifiable=True, probe_family="claude", model_protocol="anthropic",
        interactive_terminal=True, interactive_command=("claude",),
        interactive_value_options=("--model", "--permission-mode", "--effort"),
        interactive_switches=("--verbose",)),
    "hermes": Profile("hermes", None, basenames=("hermes",), native_resume=True, runner_resume_only=True,
        interactive_terminal=True, interactive_command=("hermes",),
        interactive_value_options=("--model",)),
    "pi": Profile("pi", ("pi", "--print", "--mode", "json", "{instruction}"),
        basenames=("pi",),
        native_session_root="~/.pi/agent/sessions",
        native_session_depth=2,
        native_resume=True, resume_by_session_path=True,
        interactive_terminal=True, interactive_command=("pi",),
        interactive_value_options=("--model", "--thinking")),
    # ZCode CLI 非交互 print 模式（-p/--print）。桌面版内嵌 zcode.cjs 的机器
    # 没有 `zcode` shim，runner.yaml 需按本机覆盖 command（如
    # ["node", "<...>/resources/glm/zcode.cjs", "-p", "{instruction}"]）；
    # basenames 覆盖 shim（zcode）与脚本直跑（zcode.cjs）两种进程形态，
    # 会话元数据在 ~/.zcode/cli/rollout（平铺 model-io-sess_*.jsonl）。
    "zcode": Profile("zcode", ("zcode", "--json", "-p", "{instruction}"),
        basenames=("zcode", "zcode.cjs"),
        native_session_root="~/.zcode/cli/rollout",
        native_session_depth=1, native_resume=True, runner_resume_only=True,
        interactive_terminal=True, interactive_command=("zcode",),
        interactive_value_options=("--model",)),
    "agy": Profile("agy", ("agy", "acp"),
        basenames=("agy",), native_resume=True, runner_resume_only=True,
        native_session_root="~/.gemini/antigravity-cli/conversations", native_session_depth=1,
        interactive_terminal=True, interactive_command=("agy",),
        interactive_value_options=("--model", "--effort", "--mode", "--agent",
                                   "--conversation", "--resume", "-r"),
        interactive_switches=("--continue", "-c", "--remote-control")),
    "generic": Profile(
        "generic", None, executable=False,
        pattern="claude|codex|astrbot|openclaw|opencode|aider",
    ),
}

EXECUTABLE_AGENT_TYPES = tuple(k for k, p in PROFILES.items() if p.executable)
OBSERVABLE_AGENT_TYPES = tuple(PROFILES)
NATIVE_RESUME_AGENT_TYPES = tuple(
    k for k, p in PROFILES.items() if p.native_resume)
RESUME_VERIFIABLE_AGENT_TYPES = tuple(
    k for k, p in PROFILES.items() if p.resume_verifiable)
SESSION_PATH_RESUME_AGENT_TYPES = tuple(
    k for k, p in PROFILES.items() if p.resume_by_session_path)
# RESUME_VERIFIABLE_AGENT_TYPES under tools.session.probe family keys.
RESUME_VERIFIABLE_PROBE_FAMILIES = tuple(
    p.probe_family or k for k, p in PROFILES.items() if p.resume_verifiable)


def canonical_family(value: str | None) -> str | None:
    """Normalize the historical probe/capture alias; unknown families stay unknown."""
    return "claude_code" if value == "claude" else value


def is_executable(agent_type: str) -> bool:
    profile = PROFILES.get(agent_type)
    return bool(profile and profile.executable)


def default_command(agent_type: str) -> tuple[str, ...] | None:
    profile = PROFILES.get(agent_type)
    return profile.default_command if profile else None


def profile_basenames(agent_type: str) -> tuple[str, ...]:
    """Exact process basenames for a family (empty for ``generic``/unknown)."""
    profile = PROFILES.get(agent_type)
    return profile.basenames if profile else ()


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "EXECUTABLE_AGENT_TYPES",
    "NATIVE_RESUME_AGENT_TYPES",
    "OBSERVABLE_AGENT_TYPES",
    "PROFILES",
    "Profile",
    "RESUME_VERIFIABLE_AGENT_TYPES",
    "RESUME_VERIFIABLE_PROBE_FAMILIES",
    "SESSION_PATH_RESUME_AGENT_TYPES",
    "canonical_family",
    "default_command",
    "is_executable",
    "profile_basenames",
]
