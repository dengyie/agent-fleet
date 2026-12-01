"""Keep Windows CI's native NTFS tests off the runner's ReFS D: volume."""
from __future__ import annotations

from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"


def _windows_steps() -> list[dict]:
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    return workflow["jobs"]["launch-policy-windows"]["steps"]


def test_windows_ci_uses_private_verified_ntfs_temp_before_pytest():
    steps = _windows_steps()
    setup_name = "Prepare private NTFS Windows test temp"
    suite_name = "Run Windows process and workspace tests"
    setup_index = next(i for i, step in enumerate(steps) if step.get("name") == setup_name)
    suite_index = next(i for i, step in enumerate(steps) if step.get("name") == suite_name)
    setup = steps[setup_index]["run"]
    suite = steps[suite_index]["run"]

    assert setup_index < suite_index
    assert steps[setup_index].get("shell") == "pwsh"
    assert not steps[setup_index].get("continue-on-error", False)
    assert "$ErrorActionPreference = 'Stop'" in setup
    assert "|| true" not in setup
    assert "LOCALAPPDATA" in setup and "Temp" in setup
    assert "GetVolumeInformationW" in setup
    assert "NTFS" in setup and "-band 8" in setup
    assert "StartsWith('C:\\'" in setup
    assert "SetAccessRuleProtection($true, $false)" in setup
    assert all(sid in setup for sid in ("S-1-5-18", "S-1-5-32-544"))
    assert "Get-Acl" in setup and "GITHUB_ENV" in setup
    assert "ImageOS" in setup and "ImageVersion" in setup
    assert "[System.IO.FileSystemAclExtensions]::CreateDirectory($acl, $testTemp)" in setup
    assert setup.index("GetVolumeInformationW") < setup.index("::CreateDirectory($acl, $testTemp)")
    assert setup.index("$verifiedAcl = Get-Acl") < setup.index("$env:GITHUB_ENV, $envLines")

    basetemp = next(arg for arg in suite.split() if arg.startswith("--basetemp="))
    assert "RUNNER_TEMP" not in basetemp
    assert "FLEET_WINDOWS_TEST_TEMP" in basetemp
    # pytest recreates --basetemp; retain the protected parent so its replacement
    # and non-pytest tempfile children inherit the same restricted ACL.
    assert basetemp.endswith('/pytest"')
    assert "TEMP=" in setup and "TMP=" in setup

