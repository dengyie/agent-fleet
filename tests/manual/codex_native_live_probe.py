"""Manual pinned Codex protocol acceptance through the original owned pipes.

Uses an existing explicit bearer configuration in a new private runtime. Raw
native IDs/events stay in that directory. This probe proves native protocol
behavior only; it does not install a Hub account source or enable input gates.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from tools.providers.codex_app_server_codec import CodexAppServerTransport  # noqa: E402
from tools.supervisor.group_ops import MacGroupOps  # noqa: E402


def save(path: Path, value: object) -> None:
    with path.open("x", encoding="utf-8") as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.write("\n")


def prepare(root: Path, config_file: Path) -> tuple[list[str], dict[str, str], dict]:
    try:
        import tomllib
    except ModuleNotFoundError:
        from pip._vendor import tomli as tomllib
    from workflow_live_pilot import toml

    settings = tomllib.loads(config_file.read_text(encoding="utf-8"))
    provider = settings["model_provider"]
    configuration = settings["model_providers"][provider]
    if (configuration.get("requires_openai_auth") is not False
            or not configuration.get("experimental_bearer_token")):
        raise RuntimeError("existing_explicit_bearer_required")
    executable = shutil.which("codex")
    if executable is None:
        raise RuntimeError("installed_codex_missing")
    version = subprocess.check_output([executable, "--version"], text=True).strip()
    if version != "codex-cli 0.160.0":
        raise RuntimeError("unsupported_codex_version")
    for name in ("home", "codex", "scratch", "workspace"):
        (root / name).mkdir(mode=0o700)
    minimal = {key: settings[key] for key in ("model", "model_provider", "model_reasoning_effort")
               if key in settings}
    text = "\n".join(key + " = " + toml(value) for key, value in minimal.items()) + "\n"
    text += "[model_providers." + json.dumps(provider) + "]\n"
    text += "\n".join(key + " = " + toml(value) for key, value in configuration.items()) + "\n"
    text += "[features]\nmulti_agent = false\nmemories = false\n"
    config = root / "codex/config.toml"
    config.write_text(text, encoding="utf-8")
    config.chmod(0o600)
    environment = {"PATH": "/opt/homebrew/bin:/usr/bin:/bin", "HOME": str(root / "home"),
                   "CODEX_HOME": str(root / "codex"), "TMPDIR": str(root / "scratch"), "LANG": "en_US.UTF-8"}
    identity = {"version": version, "os": sys.platform, "model": settings["model"],
                "cli_sha256": hashlib.sha256(Path(executable).resolve().read_bytes()).hexdigest(),
                "runtime_config_sha256": hashlib.sha256(config.read_bytes()).hexdigest(),
                "source_sha256": {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                    for name in ("tools/providers/codex_app_server_codec.py", "tools/supervisor/group_ops.py",
                                 "tests/manual/codex_native_live_probe.py")}}
    return [executable, "app-server", "--listen", "stdio://"], environment, identity


def run(root: Path, config_file: Path, live: bool) -> dict:
    argv, environment, identity = prepare(root, config_file)
    save(root / "identity.json", identity)
    events = queue.Queue(maxsize=512)
    ops = MacGroupOps()
    handle = ops.create_rpc(argv, str(root / "workspace"), environment)
    transport = CodexAppServerTransport(argv, request_timeout=30,
        notification_sink=lambda method, params: events.put_nowait((method, params)))
    result = {"status": "failed", "model_turns_started": 0, "production_ready": False,
              "hub_permit_verified": False, "original_account_source_verified": False,
              "writer_release_verified": False}
    recorded_bytes = 0

    def completed(thread_id: str, turn_id: str) -> tuple[str, str]:
        nonlocal recorded_bytes
        deadline = time.monotonic() + 240
        messages = []
        with (root / "native-events.jsonl").open("a", encoding="utf-8") as output:
            while time.monotonic() < deadline:
                try:
                    method, params = events.get(timeout=min(10, max(.01, deadline-time.monotonic())))
                except queue.Empty:
                    if not transport.ready:
                        raise RuntimeError("native_transport_lost") from None
                    continue
                raw = json.dumps({"method": method, "params": params}, ensure_ascii=False) + "\n"
                recorded_bytes += len(raw.encode())
                if recorded_bytes > 8 * 1024 * 1024:
                    raise RuntimeError("native_evidence_limit")
                output.write(raw)
                output.flush()
                if params.get("threadId") != thread_id:
                    continue
                if method == "item/completed" and params.get("turnId") == turn_id:
                    item = params.get("item", {})
                    if item.get("type") == "agentMessage":
                        messages.append(item.get("text", ""))
                if method == "turn/completed" and params.get("turn", {}).get("id") == turn_id:
                    # A steer can arrive after an earlier answer but before
                    # turn completion. Check the last answer on that same
                    # turn; retaining earlier items is expected behavior.
                    return params["turn"]["status"], messages[-1] if messages else ""
        raise RuntimeError("native_completion_timeout")

    try:
        transport.start_owned(ops, handle)
        result["initialized"] = transport.ready
        account = transport.account_read()
        result["auth_mode"] = account.auth_mode
        result["requires_openai_auth"] = account.requires_openai_auth
        thread = transport.start_thread(str(root / "workspace"), "never", "read-only")
        result["thread_started"] = True
        result["read_only"] = thread.sandbox == "read-only"
        if live:
            first = transport.start_turn(thread.thread_id,
                "Do not use tools, browse, delegate or access files. Reply with exactly NATIVE_STEER_ORIGINAL.")
            result["model_turns_started"] += 1
            ack = transport.steer(thread.thread_id, first.turn_id,
                "Updated instruction: reply with exactly NATIVE_STEER_ACCEPTED, no other text. Use no tools.")
            result["steer_ack_matches"] = ack == {"turnId": first.turn_id}
            state, text = completed(thread.thread_id, first.turn_id)
            result["steer_completion"] = state
            result["steer_text_matches"] = text.strip() == "NATIVE_STEER_ACCEPTED"
            if state != "completed" or not result["steer_text_matches"]:
                raise RuntimeError("native_steer_not_completed_as_requested")
            second = transport.start_turn(thread.thread_id,
                "Do not use tools or access files. Think carefully about a mathematical proof of the infinitude "
                "of primes, then explain three approaches in detail.")
            result["model_turns_started"] += 1
            result["interrupt_ack"] = transport.interrupt(thread.thread_id, second.turn_id) == {}
            state, _ = completed(thread.thread_id, second.turn_id)
            result["interrupt_completion"] = state
            if state != "interrupted":
                raise RuntimeError("native_interrupt_completion_not_observed")
        result["status"] = "native_protocol_passed" if live else "bootstrap_passed"
    except Exception as exc:
        result["error_type"] = type(exc).__name__
        # Exceptions from the original codec use stable redacted codes only.
        result["error_code"] = str(exc)[:256] if type(exc).__name__ == "CodexAppServerError" else type(exc).__name__
    finally:
        transport.close()
        save(root / "result.json", result)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--evidence-root", required=True, type=Path)
    parser.add_argument("--config-file", type=Path, default=Path.home() / ".codex/config.toml")
    parser.add_argument("--run-live", action="store_true", help="run two real native model turns")
    args = parser.parse_args()
    if sys.platform != "darwin":
        parser.error("this probe currently verifies the installed macOS owned-pipe runtime")
    os.umask(0o077)
    root = args.evidence_root.expanduser().resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=False)
    result = run(root, args.config_file, args.run_live)
    print(json.dumps(result, sort_keys=True))
    return 0 if result["status"] in {"native_protocol_passed", "bootstrap_passed"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
