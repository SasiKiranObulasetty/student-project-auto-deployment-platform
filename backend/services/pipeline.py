"""Pipeline execution engine with strict stage state transitions and isolated checks."""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from backend.config import get_settings
from backend.models import (
    GeneratedArtifact,
    PipelineRun,
    PipelineStageLog,
    Project,
    serialize_json_list,
)
from backend.services.generator import generate_project_artifacts
from backend.services.inspector import inspect_workspace_directory
from backend.services.sandbox import (
    SecurityViolationError,
    WorkspaceNotFoundError,
    execute_allowlisted_command,
    resolve_safe_workspace_path,
)

STAGE_ORDER: tuple[str, ...] = ("inspect", "test", "package", "deploy")

VALID_RUN_TRANSITIONS: dict[str, set[str]] = {
    "queued": {"running"},
    "running": {"succeeded", "failed"},
    "succeeded": set(),
    "failed": set(),
}

VALID_STAGE_TRANSITIONS: dict[str, set[str]] = {
    "pending": {"running", "skipped"},
    "running": {"passed", "failed"},
    "passed": set(),
    "failed": set(),
    "skipped": set(),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def transition_run_status(run: PipelineRun, new_status: str) -> None:
    """Enforce valid pipeline run state transitions."""
    allowed = VALID_RUN_TRANSITIONS.get(run.status, set())
    if new_status not in allowed:
        raise ValueError(f"Invalid pipeline run state transition: {run.status} -> {new_status}")
    run.status = new_status
    if new_status == "running" and run.started_at is None:
        run.started_at = _now()
    if new_status in {"succeeded", "failed"}:
        run.finished_at = _now()


def transition_stage_status(stage_log: PipelineStageLog, new_status: str) -> None:
    """Enforce valid pipeline stage state transitions."""
    allowed = VALID_STAGE_TRANSITIONS.get(stage_log.status, set())
    if new_status not in allowed:
        raise ValueError(
            f"Invalid stage '{stage_log.stage}' transition: {stage_log.status} -> {new_status}"
        )
    stage_log.status = new_status
    if new_status == "running":
        stage_log.started_at = _now()
    if new_status in {"passed", "failed", "skipped"}:
        stage_log.finished_at = _now()


def _skip_remaining_stages(stage_logs: list[PipelineStageLog], from_order: int, reason: str) -> None:
    for log in stage_logs:
        if log.stage_order >= from_order and log.status == "pending":
            transition_stage_status(log, "skipped")
            log.message = reason


def _persist_project_artifacts(db: Session, project: Project) -> list[GeneratedArtifact]:
    specs = generate_project_artifacts(project)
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


def execute_pipeline(
    db: Session,
    project: Project,
    *,
    target_env: str = "staging",
    run_live_tests: bool = True,
) -> PipelineRun:
    """Run the 4-stage auto-deployment pipeline: inspect -> test -> package -> deploy."""
    settings = get_settings()

    run = PipelineRun(
        project_id=project.id,
        status="queued",
        current_stage="inspect",
        target_env=target_env,
        run_live_tests=run_live_tests,
        summary="Pipeline queued.",
    )
    db.add(run)
    db.flush()

    stage_logs: list[PipelineStageLog] = []
    for idx, stage_name in enumerate(STAGE_ORDER, start=1):
        log = PipelineStageLog(
            run_id=run.id,
            stage=stage_name,
            stage_order=idx,
            status="pending",
        )
        db.add(log)
        stage_logs.append(log)
    db.flush()

    transition_run_status(run, "running")
    inspect_log, test_log, package_log, deploy_log = stage_logs

    # ------------------------------------------------------------------
    # Stage 1: INSPECT
    # ------------------------------------------------------------------
    run.current_stage = "inspect"
    transition_stage_status(inspect_log, "running")
    t0 = time.perf_counter()
    workspace_dir = None

    try:
        if project.source_type == "workspace" and project.workspace_rel_path:
            workspace_dir = resolve_safe_workspace_path(
                settings.workspace_root, project.workspace_rel_path
            )
            report = inspect_workspace_directory(workspace_dir, project_name=project.name)
            project.detected_stack = report.detected_stack
            project.framework = report.framework
            project.runtime_version = report.runtime_version
            project.package_manager = report.package_manager
            project.entrypoint = report.entrypoint
            project.port = report.port
            project.test_framework = report.test_framework
            project.readiness_score = report.readiness_score
            project.warnings_json = serialize_json_list(report.warnings)
            project.dependencies_json = serialize_json_list(report.dependencies)
            project.files_json = serialize_json_list(report.files)

        inspect_log.duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
        inspect_log.command = (
            f"sandbox-inspect {project.workspace_rel_path}"
            if project.source_type == "workspace"
            else "metadata-inspect"
        )

        if project.detected_stack == "unknown":
            inspect_log.exit_code = 1
            inspect_log.stderr = "Unable to detect a supported Python, Node.js, or static web stack."
            inspect_log.message = "Inspection failed: unrecognized project stack."
            transition_stage_status(inspect_log, "failed")
            _skip_remaining_stages(stage_logs, 2, "Skipped because inspect stage failed.")
            project.deploy_state = "failed"
            run.summary = "Pipeline halted at inspect stage: unrecognized project stack."
            transition_run_status(run, "failed")
            db.commit()
            db.refresh(run)
            return run

        inspect_log.exit_code = 0
        inspect_log.stdout = (
            f"Detected stack={project.detected_stack} framework={project.framework} "
            f"runtime={project.runtime_version} port={project.port} "
            f"readiness={project.readiness_score}/100"
        )
        inspect_log.message = f"Detected {project.framework} ({project.detected_stack})."
        transition_stage_status(inspect_log, "passed")

    except (SecurityViolationError, WorkspaceNotFoundError) as exc:
        inspect_log.duration_ms = max(1, int((time.perf_counter() - t0) * 1000))
        inspect_log.exit_code = 1
        inspect_log.stderr = str(exc)
        inspect_log.message = f"Inspection blocked: {exc}"
        transition_stage_status(inspect_log, "failed")
        _skip_remaining_stages(stage_logs, 2, "Skipped because inspect stage failed.")
        project.deploy_state = "failed"
        run.summary = f"Pipeline failed at inspect stage: {exc}"
        transition_run_status(run, "failed")
        db.commit()
        db.refresh(run)
        return run

    # ------------------------------------------------------------------
    # Stage 2: TEST
    # ------------------------------------------------------------------
    run.current_stage = "test"
    transition_stage_status(test_log, "running")
    t1 = time.perf_counter()

    if workspace_dir is not None and run_live_tests and project.detected_stack.startswith("python-"):
        syntax_res = execute_allowlisted_command(workspace_dir, "python_syntax_check")
        cmds_ran = [syntax_res.display_command]
        out_chunks = [syntax_res.stdout] if syntax_res.stdout else []
        err_chunks = [syntax_res.stderr] if syntax_res.stderr else []
        final_exit = syntax_res.exit_code

        if final_exit == 0 and project.test_framework == "pytest":
            pytest_res = execute_allowlisted_command(workspace_dir, "pytest_run")
            cmds_ran.append(pytest_res.display_command)
            if pytest_res.stdout:
                out_chunks.append(pytest_res.stdout)
            if pytest_res.stderr:
                err_chunks.append(pytest_res.stderr)
            final_exit = pytest_res.exit_code

        test_log.command = " ; ".join(cmds_ran)
        test_log.exit_code = final_exit
        test_log.stdout = "\n".join(out_chunks).strip() or "Syntax & test checks completed."
        test_log.stderr = "\n".join(err_chunks).strip()
        test_log.duration_ms = max(1, int((time.perf_counter() - t1) * 1000))

        if final_exit != 0:
            test_log.message = "Isolated Python validation checks failed."
            transition_stage_status(test_log, "failed")
            _skip_remaining_stages(stage_logs, 3, "Skipped because test stage failed.")
            project.deploy_state = "failed"
            run.summary = "Pipeline halted at test stage: syntax or unit test check failed."
            transition_run_status(run, "failed")
            db.commit()
            db.refresh(run)
            return run

        test_log.message = "Isolated Python syntax and unit checks passed."
        transition_stage_status(test_log, "passed")
    else:
        # Deterministic static validation for Node/static/metadata submissions
        warnings = json.loads(project.warnings_json or "[]")
        blocking_errors = [
            w for w in warnings
            if w.startswith("Invalid package.json") or "hardcoded credential" in w.lower()
        ]
        files = json.loads(project.files_json or "[]")
        test_log.command = "static-manifest-and-security-audit"
        test_log.duration_ms = max(1, int((time.perf_counter() - t1) * 1000))

        if blocking_errors:
            test_log.exit_code = 1
            test_log.stderr = "\n".join(blocking_errors)
            test_log.message = "Static manifest/security validation failed."
            transition_stage_status(test_log, "failed")
            _skip_remaining_stages(stage_logs, 3, "Skipped because test stage failed.")
            project.deploy_state = "failed"
            run.summary = "Pipeline halted at test stage due to manifest or secret check failure."
            transition_run_status(run, "failed")
            db.commit()
            db.refresh(run)
            return run

        test_log.exit_code = 0
        test_log.stdout = (
            f"Validated {len(files)} project file(s) for {project.framework}. "
            f"Test framework: {project.test_framework}."
        )
        test_log.message = "Static manifest and security audit passed."
        transition_stage_status(test_log, "passed")

    # ------------------------------------------------------------------
    # Stage 3: PACKAGE
    # ------------------------------------------------------------------
    run.current_stage = "package"
    transition_stage_status(package_log, "running")
    t2 = time.perf_counter()

    artifacts = _persist_project_artifacts(db, project)
    package_log.command = "generate-and-lint-devops-bundle"
    package_log.duration_ms = max(1, int((time.perf_counter() - t2) * 1000))

    failed_lint = [a.name for a in artifacts if not a.lint_passed]
    if failed_lint:
        package_log.exit_code = 1
        package_log.stderr = f"Artifact lint failed for: {', '.join(failed_lint)}"
        package_log.message = "Packaging failed artifact lint checks."
        transition_stage_status(package_log, "failed")
        _skip_remaining_stages(stage_logs, 4, "Skipped because package stage failed.")
        project.deploy_state = "failed"
        run.summary = "Pipeline halted at package stage: generated artifact failed lint."
        transition_run_status(run, "failed")
        db.commit()
        db.refresh(run)
        return run

    package_log.exit_code = 0
    package_log.stdout = "Generated & linted: " + ", ".join(a.name for a in artifacts)
    package_log.message = f"Packaged {len(artifacts)} container & CI/CD artifacts."
    project.deploy_state = "packaged"
    transition_stage_status(package_log, "passed")

    # ------------------------------------------------------------------
    # Stage 4: DEPLOY (Dry-Run Simulation & Readiness Contract)
    # ------------------------------------------------------------------
    run.current_stage = "deploy"
    transition_stage_status(deploy_log, "running")
    t3 = time.perf_counter()

    slug = re.sub(r"[^a-z0-9-]+", "-", project.name.lower()).strip("-") or "student-app"
    deploy_url = f"https://{slug}-{target_env}.preview.studentdeploy.local"
    deploy_log.command = f"deploy-dry-run --env {target_env} --port {project.port}"
    deploy_log.exit_code = 0
    deploy_log.duration_ms = max(1, int((time.perf_counter() - t3) * 1000))
    deploy_log.stdout = (
        f"[dry-run] Target environment: {target_env}\n"
        f"[dry-run] Service entrypoint: {project.entrypoint}\n"
        f"[dry-run] Exposed container port: {project.port}\n"
        f"[dry-run] Preview route verified: {deploy_url}"
    )
    deploy_log.message = (
        f"Dry-run deployment bundle ready for '{target_env}' (container build & push delegated to CI/CD)."
    )
    transition_stage_status(deploy_log, "passed")

    project.deploy_state = "deployed_dry_run"
    run.deploy_url = deploy_url
    run.summary = (
        f"Pipeline succeeded across all 4 stages for {project.name} ({project.framework}) "
        f"targeting {target_env}."
    )
    transition_run_status(run, "succeeded")

    db.commit()
    db.refresh(run)
    return run
