"""End-to-end API integration tests and pipeline state-transition tests."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from backend.models import PipelineRun, PipelineStageLog
from backend.services.pipeline import transition_run_status, transition_stage_status


def test_health_and_frontend_served(client: TestClient) -> None:
    health = client.get("/health")
    assert health.status_code == 200
    body = health.json()
    assert body["status"] == "ok"
    assert body["database"] == "connected"
    assert body["sample_workspaces"] >= 4

    index_resp = client.get("/")
    assert index_resp.status_code == 200
    assert "Student Project Auto-Deployment Platform" in index_resp.text


def test_workspaces_listing_and_successful_pipeline_flow(client: TestClient) -> None:
    ws_resp = client.get("/api/workspaces")
    assert ws_resp.status_code == 200
    names = {w["name"] for w in ws_resp.json()}
    assert {"fastapi-student-api", "react-vite-portfolio", "nextjs-campus-portal", "broken-python-syntax"} <= names

    # 1. Inspect valid FastAPI workspace
    inspect_resp = client.post(
        "/api/projects/inspect-workspace",
        json={"workspace_path": "fastapi-student-api", "auto_generate": True},
    )
    assert inspect_resp.status_code == 201
    proj = inspect_resp.json()
    proj_id = proj["id"]
    assert proj["detected_stack"] == "python-fastapi"
    assert proj["deploy_state"] == "packaged"
    assert len(proj["artifacts"]) == 4

    # 2. Trigger full 4-stage pipeline
    pipe_resp = client.post(
        f"/api/projects/{proj_id}/pipelines",
        json={"target_env": "staging", "run_live_tests": True},
    )
    assert pipe_resp.status_code == 201
    run = pipe_resp.json()
    assert run["status"] == "succeeded"
    assert run["deploy_url"] is not None
    stages = [s["stage"] for s in run["stage_logs"]]
    assert stages == ["inspect", "test", "package", "deploy"]
    assert all(s["status"] == "passed" for s in run["stage_logs"])

    # 3. Verify raw artifact download works
    raw_df = client.get(f"/api/projects/{proj_id}/artifacts/Dockerfile?raw=true")
    assert raw_df.status_code == 200
    assert "FROM python:3.11-slim" in raw_df.text

    # 4. Verify project updated to deployed_dry_run
    proj_after = client.get(f"/api/projects/{proj_id}").json()
    assert proj_after["deploy_state"] == "deployed_dry_run"


def test_broken_python_workspace_halts_pipeline_at_test_stage(client: TestClient) -> None:
    inspect_resp = client.post(
        "/api/projects/inspect-workspace",
        json={"workspace_path": "broken-python-syntax", "auto_generate": False},
    )
    assert inspect_resp.status_code == 201
    proj_id = inspect_resp.json()["id"]

    pipe_resp = client.post(
        f"/api/projects/{proj_id}/pipelines",
        json={"target_env": "preview", "run_live_tests": True},
    )
    assert pipe_resp.status_code == 201
    run = pipe_resp.json()
    assert run["status"] == "failed"

    statuses = {s["stage"]: s["status"] for s in run["stage_logs"]}
    assert statuses == {
        "inspect": "passed",
        "test": "failed",
        "package": "skipped",
        "deploy": "skipped",
    }
    test_stage = next(s for s in run["stage_logs"] if s["stage"] == "test")
    assert test_stage["exit_code"] != 0

    proj_after = client.get(f"/api/projects/{proj_id}").json()
    assert proj_after["deploy_state"] == "failed"


def test_metadata_inspection_regenerate_and_delete_cascade(client: TestClient) -> None:
    meta_resp = client.post(
        "/api/projects/inspect-metadata",
        json={
            "project_name": "Campus Notes UI",
            "files": ["package.json", "vite.config.ts", "src/App.tsx"],
            "package_json": '{"name":"campus-notes","dependencies":{"react":"^18.3.1"},"devDependencies":{"vite":"^5.4.0"}}',
            "auto_generate": True,
        },
    )
    assert meta_resp.status_code == 201
    proj_id = meta_resp.json()["id"]
    assert meta_resp.json()["detected_stack"] == "node-react"

    regen_resp = client.post(
        f"/api/projects/{proj_id}/generate",
        json={"port": 8888, "node_version": "22"},
    )
    assert regen_resp.status_code == 200
    dockerfile = next(a for a in regen_resp.json() if a["name"] == "Dockerfile")
    assert "FROM node:22-alpine" in dockerfile["content"]
    assert "EXPOSE 8888" in dockerfile["content"]

    del_resp = client.delete(f"/api/projects/{proj_id}")
    assert del_resp.status_code == 204
    assert client.get(f"/api/projects/{proj_id}").status_code == 404


def test_error_status_codes_and_state_transition_guards(client: TestClient) -> None:
    assert client.get("/api/projects/99999").status_code == 404
    assert client.get("/api/pipelines/99999").status_code == 404
    assert (
        client.post(
            "/api/projects/inspect-workspace",
            json={"workspace_path": "does-not-exist"},
        ).status_code
        == 404
    )

    unknown_proj = client.post(
        "/api/projects/inspect-metadata",
        json={"project_name": "Empty Docs", "files": ["README.md"], "auto_generate": False},
    ).json()
    assert client.post(f"/api/projects/{unknown_proj['id']}/generate").status_code == 422

    # Direct state machine transition validation
    run = PipelineRun(project_id=1, status="queued", current_stage="inspect")
    transition_run_status(run, "running")
    transition_run_status(run, "succeeded")
    with pytest.raises(ValueError, match="Invalid pipeline run state transition"):
        transition_run_status(run, "running")

    stage = PipelineStageLog(run_id=1, stage="package", stage_order=3, status="pending")
    transition_stage_status(stage, "skipped")
    with pytest.raises(ValueError, match="Invalid stage"):
        transition_stage_status(stage, "passed")
