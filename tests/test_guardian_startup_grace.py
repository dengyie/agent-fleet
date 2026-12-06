"""Production shell guardian behavior while a Hub process is cold-starting."""

from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest


REPO_ROOT = Path(__file__).resolve().parents[1]
GUARDIAN = REPO_ROOT / "deploy" / "hk-self-report-loop.sh"


class GuardianStartupGraceTests(unittest.TestCase):
    def test_guardian_has_bounded_grace_for_an_identity_checked_live_hub(self):
        source = GUARDIAN.read_text()

        self.assertIn("AGENT_FLEET_STARTUP_GRACE_SECONDS", source)
        self.assertIn('web_process_matches "$candidate_pid" "$repo_root" allow_existing', source)
        self.assertIn('startup grace active for Hub PID', source)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux /proc process identity")
    def test_live_hub_is_not_restarted_during_startup_grace(self):
        with tempfile.TemporaryDirectory(prefix="fleet-guardian-grace-") as temporary:
            root = Path(temporary)
            fleet_home = root / "home"
            logs = fleet_home / ".hermes" / "logs"
            logs.mkdir(parents=True)
            bin_dir = root / "bin"
            bin_dir.mkdir()
            curl = bin_dir / "curl"
            curl.write_text("#!/bin/sh\nprintf '000'\n")
            curl.chmod(0o755)

            candidate_argv0 = f"python3 {REPO_ROOT}/hub/web.py --no-serve-frontend"
            candidate = subprocess.Popen(
                ["bash", "-c", f"exec -a '{candidate_argv0}' /bin/sleep 60"],
                cwd=REPO_ROOT,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            (fleet_home / ".hermes" / "agent-fleet-web.pid").write_text(
                f"{candidate.pid}\n"
            )

            environment = os.environ.copy()
            environment.update(
                {
                    "FLEET_HOME": str(fleet_home),
                    "FLEET_USER": environment.get("USER") or str(os.getuid()),
                    "FLEET_LIVE_MODE": "overlay",
                    "AGENT_FLEET_HEALTH_CHECK_INTERVAL": "1",
                    "AGENT_FLEET_FAILURE_THRESHOLD": "3",
                    "AGENT_FLEET_MAX_RESTART_FAILURES": "2",
                    "AGENT_FLEET_STARTUP_GRACE_SECONDS": "30",
                    "AGENT_FLEET_REPORT_INTERVAL": "9999999999",
                    "PATH": str(bin_dir) + os.pathsep + environment["PATH"],
                }
            )
            guardian = None
            try:
                guardian = subprocess.Popen(
                    [str(GUARDIAN)],
                    cwd=REPO_ROOT,
                    env=environment,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                    text=True,
                )
                time.sleep(5)

                self.assertIsNone(candidate.poll(), "guardian stopped the live Hub process")
                self.assertIsNone(guardian.poll(), "guardian exited instead of waiting")
                log = (logs / "agent-fleet-guardian.log").read_text()
                self.assertIn("startup grace", log)
                self.assertNotIn("Restarting web service", log)
            finally:
                if guardian is not None and guardian.poll() is None:
                    guardian.terminate()
                    try:
                        guardian.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        guardian.kill()
                        guardian.wait(timeout=2)
                if candidate.poll() is None:
                    candidate.terminate()
                    candidate.wait(timeout=2)


if __name__ == "__main__":
    unittest.main()
