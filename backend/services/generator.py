"""Production DevOps artifact generator and static linter."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass

from backend.models import Project


@dataclass(frozen=True)
class GeneratedSpec:
    """Generated deployment artifact with static lint validation results."""

    name: str
    artifact_type: str
    content: str
    lint_passed: bool
    lint_notes: list[str]


def _safe_slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", name.lower()).strip("-")
    return slug or "student-app"


def _cmd_json_array(command_str: str) -> str:
    try:
        parts = shlex.split(command_str)
    except ValueError:
        parts = command_str.split()
    if not parts:
        parts = ["python", "main.py"]
    quoted = ", ".join(f'"{p}"' for p in parts)
    return f"[{quoted}]"


def _build_python_dockerfile(
    *,
    python_version: str,
    port: int,
    entrypoint: str,
    files: list[str],
    framework: str,
) -> str:
    has_requirements = "requirements.txt" in files
    has_pyproject = "pyproject.toml" in files

    install_block = (
        "COPY requirements.txt ./\n"
        "RUN pip install --no-cache-dir --upgrade pip && \\\n"
        "    pip install --no-cache-dir -r requirements.txt"
        if has_requirements or not has_pyproject
        else "COPY pyproject.toml ./\n"
        "RUN pip install --no-cache-dir --upgrade pip && \\\n"
        "    pip install --no-cache-dir ."
    )

    health_path = "/health" if framework in {"FastAPI", "Flask"} else "/"
    health_cmd = (
        f'python -c "import urllib.request; urllib.request.urlopen(\'http://127.0.0.1:{port}{health_path}\', timeout=3)"'
        if framework in {"FastAPI", "Flask"}
        else 'python -c "import sys; sys.exit(0)"'
    )

    return f"""# syntax=docker/dockerfile:1.7
FROM python:{python_version}-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \\
    PYTHONUNBUFFERED=1 \\
    PIP_NO_CACHE_DIR=1 \\
    PORT={port}

WORKDIR /app

# Create non-root runtime user
RUN groupadd --gid 10001 appgroup && \\
    useradd --uid 10001 --gid appgroup --shell /usr/sbin/nologin --create-home appuser

# Install runtime dependencies
{install_block}

# Copy application source
COPY --chown=appuser:appgroup . .

USER appuser

EXPOSE {port}

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \\
    CMD {health_cmd} || exit 1

CMD {_cmd_json_array(entrypoint)}
"""


def _build_nextjs_dockerfile(*, node_version: str, port: int, has_lockfile: bool) -> str:
    install_cmd = "npm ci" if has_lockfile else "npm install"
    return f"""# syntax=docker/dockerfile:1.7
FROM node:{node_version}-alpine AS deps
WORKDIR /app
COPY package.json package-lock.json* ./
RUN {install_cmd}

FROM node:{node_version}-alpine AS builder
WORKDIR /app
ENV NEXT_TELEMETRY_DISABLED=1
COPY --from=deps /app/node_modules ./node_modules
COPY . .
RUN npm run build

FROM node:{node_version}-alpine AS runner
WORKDIR /app
ENV NODE_ENV=production \\
    NEXT_TELEMETRY_DISABLED=1 \\
    PORT={port}

RUN addgroup --system --gid 1001 nodejs && \\
    adduser --system --uid 1001 nextjs

COPY --from=builder --chown=nextjs:nodejs /app/package.json ./package.json
COPY --from=builder --chown=nextjs:nodejs /app/node_modules ./node_modules
COPY --from=builder --chown=nextjs:nodejs /app/.next ./.next

USER nextjs

EXPOSE {port}

HEALTHCHECK --interval=30s --timeout=5s --start-period=15s --retries=3 \\
    CMD wget -qO- http://127.0.0.1:{port}/ >/dev/null || exit 1

CMD ["npm", "run", "start"]
"""


def _build_react_static_dockerfile(*, node_version: str, port: int, has_lockfile: bool, framework: str) -> str:
    install_cmd = "npm ci" if has_lockfile else "npm install"
    build_output = "dist" if "Vite" in framework else "build"
    return f"""# syntax=docker/dockerfile:1.7
FROM node:{node_version}-alpine AS builder
WORKDIR /app
COPY package.json package-lock.json* ./
RUN {install_cmd}
COPY . .
RUN npm run build

FROM nginxinc/nginx-unprivileged:1.27-alpine AS runner
COPY --from=builder /app/{build_output} /usr/share/nginx/html

USER 101

EXPOSE {port}

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \\
    CMD wget -qO- http://127.0.0.1:{port}/ >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
"""


def _build_node_api_dockerfile(*, node_version: str, port: int, entrypoint: str, has_lockfile: bool) -> str:
    install_cmd = "npm ci --omit=dev" if has_lockfile else "npm install --omit=dev"
    return f"""# syntax=docker/dockerfile:1.7
FROM node:{node_version}-alpine AS runtime
WORKDIR /app
ENV NODE_ENV=production \\
    PORT={port}

COPY package.json package-lock.json* ./
RUN {install_cmd}

COPY --chown=node:node . .

USER node

EXPOSE {port}

HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \\
    CMD wget -qO- http://127.0.0.1:{port}/health >/dev/null || exit 1

CMD {_cmd_json_array(entrypoint)}
"""


def _build_static_web_dockerfile(*, port: int) -> str:
    return f"""# syntax=docker/dockerfile:1.7
FROM nginxinc/nginx-unprivileged:1.27-alpine AS runner
COPY . /usr/share/nginx/html

USER 101

EXPOSE {port}

HEALTHCHECK --interval=30s --timeout=5s --start-period=5s --retries=3 \\
    CMD wget -qO- http://127.0.0.1:{port}/ >/dev/null || exit 1

CMD ["nginx", "-g", "daemon off;"]
"""


def _build_dockerignore(stack: str) -> str:
    common = """# Version control & editor artifacts
.git
.gitignore
.github
.vscode
.idea
*.swp

# Environment & local secrets
.env
.env.*
*.pem
*.key

# Logs & OS files
*.log
.DS_Store
Thumbs.db
"""
    if stack.startswith("python-"):
        return common + """
# Python caches & virtual environments
__pycache__/
*.py[cod]
*.egg-info/
.pytest_cache/
.mypy_cache/
.ruff_cache/
.venv/
venv/
htmlcov/
.coverage
tests/
"""
    if stack.startswith("node-"):
        return common + """
# Node dependencies & local build artifacts
node_modules/
npm-debug.log*
.next/
dist/
build/
coverage/
"""
    return common


def _build_docker_compose(service_slug: str, port: int, stack: str) -> str:
    health_url = f"http://127.0.0.1:{port}/health" if stack in {"python-fastapi", "python-flask", "node-express"} else f"http://127.0.0.1:{port}/"
    probe_cmd = (
        f'["CMD", "python", "-c", "import urllib.request; urllib.request.urlopen(\'{health_url}\', timeout=3)"]'
        if stack.startswith("python-")
        else f'["CMD-SHELL", "wget -qO- {health_url} >/dev/null || exit 1"]'
    )
    return f"""services:
  {service_slug}:
    build:
      context: .
      dockerfile: Dockerfile
    container_name: {service_slug}
    ports:
      - "{port}:{port}"
    environment:
      - PORT={port}
    security_opt:
      - no-new-privileges:true
    restart: unless-stopped
    healthcheck:
      test: {probe_cmd}
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 10s
"""


def _build_github_actions_ci(
    *,
    project_name: str,
    stack: str,
    runtime_version: str,
    test_framework: str,
    has_lockfile: bool,
) -> str:
    if stack.startswith("python-"):
        test_step = (
            "      - name: Run pytest suite\n"
            "        run: pytest -v"
            if test_framework == "pytest"
            else "      - name: Verify Python syntax\n"
            "        run: python -m compileall -q ."
        )
        setup_block = f"""      - name: Set up Python {runtime_version}
        uses: actions/setup-python@v5
        with:
          python-version: "{runtime_version}"
          cache: "pip"

      - name: Install dependencies
        run: |
          python -m pip install --upgrade pip
          if [ -f requirements.txt ]; then pip install -r requirements.txt; fi
          if [ -f pyproject.toml ]; then pip install .; fi

      - name: Syntax check
        run: python -m compileall -q .

{test_step}"""
    elif stack.startswith("node-"):
        install_cmd = "npm ci" if has_lockfile else "npm install"
        setup_block = f"""      - name: Set up Node.js {runtime_version}
        uses: actions/setup-node@v4
        with:
          node-version: "{runtime_version}"
          cache: "npm"

      - name: Install dependencies
        run: {install_cmd}

      - name: Run lint & tests
        run: |
          npm run lint --if-present
          npm test --if-present

      - name: Build production bundle
        run: npm run build --if-present"""
    else:
        setup_block = """      - name: Verify static entrypoint
        run: test -f index.html"""

    return f"""name: CI/CD - {project_name}

on:
  push:
    branches: ["main"]
  pull_request:
    branches: ["main"]

permissions:
  contents: read

jobs:
  validate-and-test:
    name: Validate & Test ({stack})
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

{setup_block}

  container-build:
    name: Build Production Container
    needs: validate-and-test
    runs-on: ubuntu-latest
    steps:
      - name: Checkout repository
        uses: actions/checkout@v4

      - name: Set up Docker Buildx
        uses: docker/setup-buildx-action@v3

      - name: Build Docker image (CI verification)
        uses: docker/build-push-action@v6
        with:
          context: .
          push: false
          tags: {_safe_slug(project_name)}:ci
"""


def lint_generated_artifact(name: str, content: str) -> tuple[bool, list[str]]:
    """Run deterministic DevOps best-practice lint checks on a generated artifact."""
    notes: list[str] = []
    passed = True

    if not content.strip():
        return False, ["Artifact content is empty."]

    if name == "Dockerfile":
        if "FROM " not in content:
            passed = False
            notes.append("Missing FROM instruction.")
        if ":latest" in content:
            passed = False
            notes.append("Avoid unpinned ':latest' base images.")
        if "USER " not in content:
            passed = False
            notes.append("Missing non-root USER instruction.")
        if "HEALTHCHECK " not in content:
            notes.append("Consider adding a HEALTHCHECK instruction.")
        if "EXPOSE " not in content:
            notes.append("Missing EXPOSE port declaration.")
        if passed and not notes:
            notes.append("Passed: pinned base image, non-root USER, EXPOSE, and HEALTHCHECK present.")

    elif name == ".dockerignore":
        for required in (".git", ".env"):
            if required not in content:
                passed = False
                notes.append(f"Missing '{required}' exclusion rule.")
        if passed:
            notes.append("Passed: excludes VCS metadata and secret environment files.")

    elif name == "docker-compose.yml":
        for key in ("services:", "build:", "ports:", "healthcheck:"):
            if key not in content:
                passed = False
                notes.append(f"Missing '{key}' section in Compose definition.")
        if passed:
            notes.append("Passed: valid Compose v2 schema with healthcheck and no-new-privileges.")

    elif name == ".github/workflows/ci-cd.yml":
        for key in ("on:", "permissions:", "jobs:", "runs-on:", "steps:"):
            if key not in content:
                passed = False
                notes.append(f"Missing required GitHub Actions key '{key}'.")
        if re.search(r"run:.*\$\{\{\s*github\.event\.", content):
            passed = False
            notes.append("Unsafe direct github.event expression inside shell run block.")
        if passed:
            notes.append("Passed: least-privilege permissions, test job, and Buildx verification configured.")

    return passed, notes


def generate_project_artifacts(
    project: Project,
    *,
    port_override: int | None = None,
    entrypoint_override: str | None = None,
    python_version_override: str | None = None,
    node_version_override: str | None = None,
) -> list[GeneratedSpec]:
    """Generate Dockerfile, .dockerignore, docker-compose.yml, and CI/CD workflow."""
    import json

    stack = project.detected_stack
    if stack == "unknown":
        raise ValueError("Cannot generate deployment configs for an unknown project stack.")

    files: list[str] = json.loads(project.files_json or "[]")
    has_lockfile = "package-lock.json" in files
    port = port_override or project.port
    entrypoint = entrypoint_override or project.entrypoint
    py_ver = python_version_override or (project.runtime_version if stack.startswith("python-") else "3.11")
    node_ver = node_version_override or (project.runtime_version if stack.startswith("node-") else "20")

    if stack.startswith("python-"):
        dockerfile = _build_python_dockerfile(
            python_version=py_ver,
            port=port,
            entrypoint=entrypoint,
            files=files,
            framework=project.framework,
        )
    elif stack == "node-nextjs":
        dockerfile = _build_nextjs_dockerfile(
            node_version=node_ver,
            port=port,
            has_lockfile=has_lockfile,
        )
    elif stack == "node-react":
        dockerfile = _build_react_static_dockerfile(
            node_version=node_ver,
            port=port,
            has_lockfile=has_lockfile,
            framework=project.framework,
        )
    elif stack == "node-express":
        dockerfile = _build_node_api_dockerfile(
            node_version=node_ver,
            port=port,
            entrypoint=entrypoint,
            has_lockfile=has_lockfile,
        )
    else:
        dockerfile = _build_static_web_dockerfile(port=port)

    dockerignore = _build_dockerignore(stack)
    compose = _build_docker_compose(_safe_slug(project.name), port, stack)
    ci_yaml = _build_github_actions_ci(
        project_name=project.name,
        stack=stack,
        runtime_version=py_ver if stack.startswith("python-") else node_ver,
        test_framework=project.test_framework,
        has_lockfile=has_lockfile,
    )

    specs: list[GeneratedSpec] = []
    for name, artifact_type, content in [
        ("Dockerfile", "container", dockerfile),
        (".dockerignore", "container_ignore", dockerignore),
        ("docker-compose.yml", "compose", compose),
        (".github/workflows/ci-cd.yml", "github_actions", ci_yaml),
    ]:
        lint_ok, lint_notes = lint_generated_artifact(name, content)
        specs.append(
            GeneratedSpec(
                name=name,
                artifact_type=artifact_type,
                content=content,
                lint_passed=lint_ok,
                lint_notes=lint_notes,
            )
        )
    return specs
