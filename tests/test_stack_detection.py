"""Tests for project stack detection, entrypoint inference, and hygiene warnings."""

from __future__ import annotations

from pathlib import Path

from backend.services.inspector import analyze_project_snapshot, inspect_workspace_directory

SAMPLE_WORKSPACES = Path(__file__).resolve().parent.parent / "data" / "sample_workspaces"


def test_detects_fastapi_workspace_accurately() -> None:
    report = inspect_workspace_directory(SAMPLE_WORKSPACES / "fastapi-student-api")
    assert report.detected_stack == "python-fastapi"
    assert report.framework == "FastAPI"
    assert report.port == 8000
    assert report.test_framework == "pytest"
    assert "uvicorn main:app" in report.entrypoint
    assert "fastapi" in report.dependencies
    assert report.readiness_score >= 60


def test_detects_react_vite_workspace_accurately() -> None:
    report = inspect_workspace_directory(SAMPLE_WORKSPACES / "react-vite-portfolio")
    assert report.detected_stack == "node-react"
    assert report.framework == "React (Vite)"
    assert report.port == 8080
    assert report.test_framework == "vitest"
    assert "react" in report.dependencies
    assert "vite" in report.dependencies


def test_detects_nextjs_workspace_accurately() -> None:
    report = inspect_workspace_directory(SAMPLE_WORKSPACES / "nextjs-campus-portal")
    assert report.detected_stack == "node-nextjs"
    assert report.framework == "Next.js"
    assert report.port == 3000
    assert report.entrypoint == "npm run start"
    assert "next" in report.dependencies


def test_detects_flask_metadata_and_flags_leaked_env_and_secret() -> None:
    report = analyze_project_snapshot(
        project_name="student-flask-notes",
        files=["app.py", "requirements.txt", ".env"],
        requirements_txt="flask==3.0.3\n# AWS_KEY=AKIAIOSFODNN7EXAMPLE\n",
    )
    assert report.detected_stack == "python-flask"
    assert report.framework == "Flask"
    assert report.port == 5000
    assert "gunicorn" in report.entrypoint
    assert any(".env" in w for w in report.warnings)
    assert any("hardcoded credential" in w.lower() for w in report.warnings)


def test_detects_unknown_stack_and_invalid_package_json() -> None:
    unknown = analyze_project_snapshot(
        project_name="notes-only",
        files=["README.md", "diagram.png"],
    )
    assert unknown.detected_stack == "unknown"
    assert unknown.readiness_score < 30

    bad_node = analyze_project_snapshot(
        project_name="broken-node",
        files=["package.json", "index.js"],
        package_json="{not valid json",
    )
    assert bad_node.detected_stack == "node-express"
    assert any("Invalid package.json" in w for w in bad_node.warnings)
