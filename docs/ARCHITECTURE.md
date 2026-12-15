# Architecture & Security Design

## 1. System Overview

The **Student Project Auto-Deployment Platform** solves a common student engineering bottleneck: converting raw coursework repositories (FastAPI, Flask, React/Vite, Next.js, Node APIs) into reproducible, security-hardened container deployments and CI/CD workflows without trial-and-error YAML debugging.

```mermaid
flowchart LR
    UI["Web Control Plane (/)"] -->|HTTP JSON| API["FastAPI Backend (backend/app.py)"]
    API --> Sandbox["Sandbox Guard (services/sandbox.py)"]
    Sandbox -->|Path Verified| Inspector["Stack Detector (services/inspector.py)"]
    Inspector --> Generator["Artifact Generator & Linter (services/generator.py)"]
    API --> Pipeline["Pipeline Engine (services/pipeline.py)"]
    Pipeline -->|1. Inspect| Inspector
    Pipeline -->|2. Test (Allowlisted Subprocess)| Sandbox
    Pipeline -->|3. Package| Generator
    Pipeline -->|4. Deploy (Dry-Run Contract)| DB[(SQLite via SQLAlchemy)]
```

## 2. Security Threat Model & Controls

### Path Traversal Prevention (`resolve_safe_workspace_path`)
- Rejects empty inputs, null bytes (`\x00`), URL-encoded traversal (`%2e%2e`), absolute POSIX/Windows paths (`/`, `\`, `C:\`), and `..` segments.
- Validates every segment against `^[A-Za-z0-9._-]+$`.
- Checks intermediate symlinks and asserts `target.resolve().is_relative_to(base_dir.resolve())`.
- Returns HTTP `403 Forbidden` (or `400 Bad Request` on blank input) on any violation.

### Command Injection Prevention (`validate_allowlisted_command`, `execute_allowlisted_command`)
- Subprocesses are invoked with `shell=False` and static argument arrays built from an explicit allowlist (`python_syntax_check`, `pytest_run`).
- Extra arguments are checked against a per-command safe flag set and rejected if any shell metacharacter (`; & | \` $ > < ! ( ) ' " \n \r`) appears.
- Subprocesses run inside a stripped environment (`PATH`, `CI=true`, `PYTHONDONTWRITEBYTECODE=1`) with an enforced timeout (`SPADP_COMMAND_TIMEOUT`, default `15s`).

## 3. Pipeline State Machine

```mermaid
stateDiagram-v2
    [*] --> queued
    queued --> running
    running --> succeeded : All 4 stages pass
    running --> failed : Inspect, Test, or Package fails

    state running {
        [*] --> inspect
        inspect --> test : Stack detected
        inspect --> halted : Unknown stack / path error
        test --> package : Allowlisted checks pass
        test --> halted : Syntax/test/manifest error
        package --> deploy : Artifacts generated & linted
        package --> halted : Lint failure
        deploy --> [*] : Dry-run preview verified
    }
```

When a stage fails, all subsequent stages transition deterministically from `pending` to `skipped` and invalid backward transitions raise `ValueError`.

## 4. Database Schema (SQLite)
- `projects`: detected stack, framework, runtime, entrypoint, port, readiness score, warnings, dependencies, file manifest, and `deploy_state`.
- `generated_artifacts`: generated `Dockerfile`, `.dockerignore`, `docker-compose.yml`, `.github/workflows/ci-cd.yml` plus lint pass/fail status and notes.
- `pipeline_runs`: run lifecycle status (`queued`, `running`, `succeeded`, `failed`), target environment, preview URL, summary, and timestamps.
- `pipeline_stage_logs`: ordered stage records (`inspect`, `test`, `package`, `deploy`) with command, exit code, duration, stdout, and stderr.
