"""Sandboxed workspace path resolution and strict allowlisted command execution."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

from backend.config import get_settings

_SHELL_METACHAR_PATTERN = re.compile(r"[;&|`$><!\n\r\x00\\'\"()]")
_SAFE_SEGMENT_PATTERN = re.compile(r"^[A-Za-z0-9._-]+$")
_WINDOWS_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:")

ALLOWED_EXTRA_ARGS: dict[str, set[str]] = {
    "python_syntax_check": set(),
    "pytest_run": {"-v", "-q", "--tb=short", "-x"},
}


class SecurityViolationError(Exception):
    """Raised when path traversal, injection, or disallowed command execution is attempted."""

    def __init__(self, message: str, status_code: int = 403) -> None:
        super().__init__(message)
        self.status_code = status_code


class WorkspaceNotFoundError(Exception):
    """Raised when a valid relative workspace path does not exist on disk."""


@dataclass(frozen=True)
class CommandResult:
    """Result of an isolated allowlisted check."""

    command_key: str
    display_command: str
    exit_code: int
    stdout: str
    stderr: str
    duration_ms: int
    timed_out: bool = False


def resolve_safe_workspace_path(
    base_dir: Path,
    requested_path: str,
    *,
    must_exist: bool = True,
) -> Path:
    """Resolve a user-supplied workspace path strictly inside ``base_dir``.

    Blocks absolute paths, drive prefixes, UNC paths, null bytes, URL-encoded
    traversal sequences, ``..`` segments, and symlink escapes.
    """
    if not requested_path or not requested_path.strip():
        raise SecurityViolationError("Workspace path cannot be empty.", status_code=400)

    raw = requested_path.strip()
    decoded = unquote(raw)

    for candidate in (raw, decoded):
        if "\x00" in candidate:
            raise SecurityViolationError("Null byte detected in workspace path.")
        if candidate.startswith(("/", "\\")) or _WINDOWS_DRIVE_PATTERN.match(candidate):
            raise SecurityViolationError("Absolute or drive-qualified workspace paths are forbidden.")
        if ".." in candidate.replace("\\", "/").split("/"):
            raise SecurityViolationError("Path traversal ('..') is forbidden.")

    normalized_parts = [p for p in decoded.replace("\\", "/").split("/") if p and p != "."]
    if not normalized_parts:
        raise SecurityViolationError("Workspace path must reference a named project folder.", status_code=400)

    for part in normalized_parts:
        if not _SAFE_SEGMENT_PATTERN.match(part):
            raise SecurityViolationError(
                f"Invalid path segment '{part}'; only alphanumeric, '.', '_', '-' are allowed."
            )

    base_resolved = base_dir.resolve()
    target = base_resolved.joinpath(*normalized_parts)

    # Check every existing parent/target component for symlink escape before resolving.
    probe = base_resolved
    for part in normalized_parts:
        probe = probe / part
        if probe.exists() and probe.is_symlink():
            resolved_symlink = probe.resolve()
            if not resolved_symlink.is_relative_to(base_resolved):
                raise SecurityViolationError("Symlink escape outside allowed workspace root is forbidden.")

    target_resolved = target.resolve()
    if target_resolved == base_resolved or not target_resolved.is_relative_to(base_resolved):
        raise SecurityViolationError("Workspace path escapes allowed workspace boundary.")

    if must_exist:
        if not target_resolved.exists() or not target_resolved.is_dir():
            raise WorkspaceNotFoundError(f"Sample workspace '{'/'.join(normalized_parts)}' not found.")

    return target_resolved


def validate_allowlisted_command(
    command_key: str,
    extra_args: list[str] | None = None,
) -> tuple[list[str], str]:
    """Validate and construct argv for a strictly allowlisted command."""
    if not command_key or _SHELL_METACHAR_PATTERN.search(command_key):
        raise SecurityViolationError("Invalid or potentially unsafe command key.")

    args = extra_args or []
    for arg in args:
        if _SHELL_METACHAR_PATTERN.search(arg):
            raise SecurityViolationError(
                f"Shell metacharacters rejected in command argument: '{arg}'."
            )

    if command_key not in ALLOWED_EXTRA_ARGS:
        allowed_keys = ", ".join(sorted(ALLOWED_EXTRA_ARGS.keys()))
        raise SecurityViolationError(
            f"Command '{command_key}' is not allowlisted. Allowed: {allowed_keys}."
        )

    allowed_flags = ALLOWED_EXTRA_ARGS[command_key]
    for arg in args:
        if arg not in allowed_flags:
            raise SecurityViolationError(
                f"Argument '{arg}' is not permitted for '{command_key}'."
            )

    if command_key == "python_syntax_check":
        argv = [sys.executable, "-m", "compileall", "-q", "."]
        display = "python -m compileall -q ."
    elif command_key == "pytest_run":
        flags = args if args else ["-q", "--tb=short"]
        argv = [sys.executable, "-m", "pytest", *flags]
        display = f"python -m pytest {' '.join(flags)}"
    else:  # pragma: no cover - defensive fallback
        raise SecurityViolationError(f"Unsupported command '{command_key}'.")

    return argv, display


def _build_sanitized_env() -> dict[str, str]:
    """Build a minimal environment dictionary without host secrets."""
    safe_keys = ("PATH", "SYSTEMROOT", "COMSPEC", "TEMP", "TMP", "PATHEXT", "LANG", "LC_ALL")
    env = {k: os.environ[k] for k in safe_keys if k in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONUNBUFFERED"] = "1"
    env["CI"] = "true"
    return env


def execute_allowlisted_command(
    workspace_dir: Path,
    command_key: str,
    extra_args: list[str] | None = None,
    *,
    timeout_seconds: int | None = None,
) -> CommandResult:
    """Execute an allowlisted validation command in an isolated directory with timeout."""
    settings = get_settings()
    base_resolved = settings.workspace_root.resolve()
    cwd_resolved = workspace_dir.resolve()
    if cwd_resolved == base_resolved or not cwd_resolved.is_relative_to(base_resolved):
        raise SecurityViolationError("Refusing to execute command outside workspace sandbox.")

    argv, display = validate_allowlisted_command(command_key, extra_args)
    timeout = timeout_seconds if timeout_seconds is not None else settings.command_timeout_seconds
    started = time.perf_counter()

    try:
        proc = subprocess.run(
            argv,
            cwd=str(cwd_resolved),
            shell=False,
            capture_output=True,
            text=True,
            timeout=timeout,
            env=_build_sanitized_env(),
        )
        duration_ms = max(1, int((time.perf_counter() - started) * 1000))
        limit = settings.max_output_chars
        return CommandResult(
            command_key=command_key,
            display_command=display,
            exit_code=proc.returncode,
            stdout=(proc.stdout or "")[:limit],
            stderr=(proc.stderr or "")[:limit],
            duration_ms=duration_ms,
            timed_out=False,
        )
    except subprocess.TimeoutExpired as exc:
        duration_ms = max(1, int((time.perf_counter() - started) * 1000))
        limit = settings.max_output_chars
        stdout = (exc.stdout.decode(errors="replace") if isinstance(exc.stdout, bytes) else (exc.stdout or ""))[:limit]
        stderr = (exc.stderr.decode(errors="replace") if isinstance(exc.stderr, bytes) else (exc.stderr or ""))[:limit]
        timeout_note = f"Command timed out after {timeout}s."
        combined_err = f"{stderr}\n{timeout_note}".strip() if stderr else timeout_note
        return CommandResult(
            command_key=command_key,
            display_command=display,
            exit_code=124,
            stdout=stdout,
            stderr=combined_err[:limit],
            duration_ms=duration_ms,
            timed_out=True,
        )
