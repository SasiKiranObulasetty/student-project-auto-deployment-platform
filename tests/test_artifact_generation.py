"""Tests for Dockerfile, .dockerignore, docker-compose.yml, and CI/CD generation."""

from __future__ import annotations

import json

import pytest

from backend.models import Project
from backend.services.generator import generate_project_artifacts, lint_generated_artifact


def _make_project(**overrides) -> Project:
    defaults = {
        "id": 1,
        "name": "Study Planner API",
        "source_type": "metadata",
        "workspace_rel_path": None,
        "detected_stack": "python-fastapi",
        "framework": "FastAPI",
        "runtime_version": "3.11",
        "package_manager": "pip",
        "entrypoint": "uvicorn main:app --host 0.0.0.0 --port 8000",
        "port": 8000,
        "test_framework": "pytest",
        "readiness_score": 80,
        "warnings_json": "[]",
        "dependencies_json": json.dumps(["fastapi", "uvicorn", "pytest"]),
        "files_json": json.dumps(["main.py", "requirements.txt", "tests/test_main.py"]),
        "deploy_state": "inspected",
    }
    defaults.update(overrides)
    return Project(**defaults)


def test_generates_hardened_python_fastapi_bundle() -> None:
    proj = _make_project()
    specs = {s.name: s for s in generate_project_artifacts(proj)}

    assert set(specs.keys()) == {
        "Dockerfile",
        ".dockerignore",
        "docker-compose.yml",
        ".github/workflows/ci-cd.yml",
    }
    assert all(s.lint_passed for s in specs.values())

    dockerfile = specs["Dockerfile"].content
    assert "FROM python:3.11-slim" in dockerfile
    assert "USER appuser" in dockerfile
    assert "HEALTHCHECK" in dockerfile
    assert "EXPOSE 8000" in dockerfile
    assert 'CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]' in dockerfile

    ci = specs[".github/workflows/ci-cd.yml"].content
    assert "pytest -v" in ci
    assert "docker/build-push-action@v6" in ci


def test_generates_multistage_react_vite_and_nextjs_configs() -> None:
    react_proj = _make_project(
        name="Portfolio UI",
        detected_stack="node-react",
        framework="React (Vite)",
        runtime_version="20",
        package_manager="npm",
        entrypoint="nginx -g 'daemon off;'",
        port=8080,
        test_framework="vitest",
        files_json=json.dumps(["package.json", "package-lock.json", "vite.config.ts"]),
    )
    react_specs = {s.name: s for s in generate_project_artifacts(react_proj)}
    assert all(s.lint_passed for s in react_specs.values())
    assert "nginxinc/nginx-unprivileged:1.27-alpine" in react_specs["Dockerfile"].content
    assert "COPY --from=builder /app/dist /usr/share/nginx/html" in react_specs["Dockerfile"].content
    assert "npm ci" in react_specs["Dockerfile"].content

    next_proj = _make_project(
        name="Campus Portal",
        detected_stack="node-nextjs",
        framework="Next.js",
        runtime_version="20",
        package_manager="npm",
        entrypoint="npm run start",
        port=3000,
        test_framework="none",
        files_json=json.dumps(["package.json", "next.config.mjs"]),
    )
    next_specs = {s.name: s for s in generate_project_artifacts(next_proj)}
    assert all(s.lint_passed for s in next_specs.values())
    assert "USER nextjs" in next_specs["Dockerfile"].content
    assert "EXPOSE 3000" in next_specs["Dockerfile"].content


def test_port_override_and_unknown_stack_rejection() -> None:
    proj = _make_project()
    specs = {s.name: s for s in generate_project_artifacts(proj, port_override=9090, python_version_override="3.12")}
    assert "FROM python:3.12-slim" in specs["Dockerfile"].content
    assert "EXPOSE 9090" in specs["Dockerfile"].content
    assert '"9090:9090"' in specs["docker-compose.yml"].content

    unknown_proj = _make_project(detected_stack="unknown", framework="Unknown")
    with pytest.raises(ValueError, match="unknown"):
        generate_project_artifacts(unknown_proj)


def test_artifact_linter_catches_insecure_patterns() -> None:
    ok, _ = lint_generated_artifact("Dockerfile", "FROM python:latest\nCMD [\"python\"]\n")
    assert ok is False

    ci_bad, notes = lint_generated_artifact(
        ".github/workflows/ci-cd.yml",
        "on: push\npermissions: {}\njobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - run: echo ${{ github.event.issue.title }}",
    )
    assert ci_bad is False
    assert any("github.event" in n for n in notes)
