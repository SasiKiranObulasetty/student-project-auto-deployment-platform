"""ORM models and Pydantic schemas for projects, pipeline runs, and artifacts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from backend.db import Base


def utcnow() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class Project(Base):
    """Registered student project inspected by the platform."""

    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), nullable=False)  # workspace | metadata
    workspace_rel_path: Mapped[str | None] = mapped_column(String(255), nullable=True)
    detected_stack: Mapped[str] = mapped_column(String(64), nullable=False)
    framework: Mapped[str] = mapped_column(String(64), nullable=False)
    runtime_version: Mapped[str] = mapped_column(String(32), nullable=False)
    package_manager: Mapped[str] = mapped_column(String(32), nullable=False)
    entrypoint: Mapped[str] = mapped_column(String(255), nullable=False)
    port: Mapped[int] = mapped_column(Integer, nullable=False, default=8000)
    test_framework: Mapped[str] = mapped_column(String(64), nullable=False, default="none")
    readiness_score: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    warnings_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    dependencies_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    files_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    deploy_state: Mapped[str] = mapped_column(String(32), nullable=False, default="inspected")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, onupdate=utcnow
    )

    artifacts: Mapped[list["GeneratedArtifact"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="GeneratedArtifact.id",
    )
    pipeline_runs: Mapped[list["PipelineRun"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="PipelineRun.id.desc()",
    )


class GeneratedArtifact(Base):
    """Generated DevOps configuration artifact (Dockerfile, CI YAML, etc.)."""

    __tablename__ = "generated_artifacts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    artifact_type: Mapped[str] = mapped_column(String(48), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    lint_passed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    lint_notes_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    project: Mapped[Project] = relationship(back_populates="artifacts")


class PipelineRun(Base):
    """Auto-deployment pipeline execution tracking stages from inspect to deploy."""

    __tablename__ = "pipeline_runs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    current_stage: Mapped[str] = mapped_column(String(32), nullable=False, default="inspect")
    target_env: Mapped[str] = mapped_column(String(32), nullable=False, default="staging")
    run_live_tests: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    deploy_url: Mapped[str | None] = mapped_column(String(255), nullable=True)
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    project: Mapped[Project] = relationship(back_populates="pipeline_runs")
    stage_logs: Mapped[list["PipelineStageLog"]] = relationship(
        back_populates="pipeline_run",
        cascade="all, delete-orphan",
        order_by="PipelineStageLog.stage_order",
    )


class PipelineStageLog(Base):
    """Per-stage log entry inside a pipeline run."""

    __tablename__ = "pipeline_stage_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, index=True)
    run_id: Mapped[int] = mapped_column(
        ForeignKey("pipeline_runs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    stage: Mapped[str] = mapped_column(String(32), nullable=False)
    stage_order: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    command: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    exit_code: Mapped[int | None] = mapped_column(Integer, nullable=True)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    stdout: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stderr: Mapped[str] = mapped_column(Text, nullable=False, default="")
    message: Mapped[str] = mapped_column(Text, nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    pipeline_run: Mapped[PipelineRun] = relationship(back_populates="stage_logs")


# ---------------------------------------------------------------------------
# Pydantic Request & Response Schemas
# ---------------------------------------------------------------------------


class WorkspaceInspectRequest(BaseModel):
    """Request payload to inspect an allowed sandboxed workspace directory."""

    workspace_path: str = Field(..., min_length=1, max_length=160)
    project_name: str | None = Field(default=None, min_length=1, max_length=120)
    auto_generate: bool = Field(default=True)


class MetadataInspectRequest(BaseModel):
    """Request payload to inspect submitted project metadata without local disk access."""

    project_name: str = Field(..., min_length=1, max_length=120)
    files: list[str] = Field(..., min_length=1, max_length=200)
    requirements_txt: str | None = Field(default=None, max_length=50000)
    package_json: str | None = Field(default=None, max_length=50000)
    pyproject_toml: str | None = Field(default=None, max_length=50000)
    entrypoint_hint: str | None = Field(default=None, max_length=200)
    auto_generate: bool = Field(default=True)

    @field_validator("project_name")
    @classmethod
    def clean_project_name(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("project_name cannot be blank")
        return stripped


class GenerateArtifactsRequest(BaseModel):
    """Optional customization overrides when generating deployment artifacts."""

    port: int | None = Field(default=None, ge=1, le=65535)
    entrypoint: str | None = Field(default=None, min_length=1, max_length=200)
    python_version: str | None = Field(default=None, pattern=r"^3\.(10|11|12|13)$")
    node_version: str | None = Field(default=None, pattern=r"^(18|20|22)$")


class PipelineTriggerRequest(BaseModel):
    """Request payload to run the inspect -> test -> package -> deploy pipeline."""

    target_env: str = Field(default="staging", pattern=r"^(preview|staging|production)$")
    run_live_tests: bool = Field(default=True)


class SecurityCheckRequest(BaseModel):
    """Request payload for running an allowlisted validation command in a workspace."""

    workspace_path: str = Field(..., min_length=1, max_length=160)
    command_key: str = Field(..., min_length=1, max_length=64)
    extra_args: list[str] = Field(default_factory=list, max_length=5)


class WorkspaceEntry(BaseModel):
    """Available sample workspace metadata."""

    name: str
    relative_path: str
    file_count: int
    sample_files: list[str]


class ArtifactResponse(BaseModel):
    """Serialized generated artifact."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    name: str
    artifact_type: str
    content: str
    lint_passed: bool
    lint_notes: list[str]
    created_at: datetime

    @classmethod
    def from_orm_obj(cls, obj: GeneratedArtifact) -> "ArtifactResponse":
        return cls(
            id=obj.id,
            project_id=obj.project_id,
            name=obj.name,
            artifact_type=obj.artifact_type,
            content=obj.content,
            lint_passed=obj.lint_passed,
            lint_notes=json.loads(obj.lint_notes_json or "[]"),
            created_at=obj.created_at,
        )


class StageLogResponse(BaseModel):
    """Serialized pipeline stage execution log."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    run_id: int
    stage: str
    stage_order: int
    status: str
    command: str
    exit_code: int | None
    duration_ms: int
    stdout: str
    stderr: str
    message: str
    started_at: datetime | None
    finished_at: datetime | None


class PipelineRunResponse(BaseModel):
    """Serialized pipeline run with ordered stage logs."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    project_id: int
    status: str
    current_stage: str
    target_env: str
    run_live_tests: bool
    deploy_url: str | None
    summary: str
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    stage_logs: list[StageLogResponse] = Field(default_factory=list)


class ProjectResponse(BaseModel):
    """Serialized project inspection report."""

    id: int
    name: str
    source_type: str
    workspace_rel_path: str | None
    detected_stack: str
    framework: str
    runtime_version: str
    package_manager: str
    entrypoint: str
    port: int
    test_framework: str
    readiness_score: int
    warnings: list[str]
    dependencies: list[str]
    files: list[str]
    deploy_state: str
    created_at: datetime
    updated_at: datetime
    artifacts: list[ArtifactResponse] = Field(default_factory=list)
    latest_run: PipelineRunResponse | None = None

    @classmethod
    def from_orm_obj(
        cls,
        obj: Project,
        include_artifacts: bool = True,
        include_latest_run: bool = True,
    ) -> "ProjectResponse":
        artifacts = (
            [ArtifactResponse.from_orm_obj(a) for a in obj.artifacts]
            if include_artifacts
            else []
        )
        latest_run: PipelineRunResponse | None = None
        if include_latest_run and obj.pipeline_runs:
            run_obj = obj.pipeline_runs[0]
            latest_run = PipelineRunResponse(
                id=run_obj.id,
                project_id=run_obj.project_id,
                status=run_obj.status,
                current_stage=run_obj.current_stage,
                target_env=run_obj.target_env,
                run_live_tests=run_obj.run_live_tests,
                deploy_url=run_obj.deploy_url,
                summary=run_obj.summary,
                started_at=run_obj.started_at,
                finished_at=run_obj.finished_at,
                created_at=run_obj.created_at,
                stage_logs=[
                    StageLogResponse.model_validate(s) for s in run_obj.stage_logs
                ],
            )
        return cls(
            id=obj.id,
            name=obj.name,
            source_type=obj.source_type,
            workspace_rel_path=obj.workspace_rel_path,
            detected_stack=obj.detected_stack,
            framework=obj.framework,
            runtime_version=obj.runtime_version,
            package_manager=obj.package_manager,
            entrypoint=obj.entrypoint,
            port=obj.port,
            test_framework=obj.test_framework,
            readiness_score=obj.readiness_score,
            warnings=json.loads(obj.warnings_json or "[]"),
            dependencies=json.loads(obj.dependencies_json or "[]"),
            files=json.loads(obj.files_json or "[]"),
            deploy_state=obj.deploy_state,
            created_at=obj.created_at,
            updated_at=obj.updated_at,
            artifacts=artifacts,
            latest_run=latest_run,
        )


def serialize_json_list(items: list[Any]) -> str:
    """Safely serialize a list into JSON."""
    return json.dumps(items, ensure_ascii=False)
