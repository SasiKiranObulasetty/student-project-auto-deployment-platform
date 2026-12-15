"""Application configuration resolved dynamically from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATA_DIR = PROJECT_ROOT / "data"
DEFAULT_WORKSPACE_ROOT = DEFAULT_DATA_DIR / "sample_workspaces"
DEFAULT_DB_PATH = DEFAULT_DATA_DIR / "platform.db"


@dataclass(frozen=True)
class Settings:
    """Runtime settings for the auto-deployment platform."""

    app_name: str
    app_version: str
    database_url: str
    workspace_root: Path
    command_timeout_seconds: int
    max_output_chars: int
    max_files_per_project: int


def get_settings() -> Settings:
    """Build settings from environment variables with safe relative defaults."""
    workspace_env = os.getenv("SPADP_WORKSPACE_ROOT")
    workspace_root = (
        Path(workspace_env).resolve()
        if workspace_env
        else DEFAULT_WORKSPACE_ROOT.resolve()
    )

    db_url = os.getenv("SPADP_DATABASE_URL")
    if not db_url:
        DEFAULT_DATA_DIR.mkdir(parents=True, exist_ok=True)
        db_url = f"sqlite:///{DEFAULT_DB_PATH.as_posix()}"

    timeout_raw = os.getenv("SPADP_COMMAND_TIMEOUT", "15")
    try:
        timeout = max(1, min(60, int(timeout_raw)))
    except ValueError:
        timeout = 15

    return Settings(
        app_name="Student Project Auto-Deployment Platform",
        app_version="1.0.0",
        database_url=db_url,
        workspace_root=workspace_root,
        command_timeout_seconds=timeout,
        max_output_chars=8000,
        max_files_per_project=200,
    )
