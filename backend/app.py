"""FastAPI application entrypoint for Student Project Auto-Deployment Platform."""

from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session, joinedload

from backend.config import PROJECT_ROOT, get_settings
from backend.db import get_db, init_db
from backend.models import (
    ArtifactResponse,
    GenerateArtifactsRequest,
    GeneratedArtifact,
    MetadataInspectRequest,
    PipelineRun,
    PipelineRunResponse,
    PipelineTriggerRequest,
    Project,
    ProjectResponse,
    SecurityCheckRequest,
    StageLogResponse,
    WorkspaceEntry,
    WorkspaceInspectRequest,
    serialize_json_list,
)
from backend.services.generator import generate_project_artifacts
from backend.services.inspector import (
    IGNORED_DIRS,
    analyze_project_snapshot,
    inspect_workspace_directory,
)
from backend.services.pipeline import execute_pipeline
from backend.services.sandbox import (
    SecurityViolationError,
    WorkspaceNotFoundError,
    execute_allowlisted_command,
    resolve_safe_workspace_path,
)

FRONTEND_DIR = PROJECT_ROOT / "frontend"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """Initialize database schema cleanly on startup."""
    init_db()
    yield


app = FastAPI(
    title="Student Project Auto-Deployment Platform",
    description=(
        "Inspects student repositories or metadata, detects technology stacks, "
        "auto-generates hardened Dockerfiles & GitHub Actions CI/CD pipelines, "
        "and runs isolated validation checks."
    ),
    version="1.0.0",
    lifespan=lifespan,
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


def _get_project_or_404(db: Session, project_id: int) -> Project:
    project = (
        db.query(Project)
        .options(
            joinedload(Project.artifacts),
            joinedload(Project.pipeline_runs).joinedload(PipelineRun.stage_logs),
        )
        .filter(Project.id == project_id)
        .first()
    )
    if project is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found.",
        )
    return project


def _list_available_workspaces() -> list[WorkspaceEntry]:
    settings = get_settings()
    root = settings.workspace_root
    if not root.exists() or not root.is_dir():
        return []

    entries: list[WorkspaceEntry] = []
    for child in sorted(root.iterdir(), key=lambda p: p.name.lower()):
        if not child.is_dir() or child.is_symlink():
            continue
        files: list[str] = []
        for sub in sorted(child.rglob("*")):
            if sub.is_file() and not sub.is_symlink():
                rel_parts = sub.relative_to(child).parts
                if any(part in IGNORED_DIRS for part in rel_parts):
                    continue
                files.append(sub.relative_to(child).as_posix())
        entries.append(
            WorkspaceEntry(
                name=child.name,
                relative_path=child.name,
                file_count=len(files),
                sample_files=files[:8],
            )
        )
    return entries


def _replace_artifacts(
    db: Session,
    project: Project,
    *,
    port_override: int | None = None,
    entrypoint_override: str | None = None,
    python_version_override: str | None = None,
    node_version_override: str | None = None,
) -> list[GeneratedArtifact]:
    specs = generate_project_artifacts(
        project,
        port_override=port_override,
        entrypoint_override=entrypoint_override,
        python_version_override=python_version_override,
        node_version_override=node_version_override,
    )
    db.query(GeneratedArtifact).filter(GeneratedArtifact.project_id == project.id).delete()
    created: list[GeneratedArtifact] = []
    for spec in specs:
        art = GeneratedArtifact(
            project_id=project.id,
            name=spec.name,
            artifact_type=spec.artifact_type,
            content=spec.content,
            lint_passed=spec.lint_passed,
            lint_notes_json=serialize_json_list(spec.lint_notes),
        )
        db.add(art)
        created.append(art)
    db.flush()
    return created


# ---------------------------------------------------------------------------
# UI & Health Routes
# ---------------------------------------------------------------------------


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Frontend bundle not found.")
    return FileResponse(index_path)


@app.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Check service liveness, database connectivity, and workspace availability."""
    settings = get_settings()
    db.execute(text("SELECT 1"))
    workspaces = _list_available_workspaces()
    return {
        "status": "ok",
        "app": settings.app_name,
        "version": settings.app_version,
        "database": "connected",
        "sample_workspaces": len(workspaces),
    }


# ---------------------------------------------------------------------------
# Workspace & Project Inspection Routes
# ---------------------------------------------------------------------------


@app.get("/api/workspaces", response_model=list[WorkspaceEntry])
def list_workspaces() -> list[WorkspaceEntry]:
    """List sandboxed sample student workspaces allowed for inspection."""
    return _list_available_workspaces()


@app.get("/api/projects", response_model=list[ProjectResponse])
def list_projects(db: Session = Depends(get_db)) -> list[ProjectResponse]:
    """List all inspected projects with latest run and artifact summaries."""
    projects = (
        db.query(Project)
        .options(
            joinedload(Project.artifacts),
            joinedload(Project.pipeline_runs).joinedload(PipelineRun.stage_logs),
        )
        .order_by(Project.updated_at.desc(), Project.id.desc())
        .all()
    )
    return [ProjectResponse.from_orm_obj(p) for p in projects]


@app.post(
    "/api/projects/inspect-workspace",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
def inspect_workspace(
    payload: WorkspaceInspectRequest,
    db: Session = Depends(get_db),
) -> ProjectResponse:
    """Inspect a sandboxed project folder under the allowed sample workspace."""
    settings = get_settings()
    try:
        safe_dir = resolve_safe_workspace_path(
            settings.workspace_root, payload.workspace_path, must_exist=True
        )
    except SecurityViolationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkspaceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    report = inspect_workspace_directory(safe_dir, project_name=payload.project_name)
    rel_path = safe_dir.relative_to(settings.workspace_root.resolve()).as_posix()

    project = Project(
        name=report.name,
        source_type="workspace",
        workspace_rel_path=rel_path,
        detected_stack=report.detected_stack,
        framework=report.framework,
        runtime_version=report.runtime_version,
        package_manager=report.package_manager,
        entrypoint=report.entrypoint,
        port=report.port,
        test_framework=report.test_framework,
        readiness_score=report.readiness_score,
        warnings_json=serialize_json_list(report.warnings),
        dependencies_json=serialize_json_list(report.dependencies),
        files_json=serialize_json_list(report.files),
        deploy_state="inspected",
    )
    db.add(project)
    db.flush()

    if payload.auto_generate and project.detected_stack != "unknown":
        _replace_artifacts(db, project)
        project.deploy_state = "packaged"

    db.commit()
    return ProjectResponse.from_orm_obj(_get_project_or_404(db, project.id))


@app.post(
    "/api/projects/inspect-metadata",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
)
def inspect_metadata(
    payload: MetadataInspectRequest,
    db: Session = Depends(get_db),
) -> ProjectResponse:
    """Inspect submitted project file list and manifest contents."""
    report = analyze_project_snapshot(
        project_name=payload.project_name,
        files=payload.files,
        requirements_txt=payload.requirements_txt,
        package_json=payload.package_json,
        pyproject_toml=payload.pyproject_toml,
        entrypoint_hint=payload.entrypoint_hint,
    )

    project = Project(
        name=report.name,
        source_type="metadata",
        workspace_rel_path=None,
        detected_stack=report.detected_stack,
        framework=report.framework,
        runtime_version=report.runtime_version,
        package_manager=report.package_manager,
        entrypoint=report.entrypoint,
        port=report.port,
        test_framework=report.test_framework,
        readiness_score=report.readiness_score,
        warnings_json=serialize_json_list(report.warnings),
        dependencies_json=serialize_json_list(report.dependencies),
        files_json=serialize_json_list(report.files),
        deploy_state="inspected",
    )
    db.add(project)
    db.flush()

    if payload.auto_generate and project.detected_stack != "unknown":
        _replace_artifacts(db, project)
        project.deploy_state = "packaged"

    db.commit()
    return ProjectResponse.from_orm_obj(_get_project_or_404(db, project.id))


@app.get("/api/projects/{project_id}", response_model=ProjectResponse)
def get_project(project_id: int, db: Session = Depends(get_db)) -> ProjectResponse:
    """Retrieve full details for a single inspected project."""
    project = _get_project_or_404(db, project_id)
    return ProjectResponse.from_orm_obj(project)


@app.delete("/api/projects/{project_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_project(project_id: int, db: Session = Depends(get_db)) -> Response:
    """Delete a project along with its generated artifacts and pipeline runs."""
    project = _get_project_or_404(db, project_id)
    db.delete(project)
    db.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# ---------------------------------------------------------------------------
# Artifact Generation & Retrieval Routes
# ---------------------------------------------------------------------------


@app.post("/api/projects/{project_id}/generate", response_model=list[ArtifactResponse])
def generate_artifacts_route(
    project_id: int,
    payload: GenerateArtifactsRequest | None = None,
    db: Session = Depends(get_db),
) -> list[ArtifactResponse]:
    """Generate or regenerate Dockerfile, .dockerignore, Compose, and CI/CD configs."""
    project = _get_project_or_404(db, project_id)
    req = payload or GenerateArtifactsRequest()
    try:
        artifacts = _replace_artifacts(
            db,
            project,
            port_override=req.port,
            entrypoint_override=req.entrypoint,
            python_version_override=req.python_version,
            node_version_override=req.node_version,
        )
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc

    if project.deploy_state == "inspected":
        project.deploy_state = "packaged"
    db.commit()
    for art in artifacts:
        db.refresh(art)
    return [ArtifactResponse.from_orm_obj(a) for a in artifacts]


@app.get("/api/projects/{project_id}/artifacts", response_model=list[ArtifactResponse])
def list_artifacts(project_id: int, db: Session = Depends(get_db)) -> list[ArtifactResponse]:
    """List all generated deployment artifacts for a project."""
    project = _get_project_or_404(db, project_id)
    return [ArtifactResponse.from_orm_obj(a) for a in project.artifacts]


@app.get("/api/projects/{project_id}/artifacts/{artifact_name:path}")
def get_single_artifact(
    project_id: int,
    artifact_name: str,
    raw: bool = Query(default=False),
    db: Session = Depends(get_db),
) -> Any:
    """Fetch a single generated artifact as JSON or plain text."""
    project = _get_project_or_404(db, project_id)
    match = next((a for a in project.artifacts if a.name == artifact_name), None)
    if match is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artifact '{artifact_name}' not found for project {project_id}.",
        )
    if raw:
        return PlainTextResponse(content=match.content)
    return ArtifactResponse.from_orm_obj(match)


# ---------------------------------------------------------------------------
# Pipeline Execution & Security Check Routes
# ---------------------------------------------------------------------------


@app.post(
    "/api/projects/{project_id}/pipelines",
    response_model=PipelineRunResponse,
    status_code=status.HTTP_201_CREATED,
)
def trigger_pipeline(
    project_id: int,
    payload: PipelineTriggerRequest | None = None,
    db: Session = Depends(get_db),
) -> PipelineRunResponse:
    """Execute the inspect -> test -> package -> deploy pipeline for a project."""
    project = _get_project_or_404(db, project_id)
    req = payload or PipelineTriggerRequest()
    run = execute_pipeline(
        db,
        project,
        target_env=req.target_env,
        run_live_tests=req.run_live_tests,
    )
    return PipelineRunResponse(
        id=run.id,
        project_id=run.project_id,
        status=run.status,
        current_stage=run.current_stage,
        target_env=run.target_env,
        run_live_tests=run.run_live_tests,
        deploy_url=run.deploy_url,
        summary=run.summary,
        started_at=run.started_at,
        finished_at=run.finished_at,
        created_at=run.created_at,
        stage_logs=[StageLogResponse.model_validate(s) for s in run.stage_logs],
    )


@app.get("/api/projects/{project_id}/pipelines", response_model=list[PipelineRunResponse])
def list_project_pipelines(
    project_id: int,
    db: Session = Depends(get_db),
) -> list[PipelineRunResponse]:
    """List pipeline runs for a project ordered newest first."""
    _get_project_or_404(db, project_id)
    runs = (
        db.query(PipelineRun)
        .options(joinedload(PipelineRun.stage_logs))
        .filter(PipelineRun.project_id == project_id)
        .order_by(PipelineRun.id.desc())
        .all()
    )
    return [
        PipelineRunResponse(
            id=r.id,
            project_id=r.project_id,
            status=r.status,
            current_stage=r.current_stage,
            target_env=r.target_env,
            run_live_tests=r.run_live_tests,
            deploy_url=r.deploy_url,
            summary=r.summary,
            started_at=r.started_at,
            finished_at=r.finished_at,
            created_at=r.created_at,
            stage_logs=[StageLogResponse.model_validate(s) for s in r.stage_logs],
        )
        for r in runs
    ]


@app.get("/api/pipelines/{run_id}", response_model=PipelineRunResponse)
def get_pipeline_run(run_id: int, db: Session = Depends(get_db)) -> PipelineRunResponse:
    """Get a specific pipeline run and all stage logs."""
    run = (
        db.query(PipelineRun)
        .options(joinedload(PipelineRun.stage_logs))
        .filter(PipelineRun.id == run_id)
        .first()
    )
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Pipeline run {run_id} not found.",
        )
    return PipelineRunResponse(
        id=run.id,
        project_id=run.project_id,
        status=run.status,
        current_stage=run.current_stage,
        target_env=run.target_env,
        run_live_tests=run.run_live_tests,
        deploy_url=run.deploy_url,
        summary=run.summary,
        started_at=run.started_at,
        finished_at=run.finished_at,
        created_at=run.created_at,
        stage_logs=[StageLogResponse.model_validate(s) for s in run.stage_logs],
    )


@app.post("/api/security/validate-check")
def run_security_allowlisted_check(payload: SecurityCheckRequest) -> dict[str, Any]:
    """Run a strictly allowlisted validation command inside a sandboxed workspace."""
    settings = get_settings()
    try:
        safe_dir = resolve_safe_workspace_path(
            settings.workspace_root, payload.workspace_path, must_exist=True
        )
        result = execute_allowlisted_command(
            safe_dir, payload.command_key, payload.extra_args
        )
    except SecurityViolationError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    except WorkspaceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return {
        "workspace": safe_dir.name,
        "command_key": result.command_key,
        "command": result.display_command,
        "exit_code": result.exit_code,
        "duration_ms": result.duration_ms,
        "timed_out": result.timed_out,
        "stdout": result.stdout,
        "stderr": result.stderr,
    }
