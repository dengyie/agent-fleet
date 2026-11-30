# Agent Fleet CLI (`agf`) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Status, 2026-11-30:** Implemented and merged through PRs #155/#156. Main
`5d9f142542901f3120b30b60c9769faf5e69aa2a` passed Linux (9,465 tests, zero
skips), macOS (1,204 passed, 13 platform skips) and Windows (1,470 passed,
143 platform skips). Production and both signed node clients (`s45`) were
verified, including real PTY/ConPTY inert fixtures, lost-response recovery,
existing session authority and native history preservation. See the
[final acceptance evidence](2026-11-29-agent-fleet-cli-acceptance.md#2026-11-30-最终发布与生产验收).

Completed work was committed as the reviewed PRs above, rather than one commit
per original task. The unchecked items now represent actual remaining scope:
Agy terminal interaction, generation-bound local `--session-id` execution and
official vendor/model/OAuth acceptance. Their current bounded refusal and
fixture evidence must not be described as those features being implemented.

**Goal:** Provide a cross-platform `agf claude` style command that starts an allowlisted local Agent with the user's real terminal, records the same session in Agent Fleet, and exposes only the capabilities that can be proved by the native client and the existing Hub/Supervisor contracts.

**Architecture:** `agf` is a thin local launcher over the existing client release, Runner configuration, Supervisor ownership records, SessionBridge encrypted spool, and native history synchronizer. A small terminal adapter owns the PTY/ConPTY data plane while the existing Supervisor owns process identity and lifecycle; Hub remains a browser-authenticated control plane and never starts a local process, reads a node file, or receives a shell command. The first release uses PTY output as bounded best-effort live evidence and uses the provider's exact native transcript/ACP identity for durable messages and continuation; it never turns terminal text or a newest-file guess into native control authority.

**Tech Stack:** Python 3.10+, existing `fleet_core` process helpers, Flask/SQLite HTTP contracts, encrypted SessionBridge spool, POSIX `pty`/`termios`, Windows ConPTY through the existing Windows process boundary, static CLI wrappers, pytest and the existing macOS/Windows CI jobs. No third-party runtime dependency, RPC framework, broker, shell parser, or provider SDK is added.

## Global Constraints

- Preserve the dependency direction `hub -> fleet_core <- tools`; HTTP handlers never import terminal or vendor process code.
- Reuse existing `RunnerConfig`, `Supervisor`, `ControlClient`, `SessionBridge`, `NativeArchiveSync`, receipt store, and Hub cursor; do not add a second session database or event transport.
- `agf` resolves a family from the fixed `agent_profiles.py` registry and a node-local allowlisted command; it never accepts an executable path, shell string, environment secret, native database path, or arbitrary process ID from the terminal or browser.
- A managed launch requires the current directory to match a configured Runner project. `--mode local-only` is explicit and produces no Fleet session/control claim; an unregistered directory fails closed with a bounded error.
- Fleet authentication remains separated: capture uses the existing Runner-authenticated session ingestion path, while browser actions still require the operator/admin identity and signed Supervisor queue.
- The launcher never initiates Google/OAuth login, model discovery, external model calls, or provider account switching. Agy continues to use the existing explicit `agy acp` and account-profile contract.
- PTY/ConPTY bytes are bounded, redacted `source_record` events marked `best_effort`; visible native messages and tools come from exact transcripts. For native-bound web turns, worker stdout also remains source-only, and native transcripts alone emit normalized user/assistant/tool events.
- Message continuation requires an exact native identity and owned Supervisor process group. Lifecycle stop may use verified process ownership before native identity is available. Terminal text, process title, newest transcript file, equal message text, and vendor sequence numbers are never identity keys.
- Web follow-up never writes arbitrary stdin into a terminal. An active interactive session is `session_busy`; continuation is a separate exact-native resume operation after terminal ownership is confirmed closed. Terminal output is never used to infer an idle turn.
- All new files use UTF-8 without BOM. No real vendor CLI, OAuth flow, or external model is run by fixture tests or release verification.

## Product contract

The canonical user surface is:

```text
agf claude [AGF options] [--] [Claude Code options]
agf codex  [AGF options] [--] [Codex options]
agf agy    [AGF options] [--] [AGY options]
agf run <family> [AGF options] [--] [vendor options]

agf doctor [--json]
agf session show <session-id> [--json]
agf session stop <session-id>
```

`agf claude`, `agf codex`, and `agf agy` are aliases for `agf run <family>`. `--` ends Fleet options; the remaining arguments are validated provider options and are passed as individual argv values with `shell=False`. `agf` never concatenates a prompt or option string into a shell command.

The Agy alias currently returns `agy_acp_terminal_required` before spawn. Its
existing owned ACP worker and explicit account-login SOP remain separate.

The Fleet options are:

```text
--config PATH                 default ~/.config/agent-fleet/runner.yaml
--mode managed|local-only     default managed; local-only must be explicit
--project NAME                optional configured project name; otherwise cwd must match one project
--session-id ID               reserved; currently refuses native_session_unbound
--json                        machine-readable launcher receipt
--no-capture                  local-only alias; rejected with --mode managed
```

The launcher prints a bounded local receipt before handing the terminal to the Agent:

```json
{
  "ok": true,
  "phase": "started",
  "session_id": "runner_0123456789abcdef_cli_0123456789abcdef0123456789abcdef",
  "agent_family": "claude_code",
  "mode": "managed",
  "capture": "pending_native_identity",
  "agent_exit_code": null,
  "exit_code": null,
  "cwd_project": "agent-fleet"
}
```

The managed namespace is `runner_<machine-hash16>_cli_<hex32>`. Final receipts
have `phase="finished"`, preserve `agent_exit_code`, and report the effective
`exit_code`. Final `ok` requires code zero and no error reason. Capture failure
or an unconfirmed upload returns 74 only when the Agent exited zero; a nonzero
Agent result is retained. Signal exits map to `128 + signal` for the shell while
the original Agent signal result remains available. `--json` keeps final JSON
on stdout and sends startup receipts/terminal output to stderr.

`agf doctor` is read-only. It checks config parsing, project/cwd admission,
local executable resolution, terminal support, native storage roots, spool key
permissions, runtime receipt-file presence, and the current client release.
File presence is not process liveness. It does not start or probe an Agent
process, log in, open a browser, send a prompt, or modify settings.

## File map and interfaces

### New launcher and terminal package

`tools/agf.py` owns only CLI parsing and exit/error mapping. It exposes:

```python
def main(argv: Sequence[str] | None = None) -> int: ...
def build_parser() -> argparse.ArgumentParser: ...
```

`tools/interactive/__init__.py` is a package marker. `tools/interactive/launcher.py` owns the use case:

```python
@dataclass(frozen=True)
class LaunchRequest:
    family: str
    argv: tuple[str, ...]
    cwd: Path
    project: str
    mode: str
    session_id: str | None
    config_path: Path

@dataclass(frozen=True)
class LaunchReceipt:
    session_id: str | None
    family: str
    mode: str
    capture: str
    exit_code: int | None
    reason: str | None
    agent_exit_code: int | None

def launch(request: LaunchRequest, *, cfg, terminal, supervisor, capture, on_started=None) -> LaunchReceipt: ...
```

`tools/interactive/terminal.py` defines the platform-neutral terminal contract:

```python
class TerminalError(RuntimeError):
    def __init__(self, code: str): ...

class TerminalSession(Protocol):
    def spawn(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str], *, size: tuple[int, int]): ...
    def pump(self) -> int: ...
    def resize(self, size: tuple[int, int]) -> None: ...
    def interrupt(self) -> None: ...
    def terminate(self) -> None: ...
    def close(self) -> int: ...
```

`tools/interactive/posix_terminal.py` uses `pty.openpty`, `termios`, `tty`, `fcntl`, `select`, and `os.setsid`; it saves/restores the caller's terminal settings in `finally`, forwards stdin to the child master, forwards child output to stdout, handles `SIGWINCH`, and maps one Ctrl-C to the child process group. It never invokes a shell.

`tools/interactive/windows_terminal.py` uses the existing `fleet_core.process.windows_job.WindowsJob` and a small `ctypes` ConPTY adapter. It keeps the child in the owned Job Object, uses UTF-8 console reads/writes, writes ETX (`0x03`) to the owned ConPTY input for Ctrl-C, and verifies cleanup before releasing resources. It does not broadcast `CTRL_C_EVENT` to another console. If ConPTY is unavailable, managed mode returns `terminal_unsupported`; it does not silently downgrade to an untracked process. Full actual-Windows verification remains open.

`tools/interactive/provider_args.py` validates provider options against fixed family allowlists and the adapter's identity policy:

```python
def validate_provider_argv(family: str, args: Sequence[str], *, resume: bool = False) -> tuple[str, ...]: ...
```

It rejects unknown/abbreviated switches, attached short-option bypasses,
`--config`/home/profile overrides, credential flags, arbitrary executable
selectors and free-form resume/session selectors. The profile allowlists admit
reviewed model and permission/terminal options. Literal punctuation in prompts
is preserved as argv, including shell-looking code; it is never interpreted by
a shell. Argument limits are 128 items, 4096 characters per item and 32768 UTF-8
bytes in total. Errors are `invalid_provider_option` without original values.

`tools/interactive/capture.py` adapts a live terminal to the existing SessionBridge without duplicating upload logic:

```python
def open_capture(request: LaunchRequest, *, cfg, session_id: str,
                 process_group_id: str, terminal_kind: str) -> "InteractiveCapture": ...

class InteractiveCapture:
    def start(self) -> None: ...
    def prepare_native(self, identity) -> None: ...
    def emit_terminal(self, data: bytes) -> bool: ...
    def sync_native(self) -> None: ...
    def finish(self, exit_code: int, reason: str | None = None, *, resumable=False) -> None: ...
    def close(self) -> None: ...
```

Capture records `launch_origin=agf` and `terminal_kind=pty|conpty` through
RunnerCapture/SessionBridge. Incremental UTF-8 decoding retains complete logical
lines for redaction, capped at 16 Ki characters. An overlong line is discarded
in full through its newline and reports `policy_signal`/`source_overflow`; no
possibly secret suffix is emitted. PTY records remain best-effort source data.
Native identity is verified before native messages are admitted. Native JSONL
uses the existing 16 MiB line limit and 4 MiB pass budget; a complete-line read
may cross the pass boundary. Stable source-byte row event IDs and durable Hub
receipts handle checkpoint failure without duplicate public events. Identical
legitimate turns are preserved; text equality and timestamps are not dedupe keys.
Existing encrypted spool/ACK replay is reused with a 3-second upload/finish
budget, subject to in-flight transport completion.

### Existing files modified by the implementation

- `agent_profiles.py`: add a declarative `interactive_terminal` capability and provider argument policy; do not turn it into a process launcher.
- `tools/agent_command.py`, `tools/runner_config.py`: resolve separate interactive recipes and reuse existing execution environments; preserve batch `build_argv()` behavior.
- `tools/supervisor/handles.py`, `tools/supervisor/group_ops.py`, and `tools/supervisor/supervisor.py`: add `launch_interactive()`/`complete_interactive()` with opaque owner identity and private terminal handles; reuse existing manifest model.
- `tools/supervisor/control_client.py`, `native_resume.py`, `continuation_capture.py`: recover owner/continuation state, reject terminal stdin injection, and route native-bound web turns to transcript-only normalized messages while stdout remains source-only.
- `tools/session/bridge.py`, `runner_capture.py`, `sync.py`, and new `interactive_binding.py`: retain private exact binding and one native stream. Existing metadata extraction is reused.
- `hub/domain/session_access.py`, `hub/application/session_service.py`, and public DTO projection: recognize `runner_<machine-hash16>_cli_<hex32>` with persisted managed provenance and exact identity evidence. `allowed_actions` intersects current authority and observed capability.
- `session_schema.py`: add only bounded allowlisted metadata keys (`launch_origin`, `terminal_kind`, `native_identity_state`) and exact enum validation; no raw command, path, PID, terminal bytes, or credentials enter the public DTO.
- `hub/infrastructure/session_repository.py`: atomic schema 7 provenance/cursor migration, old-row safe defaults and corrupt/future-version refusal.
- `fleet_core/client_release.py`, client release tests and wrappers: include `tools/agf.py`, `tools/interactive/*`, `bin/agf` and `bin/agf.cmd` in the signed **client** artifact. The backend package/auto-release/overlay closure remains unchanged and excludes `bin`.

## Implementation tasks

### Task 1: Freeze the CLI and provider argument contract

**Files:**
- Create: `docs/native-cli-api.md`
- Create: `tests/test_agf_cli_contract.py`
- Modify: `agent_profiles.py`, `tools/agent_command.py`, `tools/runner_config.py`
- Test: `tests/test_agent_profiles.py`, `tests/test_direct_run.py`

**Interfaces:** `build_parser()`, `validate_provider_argv()`, and `LaunchRequest` are the public local interfaces for later tasks. The task produces no process and no HTTP mutation.

- [x] Add CLI behavior tests for aliases, separators, managed/local-only, project admission, bounded args/errors, read-only doctor and session identity guards. The initial contract run failed before implementation; oversized parametrizations now have bounded IDs for Windows.
- [x] Implement parser, explicit interactive recipes and provider allowlists. `fleet-client` remains lifecycle/account management and gains only read-only wrapper status/help in Task 7.
- [x] Document macOS/PowerShell examples, receipt/exit semantics and exact-identity requirements.
- [x] Run actual Windows `tests/test_agf_cli_contract.py -q`: **53 passed**. macOS CLI plus `test_agent_command.py`: **61 passed**; Ruff and `git diff --check` passed for that change.
- [x] Complete final frozen aggregate verification after all integration changes; do not substitute the focused CLI results for it.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 2: Add the POSIX terminal data plane

**Files:**
- Create: `tools/interactive/__init__.py`, `tools/interactive/terminal.py`, `tools/interactive/posix_terminal.py`, `tools/interactive/capture.py`
- Create: `tests/fixtures/interactive/echo_terminal.py`, `tests/test_agf_posix_terminal.py`
- Modify: `tools/session/bridge.py`; reuse the existing PTY normalizer

**Interfaces:** `TerminalSession.spawn/pump/resize/interrupt/terminate/close` and `InteractiveCapture.start/prepare_native/emit_terminal/sync_native/finish/close`. The terminal adapter owns bytes; SessionBridge owns validation, redaction, spooling, and upload.

- [x] Add real controlling-PTY Python fixtures and tests for UTF-8, input/output, resize, Ctrl-C, descendant cleanup, short writes and terminal restoration after errors.
- [x] Implement POSIX terminal ownership, foreground checks and restoration without shell execution or Fleet credential inheritance.
- [x] Implement complete-line redaction and best-effort source capture on RunnerCapture/SessionBridge; discard overlong logical lines and report `source_overflow`.
- [x] Add capture tests for split UTF-8/secrets, multiline private keys, source overflow and recoverable close intent. Publish close only after owned cleanup is verified; failed final upload remains replayable.
- [x] Record the final frozen POSIX/capture aggregate, including `test_agf_posix_terminal.py`, `test_session_bridge.py` and `test_session_capture_sources.py`; official CLI terminal acceptance remains separate.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 3: Add Supervisor ownership for interactive launches

**Files:**
- Modify: `tools/supervisor/handles.py`, `tools/supervisor/group_ops.py`, `tools/supervisor/supervisor.py`; reuse existing manifest model
- Create: `tests/test_agf_supervisor.py`
- Test: `tests/test_supervisor_process.py`, `tests/test_review_runner_control.py`

**Interfaces:** `Supervisor.launch_interactive(..., terminal, size, on_reserved)` returns `ManagedSessionManifest`; `complete_interactive()` finalizes verified cleanup. `interactive_state()` returns `active|terminated|unknown`; it does not infer idle from terminal output.

- [x] Add duplicate/conflicting admission, durable owner, cross-instance stop, failed capture reservation and Windows borrowed-Job ownership tests.
- [x] Implement private terminal handles and atomic admission/owner records; the terminal master remains in the launcher and recovered control uses existing identity guards.
- [x] Keep active or unknown ownership conservative; no arbitrary stdin action or inferred idle boundary is added.
- [x] Complete final frozen Supervisor regressions on macOS and actual Windows, including `test_supervisor_process.py` and `test_review_runner_control.py`.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 4: Wire `agf run` to capture and exact native identity

**Files:**
- Create: `tools/interactive/launcher.py`, `tools/interactive/native_identity.py`, `tools/session/interactive_binding.py`, `tests/test_agf_launcher.py`
- Modify: `tools/agf.py`, `tools/session/sync.py`, `tools/session/runner_capture.py`, `tools/supervisor/continuation_capture.py`

**Interfaces:** `launcher.launch(..., on_started=None)` coordinates the use case. `new_identity()` reserves exact supported identity and `verify_identity()` validates the transcript/header/cwd. `interactive_binding` routes native/archive capture to the existing Fleet session. No newest-file lookup is permitted.

- [x] Add launcher/capture fixtures for admission, credential isolation, receipts, nonzero exits, final flush, lost responses, exact binding and one-session archive synchronization.
- [x] Implement startup using `runner_<machine-hash16>_cli_<hex32>`, reserve capture before spawn, coordinate cleanup and preserve separate Agent/effective CLI exit results.
- [x] Reserve/verify Claude UUID and Pi exact transcript path. Keep new Codex terminals unbound and ZCode/Hermes terminals message-read-only; keep Agy terminal startup refused.
- [x] Preserve literal provider argv within the allowlist; no arbitrary profile/account override or implicit login fallback.
- [x] Add native-bound web-turn source selection: transcript alone emits normalized users/assistant/tools; worker stdout is source-only and no synthetic user echo is added. Tests preserve identical legitimate successive turns and deduplicate late archive/checkpoint replay by event identity, never text/time.
- [x] Add source/checkpoint/close recovery and oversized-native-line coverage using real spool and Hub HTTP/SQLite.
- [x] Complete the final frozen launcher/native-history/upload aggregate after the last fixes.
- [ ] Deferred: implement an owned Agy terminal frontend and a separately admitted local `--session-id` resume flow; current explicit refusal is intentional.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 5: Add Windows ConPTY and cross-platform parity

**Files:**
- Create: `tools/interactive/windows_terminal.py`, `tests/test_agf_windows_terminal.py`, `tests/test_agf_windows_launcher.py`, `tests/fixtures/interactive/windows_echo_terminal.py`
- Modify: `tools/supervisor/group_ops.py`; reuse existing `WindowsJob`

**Interfaces:** `WindowsTerminalSession` implements the same `TerminalSession` protocol and returns the same bounded `TerminalError.code` values as POSIX.

- [x] Add Win32 boundary fault tests and native-only fixtures for ConPTY, Chinese output/paths, long argv, resize, ETX Ctrl-C, cleanup, console restoration and unsupported-platform refusal.
- [x] Implement `ctypes` ConPTY with owned Job handles and bounded teardown; keep platform constants/resources private.
- [x] Execute an initial actual-Windows isolated fixture run and retain its failures; fix CLI ambient-PATH test leakage and oversized pytest IDs, then verify the **53-pass Windows CLI** subset.
- [x] Resolve/verify the full actual-Windows ConPTY/launcher/Supervisor suite. Use `test_agf_windows_launcher.py`; the POSIX `test_agf_launcher.py` is not a replacement for it.
- [x] Complete macOS/Windows related process regressions and platform parity evidence. Do not mark Windows passed from the CLI subset or Win32 mocks.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 6: Recover and control interactive sessions through the existing ControlClient

**Files:**
- Modify: `tools/supervisor/control_client.py`, `tools/supervisor/continuation_capture.py`, `hub/domain/session_access.py`, `hub/application/session_service.py`, `hub/infrastructure/session_repository.py`
- Create: `tests/test_agf_control_recovery.py`
- Test: `tests/test_native_session_api.py`, `tests/test_session_access_consistency.py`, `tests/test_adoption_control_http.py`

**Interfaces:** Existing signed actions operate on `runner_<machine-hash16>_cli_<hex32>` owner records. Message admission requires managed interactive provenance, a closed terminal and verified native identity; verified lifecycle ownership remains separately checked.

- [x] Add HTTP/SQLite and signed-control tests for operator rejection, active/unbound refusal, original receipt recovery, provenance ingestion ordering and no stdin injection.
- [x] Reuse Supervisor recovery/continuation and existing command receipts. Active PTY append is `session_busy`; missing identity is `native_session_unbound`; interactive PTYs do not gain ACP answer authority.
- [x] Keep local stop distinct from browser operator authorization and signed command delivery.
- [x] Project bounded provenance and add atomic schema 7 migration with old-row safe defaults, malformed-data rollback and future-version refusal.
- [x] Complete final frozen control/native-session/adoption regression aggregate, including current authority and old-route compatibility.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 7: Ship stable macOS/Windows command wrappers and doctor

**Files:**
- Create: `tools/client_bin/agf`, `tools/client_bin/agf.cmd`, `tests/test_agf_packaging.py` (signed client paths remain `bin/agf` and `bin/agf.cmd`)
- Modify: `fleet_core/client_release.py`, `tools/fleet-client.py`, `docs/native-cli-api.md`, `README.md`; no backend deployment change

**Interfaces:** A copied `client/bin/agf` follows `current/tools/agf.py` only on installations with a `current` layout; a release-local wrapper uses its selected release. Windows installations may select `releases/<version>` directly with no `current` symlink: use that release's `tools/agf.py` or `bin/agf.cmd`. Adding a version-specific `bin` to PATH pins that version and requires explicit switching after upgrade. No self-updating wrapper is installed automatically. `agf.cmd` uses `py -3 -X utf8`; caller `cmd.exe` quoting still applies, so programmatic arbitrary text should use the Python entrypoint with argv. Provider spawn itself does not use a batch shell. Status reports file presence without silently installing PATH entries.

- [x] Add signed-client closure/archive/mode tests, Chinese/space/literal argv fixtures, backend-bin refusal and direct help tests.
- [x] Add wrappers and `CLIENT_PATHS` entry for `bin`; restore the unchanged backend package/auto-release/overlay closure after its mismatch was detected.
- [x] Document explicit PATH setup and Windows batch-entry quoting limits; no installer mutates PATH.
- [x] Implement doctor and status/help; missing/present wrapper fixtures verify no startup, file writes or PATH changes. The status/help additions had a recorded failing run and then **4 passing focused cases**.
- [x] Complete final signed-client packaging/backend-closure and native Windows wrapper validation on the frozen tree.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

### Task 8: Document the public API, acceptance matrix, rollout and rollback

**Files:**
- Modify: `docs/native-cli-api.md`, `docs/native-session-api.md`, `docs/agent-capability-architecture.md`, `docs/testing/README.md`, `docs/testing/agent-platform-acceptance.md`, `docs/releases/release-notes.md`
- Create: `docs/superpowers/plans/2026-11-29-agent-fleet-cli-acceptance.md`

**Interfaces:** The documents must use the exact command, receipt, error, capability, cursor, and control semantics from this plan. The acceptance plan records platform/version evidence separately from fixture tests.

- [x] Document macOS/PowerShell SOP, managed/local-only, project admission, terminal signals, identities, web/source boundaries, bounded receipts and recovery.
- [x] Add the test entry point:

```sh
PYTHONPATH=. python3 -m pytest tests/test_agf_cli_contract.py tests/test_agf_posix_terminal.py tests/test_agf_windows_terminal.py tests/test_agf_windows_launcher.py tests/test_agf_launcher.py tests/test_agf_supervisor.py tests/test_agf_control_recovery.py tests/test_agf_packaging.py -q
```

- [x] Add platform commands:

```powershell
py -3 -X utf8 -m pytest tests/test_agf_windows_terminal.py tests/test_agf_windows_launcher.py tests/test_agf_cli_contract.py tests/test_agf_supervisor.py tests/test_agf_control_recovery.py tests/test_agf_packaging.py -q
```

- [x] Record Agy terminal/local-resume deferral, unbound Codex and read-only ZCode/Hermes interactive sessions, no hidden-reasoning reconstruction and separate official-client/model/OAuth acceptance.
- [x] Check documentation UTF-8 without BOM, balanced code fences and local links; targeted code grammar/encoding and diff checks have been run during implementation.
- [x] Record final frozen-tree aggregate counts, full platform/CI evidence and final release artifact checks.
- [x] Rebase onto latest main before any authorized merge; merge/push/deploy and independent production acceptance completed for 5d9f142 / s45; see the final acceptance record.
- [x] Commit the reviewed implementation in PRs #155/#156 (combined task commits).

## Rollout and feature gates

Validate the implementation in three slices before release; these are acceptance
stages, not claims that this branch has been published:

1. **Local-only alias:** `agf <family> --mode local-only` exercises argument forwarding and terminal behavior without creating a Fleet session. Agy remains explicitly refused in this mode too.
2. **Managed observation:** `agf <family>` requires Supervisor, project admission, spool/upload configuration, and terminal support. It publishes a managed `runner_<machine-hash16>_cli_<hex32>` session. Terminal bytes are bounded source records; normalized messages require a verified transcript.
3. **Managed continuation/control:** new Claude/Pi sessions can expose `append_user_turn` after exact binding and confirmed terminal closure, subject to current operator and Supervisor authority. New Codex terminals remain unbound and ZCode/Hermes terminals message-read-only. Existing Runner, desktop and Agy ACP routes retain their independent capability checks. This stage must verify late native replay and two identical legitimate turns without text/time deduplication.

The default `agf` mode is always `managed`. Missing required configuration returns
`managed_config_unavailable`; only explicit `--mode local-only` selects the
unmanaged path. No automatic login, installation or account switch occurs.

Ship the wrappers only in the signed client artifact, then verify the installed
entrypoint on each actual node. A `current` installation can use its current
release or an explicitly copied stable `client/bin` wrapper. Windows installations
without `current` must select `releases/<version>/tools/agf.py` or that release's
`bin/agf.cmd`; a version-specific PATH entry stays pinned until explicitly changed.
The existing installer is not claimed to install a self-updating wrapper.

Rollback follows the existing signed client mechanism after the owned interactive
process has ended and terminal helpers have flushed/closed. Retain manifests,
encrypted spools, keys, native history and required releases. Use `current/previous`
where that layout exists; on Windows release-selected installations use the
existing selected-release rollback path. No backend deployment or new database
rollback mechanism is introduced by this work.

## Verification checklist before implementation handoff

- [x] Add bounded provenance/schema and parser tests plus receipt/source redaction coverage; final aggregate remains below.
- [x] Add operator/session-identity, revocation, duplicate-command, response-loss and active-PTY regression cases for the changed control path.
- [x] Implement POSIX and Windows adapters against one `TerminalSession` contract and bounded errors; native platform acceptance remains below.
- [x] Keep automated tests on Python fixtures and transport/Win32 substitutes, without real vendor CLI, OAuth or external model invocation.
- [x] Record a clean final aggregate for batch Runner, Agy ACP, provider-account login, native history and frontend separation after all integration fixes.
- [x] Record full native Windows ConPTY/launcher/Supervisor evidence; the actual 53-pass CLI subset is not full platform acceptance.
- [x] Re-run `git diff --check`, UTF-8 without BOM, Python 3.10 parsing, signed client closure and unchanged backend package checks on the frozen tree.
- [ ] Publish only after required checks; verify the installed entrypoint and official Agent behavior separately by family/OS/version, then record production acceptance and rollback evidence.
