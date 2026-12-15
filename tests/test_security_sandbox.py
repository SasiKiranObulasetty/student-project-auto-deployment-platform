"""Security tests for path-traversal prevention, command-injection rejection, and timeouts."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.services.sandbox import (
    SecurityViolationError,
    execute_allowlisted_command,
    resolve_safe_workspace_path,
    validate_allowlisted_command,
)


@pytest.mark.parametrize(
    "malicious_path",
    [
        "../backend",
        "../../etc/passwd",
        "..\\..\\Windows\\System32",
        "%2e%2e/backend",
        "/etc/passwd",
        "C:\\Users\\admin",
        "fastapi-student-api\x00.txt",
        "fastapi-student-api;whoami",
        ".",
    ],
)
def test_path_traversal_inputs_rejected(tmp_path: Path, malicious_path: str) -> None:
    ws_root = tmp_path / "workspaces"
    (ws_root / "fastapi-student-api").mkdir(parents=True)
    with pytest.raises(SecurityViolationError):
        resolve_safe_workspace_path(ws_root, malicious_path)


@pytest.mark.parametrize(
    "bad_cmd,bad_args",
    [
        ("rm -rf /", []),
        ("python_syntax_check; whoami", []),
        ("bash", ["-c", "echo pwned"]),
        ("pytest_run", ["&&", "dir"]),
        ("pytest_run", ["--capture=no"]),
    ],
)
def test_command_injection_and_unallowlisted_commands_rejected(
    bad_cmd: str, bad_args: list[str]
) -> None:
    with pytest.raises(SecurityViolationError):
        validate_allowlisted_command(bad_cmd, bad_args)


def test_api_blocks_path_traversal_and_injection(client: TestClient) -> None:
    resp_traversal = client.post(
        "/api/projects/inspect-workspace",
        json={"workspace_path": "../../backend"},
    )
    assert resp_traversal.status_code == 403

    resp_injection = client.post(
        "/api/security/validate-check",
        json={
            "workspace_path": "fastapi-student-api",
            "command_key": "python_syntax_check; rm -rf /",
        },
    )
    assert resp_injection.status_code == 403


def test_subprocess_timeout_is_enforced(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws_root = tmp_path / "workspaces"
    slow_proj = ws_root / "slow-student-app"
    slow_proj.mkdir(parents=True)
    (slow_proj / "test_slow.py").write_text(
        "import time\n\ndef test_slow():\n    time.sleep(3)\n    assert True\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SPADP_WORKSPACE_ROOT", str(ws_root))

    result = execute_allowlisted_command(slow_proj, "pytest_run", timeout_seconds=1)
    assert result.timed_out is True
    assert result.exit_code == 124
    assert "timed out" in result.stderr.lower()
