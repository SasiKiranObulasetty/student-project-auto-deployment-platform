# Student Project Auto-Deployment Platform

A security-hardened DevOps & platform engineering control plane that inspects student repositories or project metadata, detects the application stack, auto-generates production-ready container and CI/CD configurations, and executes isolated validation pipelines (`inspect -> test -> package -> deploy`).

---

## Overview & Problem

Students building portfolio and coursework applications frequently struggle with the last mile of software delivery:
- Writing secure, non-root, multi-stage `Dockerfile` and `.dockerignore` files instead of shipping bloated images or leaking `.env` secrets.
- Configuring reproducible `docker-compose.yml` healthchecks and GitHub Actions CI workflows without syntax or permission misconfigurations.
- Understanding why builds or tests fail across stages before deploying to cloud hosts.

The **Student Project Auto-Deployment Platform** solves this by analyzing either a sandboxed local workspace or submitted project metadata, surfacing readiness warnings, generating lint-validated DevOps bundles, and running a deterministic 4-stage pipeline with full stage logs.

---

## Motivation & Objectives

1. **Automated Stack & Entrypoint Detection**: Accurately classify Python (`FastAPI`, `Flask`, generic Python) and Node.js (`Next.js`, `React / Vite`, `Express / Node API`, static web) projects along with runtime versions, ports, dependencies, and test frameworks.
2. **Hardened Config Scaffolding**: Generate non-root, pinned-version `Dockerfile`s, `.dockerignore`, `docker-compose.yml`, and least-privilege `.github/workflows/ci-cd.yml` pipelines with built-in static linting.
3. **Defense-in-Depth Sandboxing**: Block path traversal (`..`, URL-encoded `%2e%2e`, drive prefixes, null bytes, symlink escapes) and shell command injection (`shell=False`, strict command allowlisting, sanitized environment variables, and execution timeouts).
4. **Traceable Pipeline State Machine**: Persist projects, generated artifacts, pipeline runs, and per-stage execution logs in SQLite with strict state transition guards.

---

## Key Features

- **Project Inspector & Stack Detector**:
  - Inspects sandboxed sample workspaces under `data/sample_workspaces/` or custom submitted metadata (`files`, `requirements.txt`, `package.json`, `pyproject.toml`).
  - Computes a 0–100 DevOps readiness score and flags security/hygiene issues (`.env` files committed, hardcoded key patterns, missing lockfiles or tests, invalid `package.json`).
- **Auto-Generated Production Artifacts + Linter**:
  - Generates `Dockerfile`, `.dockerignore`, `docker-compose.yml`, and `.github/workflows/ci-cd.yml` tailored to each stack.
  - Supports port, entrypoint, and runtime version overrides (`POST /api/projects/{id}/generate`).
  - Built-in static linter verifies non-root `USER`, `HEALTHCHECK`, pinned tags, and safe GitHub Actions syntax.
- **4-Stage Pipeline Runner (`inspect -> test -> package -> deploy`)**:
  - Runs isolated `python -m compileall` and `pytest` checks for Python workspaces or manifest/security audits for Node/metadata projects.
  - Halts cleanly on failure, marking downstream stages `skipped` and capturing `stdout`, `stderr`, exit code, and millisecond duration.
- **Interactive Web Control Plane (`/`)**:
  - Responsive dark-mode UI served directly by FastAPI with sample workspace picker, custom metadata presets, live Sandbox Security Probe, stage log viewer, and tabbed artifact preview/copy/download.

---

## Tech Stack

| Layer | Technology |
| :--- | :--- |
| **Backend API** | Python 3.11+, FastAPI, Uvicorn, Pydantic v2 |
| **Persistence** | SQLite + SQLAlchemy 2.x ORM (`backend/db.py`, `backend/models.py`) |
| **Security & Sandboxing** | `pathlib` containment checks, `subprocess.run(..., shell=False)` allowlist |
| **Frontend UI** | Vanilla HTML5, CSS3, ES2022 Fetch API (`frontend/`) |
| **Testing** | `pytest`, `httpx` / FastAPI `TestClient` |
| **Container & Cloud Configs** | Docker, Docker Compose, GitHub Actions, Render (`deploy/`) |

---

## Architecture

```mermaid
flowchart LR
    UI["Web Control Plane (/)"] -->|REST JSON| API["FastAPI App (backend/app.py)"]
    API --> Sandbox["Sandbox Guard (backend/services/sandbox.py)"]
    Sandbox -->|Path & Allowlist Verified| Inspector["Stack Detector (backend/services/inspector.py)"]
    Inspector --> Generator["Artifact Generator & Linter (backend/services/generator.py)"]
    API --> Pipeline["Pipeline Engine (backend/services/pipeline.py)"]
    Pipeline -->|1. Inspect| Inspector
    Pipeline -->|2. Test| Sandbox
    Pipeline -->|3. Package| Generator
    Pipeline -->|4. Deploy Dry-Run| DB[(SQLite DB)]
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for the security threat model, state diagram, and schema overview.

---

## Directory Structure

```text
Student_Project_Auto_Deployment_Platform/
├── backend/
│   ├── __init__.py
│   ├── app.py                   # FastAPI routes, lifespan, static frontend mount
│   ├── config.py                # Env-driven runtime configuration
│   ├── db.py                    # SQLAlchemy engine, session dependency, init_db
│   ├── models.py                # ORM models & Pydantic v2 request/response schemas
│   └── services/
│       ├── __init__.py
│       ├── generator.py         # Dockerfile, .dockerignore, Compose, GitHub Actions generator + linter
│       ├── inspector.py         # Stack detector, entrypoint inference, readiness scoring
│       ├── pipeline.py          # 4-stage pipeline state machine & log recorder
│       └── sandbox.py           # Path-traversal guard & allowlisted subprocess runner
├── data/
│   └── sample_workspaces/       # Safe sandboxed student sample repositories
│       ├── fastapi-student-api/
│       ├── react-vite-portfolio/
│       ├── nextjs-campus-portal/
│       └── broken-python-syntax/
├── deploy/
│   ├── .env.example
│   ├── Dockerfile
│   ├── docker-compose.yml
│   └── render.yaml
├── docs/
│   └── ARCHITECTURE.md
├── frontend/
│   ├── index.html
│   ├── styles.css
│   └── app.js
├── tests/
│   ├── conftest.py              # Isolated tmp_path SQLite DB & FastAPI TestClient
│   ├── test_artifact_generation.py
│   ├── test_pipeline_and_api.py
│   ├── test_security_sandbox.py
│   └── test_stack_detection.py
├── .gitignore
├── requirements.txt
└── README.md
```

---

## Prerequisites & Setup

- **Python**: 3.11 or newer
- **Virtual environment & dependencies**:

```bash
python -m venv .venv
# Linux/macOS:
source .venv/bin/activate
# Windows PowerShell:
# .\.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

---

## Environment Variables

Copy `deploy/.env.example` or export as needed (all variables have safe relative defaults):

| Variable | Default | Description |
| :--- | :--- | :--- |
| `SPADP_DATABASE_URL` | `sqlite:///data/platform.db` | SQLAlchemy database URL |
| `SPADP_WORKSPACE_ROOT` | `data/sample_workspaces` | Allowed root directory for sandboxed workspace inspection |
| `SPADP_COMMAND_TIMEOUT` | `15` | Timeout in seconds (clamped `1..60`) for allowlisted validation commands |

---

## Verified Run & Test Commands

### Run the Automated Test Suite

Executed from the project root directory:

```bash
python -m pytest tests -v
```

**Verified Test Result**: `30 passed` (`0 failed`) across `tests/test_stack_detection.py`, `tests/test_artifact_generation.py`, `tests/test_security_sandbox.py`, and `tests/test_pipeline_and_api.py`, using isolated temporary SQLite databases via `tmp_path`.

### Start the Application Locally

```bash
uvicorn backend.app:app --host 0.0.0.0 --port 8000 --reload
```

Then open `http://127.0.0.1:8000/` for the web UI, `http://127.0.0.1:8000/docs` for OpenAPI documentation, and `http://127.0.0.1:8000/health` for health checks.

---

## Deployment (`deploy/`)

Production deployment manifests are provided in `deploy/`:
- `deploy/Dockerfile`: Non-root `python:3.11-slim` image running `uvicorn backend.app:app` with a `/health` check.
- `deploy/docker-compose.yml`: Compose service definition with persistent volume for SQLite, `no-new-privileges:true`, and healthcheck.
- `deploy/render.yaml`: Render Web Service blueprint.

> **Verification Note**: `deploy/Dockerfile` and `deploy/docker-compose.yml` are ready for container environments; because a Docker daemon is not installed on the local Windows build host, container image builds were not executed locally.

---

## Limitations

- **Simulated Dry-Run Deployment Stage**: The `deploy` pipeline stage validates packaged artifacts and generates a deterministic preview deployment contract (`deployed_dry_run`) rather than pushing images to an external container registry or provisioning live cloud infrastructure.
- **Node Live Test Execution**: Python workspaces execute real isolated `compileall` and `pytest` subprocesses when `run_live_tests=true`, whereas Node.js and metadata-only submissions run deterministic manifest and security audits so the platform does not require a host `npm` installation.
- **Single-Host SQLite Persistence**: Default storage uses SQLite for zero-config local execution and testing; multi-replica production deployments should switch `SPADP_DATABASE_URL` to a managed relational database.
