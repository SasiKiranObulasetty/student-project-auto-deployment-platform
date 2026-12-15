"""Project inspection and technology stack detection service."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

IGNORED_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".pytest_cache", "dist", "build", ".next"}
MAX_READ_BYTES = 64_000
_SECRET_LEAK_RE = re.compile(r"(AKIA[0-9A-Z]{16}|sk_live_[0-9a-zA-Z]{16,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


@dataclass(frozen=True)
class InspectionReport:
    """Normalized inspection result independent of source (workspace or metadata)."""

    name: str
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


def _normalize_file_list(files: list[str]) -> list[str]:
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in files:
        norm = raw.strip().replace("\\", "/")
        while norm.startswith("./"):
            norm = norm[2:]
        norm = norm.lstrip("/")
        if not norm or norm in seen:
            continue
        seen.add(norm)
        cleaned.append(norm)
    return sorted(cleaned)


def _parse_requirements(text: str | None) -> list[str]:
    if not text:
        return []
    deps: list[str] = []
    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if not stripped or stripped.startswith(("-", "--")):
            continue
        pkg = re.split(r"[=<>!~;\[\s]", stripped, maxsplit=1)[0].strip().lower()
        if pkg and pkg not in deps:
            deps.append(pkg)
    return deps


def _parse_pyproject(text: str | None) -> tuple[list[str], str]:
    if not text:
        return [], "pip"
    pkg_manager = "poetry" if "[tool.poetry]" in text else "pip"
    deps: list[str] = []
    for match in re.findall(r'["\']([A-Za-z0-9_.-]+)(?:[><=!~\[\s][^"\']*)?["\']', text):
        candidate = match.lower()
        if candidate not in {"python"} and candidate not in deps:
            deps.append(candidate)
    return deps, pkg_manager


def _parse_package_json(text: str | None) -> tuple[dict, list[str], list[str]]:
    if not text:
        return {}, [], []
    warnings: list[str] = []
    try:
        parsed = json.loads(text)
        if not isinstance(parsed, dict):
            return {}, [], ["package.json root must be a JSON object."]
    except json.JSONDecodeError as exc:
        return {}, [], [f"Invalid package.json syntax: {exc.msg}."]

    deps_dict = parsed.get("dependencies") or {}
    dev_deps_dict = parsed.get("devDependencies") or {}
    deps: list[str] = []
    for source in (deps_dict, dev_deps_dict):
        if isinstance(source, dict):
            for name in source:
                lower = str(name).lower()
                if lower not in deps:
                    deps.append(lower)
    return parsed, deps, warnings


def _detect_python_entrypoint(files: list[str], framework: str, hint: str | None) -> str:
    if hint and hint.strip():
        return hint.strip()

    preferred = [
        "main.py",
        "app.py",
        "src/main.py",
        "src/app.py",
        "backend/app.py",
        "backend/main.py",
        "api/main.py",
    ]
    chosen = next((cand for cand in preferred if cand in files), None)
    if not chosen:
        chosen = next((f for f in files if f.endswith(".py") and not f.startswith("tests/")), "main.py")

    module_path = chosen[:-3].replace("/", ".")
    if framework == "FastAPI":
        return f"uvicorn {module_path}:app --host 0.0.0.0 --port 8000"
    if framework == "Flask":
        return f"gunicorn -b 0.0.0.0:5000 {module_path}:app"
    return f"python {chosen}"


def _detect_node_package_manager(files: list[str]) -> str:
    if "pnpm-lock.yaml" in files:
        return "pnpm"
    if "yarn.lock" in files:
        return "yarn"
    return "npm"


def analyze_project_snapshot(
    *,
    project_name: str,
    files: list[str],
    requirements_txt: str | None = None,
    package_json: str | None = None,
    pyproject_toml: str | None = None,
    entrypoint_hint: str | None = None,
    code_snippets: str = "",
) -> InspectionReport:
    """Analyze project files and manifests into a normalized stack report."""
    norm_files = _normalize_file_list(files)
    file_set = set(norm_files)
    warnings: list[str] = []

    py_deps = _parse_requirements(requirements_txt)
    pyproject_deps, py_pkg_mgr = _parse_pyproject(pyproject_toml)
    for dep in pyproject_deps:
        if dep not in py_deps:
            py_deps.append(dep)

    pkg_data, node_deps, pkg_warnings = _parse_package_json(package_json)
    warnings.extend(pkg_warnings)

    has_python_files = any(f.endswith(".py") for f in norm_files) or bool(requirements_txt or pyproject_toml)
    has_node_files = (
        "package.json" in file_set
        or bool(package_json)
        or any(f.endswith((".tsx", ".jsx", ".ts", ".js")) for f in norm_files)
    )

    detected_stack = "unknown"
    framework = "Unknown"
    runtime_version = "N/A"
    package_manager = "none"
    entrypoint = entrypoint_hint.strip() if entrypoint_hint else "none"
    port = 8000
    test_framework = "none"
    dependencies: list[str] = []

    # Prioritize explicit Node web/API apps when package.json or JS/TS signals dominate
    if node_deps or "package.json" in file_set or any(
        f.startswith("next.config.") or f.startswith("vite.config.") for f in norm_files
    ):
        dependencies = node_deps
        package_manager = _detect_node_package_manager(norm_files)
        runtime_version = "20"
        scripts = pkg_data.get("scripts") if isinstance(pkg_data.get("scripts"), dict) else {}

        if "next" in node_deps or any(f.startswith("next.config.") for f in norm_files):
            detected_stack = "node-nextjs"
            framework = "Next.js"
            port = 3000
            entrypoint = entrypoint_hint or "npm run start"
        elif "react" in node_deps or any(f.endswith((".tsx", ".jsx")) for f in norm_files):
            detected_stack = "node-react"
            framework = "React (Vite)" if ("vite" in node_deps or any("vite.config" in f for f in norm_files)) else "React"
            port = 8080
            entrypoint = entrypoint_hint or "nginx -g 'daemon off;'"
        elif any(d in node_deps for d in ("express", "fastify", "@nestjs/core", "koa")):
            detected_stack = "node-express"
            framework = "Express / Node API"
            port = 3000
            entrypoint = entrypoint_hint or ("npm run start" if "start" in scripts else "node index.js")
        else:
            detected_stack = "node-express"
            framework = "Node.js"
            port = 3000
            entrypoint = entrypoint_hint or ("npm run start" if "start" in scripts else "node index.js")

        if "vitest" in node_deps or "vitest" in str(scripts.get("test", "")).lower():
            test_framework = "vitest"
        elif "jest" in node_deps or "jest" in str(scripts.get("test", "")).lower():
            test_framework = "jest"
        elif "test" in scripts:
            test_framework = "npm-test"

    elif has_python_files:
        dependencies = py_deps
        package_manager = py_pkg_mgr
        runtime_version = "3.11"
        snippet_lower = code_snippets.lower()

        if "fastapi" in py_deps or "fastapi(" in snippet_lower or "from fastapi" in snippet_lower:
            detected_stack = "python-fastapi"
            framework = "FastAPI"
            port = 8000
        elif "flask" in py_deps or "flask(" in snippet_lower or "from flask" in snippet_lower:
            detected_stack = "python-flask"
            framework = "Flask"
            port = 5000
        else:
            detected_stack = "python-generic"
            framework = "Python"
            port = 8000

        entrypoint = _detect_python_entrypoint(norm_files, framework, entrypoint_hint)

        if "pytest" in py_deps or any(
            f.startswith("tests/") or f.endswith("_test.py") or Path(f).name.startswith("test_")
            for f in norm_files
        ):
            test_framework = "pytest"

    elif "index.html" in file_set:
        detected_stack = "static-web"
        framework = "Static HTML/CSS/JS"
        runtime_version = "nginx-1.27"
        package_manager = "none"
        entrypoint = entrypoint_hint or "nginx -g 'daemon off;'"
        port = 8080

    # Security and DevOps hygiene checks
    if any(Path(f).name == ".env" for f in norm_files):
        warnings.append("Committed '.env' file detected; exclude secrets via .gitignore and .dockerignore.")

    combined_text = "\n".join(
        part for part in (requirements_txt or "", package_json or "", pyproject_toml or "", code_snippets) if part
    )
    if _SECRET_LEAK_RE.search(combined_text):
        warnings.append("Potential hardcoded credential or private key pattern detected in project files.")

    if detected_stack.startswith("python-") and "requirements.txt" not in file_set and "pyproject.toml" not in file_set and not requirements_txt and not pyproject_toml:
        warnings.append("Missing requirements.txt or pyproject.toml for reproducible Python builds.")

    if detected_stack.startswith("node-") and package_manager == "npm" and "package-lock.json" not in file_set:
        warnings.append("No package-lock.json found; CI builds will fall back to npm install instead of npm ci.")

    if test_framework == "none" and detected_stack not in {"static-web", "unknown"}:
        warnings.append("No automated tests detected; add pytest or vitest/jest checks before production deploys.")

    if "Dockerfile" not in file_set:
        warnings.append("No Dockerfile present yet; auto-generation will provide a hardened container config.")

    if not any(f.startswith(".github/workflows/") for f in norm_files):
        warnings.append("No GitHub Actions workflow detected; auto-generation will scaffold CI/CD.")

    # Calculate deterministic readiness score (0..100)
    score = 30 if detected_stack != "unknown" else 10
    if dependencies or detected_stack == "static-web":
        score += 20
    if test_framework != "none":
        score += 20
    if "Dockerfile" in file_set:
        score += 10
    if any(f.startswith(".github/workflows/") for f in norm_files):
        score += 10
    if not any("'.env'" in w or "credential" in w.lower() or "Invalid package.json" in w for w in warnings):
        score += 10
    else:
        score -= 15

    score = max(0, min(100, score))

    return InspectionReport(
        name=project_name,
        detected_stack=detected_stack,
        framework=framework,
        runtime_version=runtime_version,
        package_manager=package_manager,
        entrypoint=entrypoint,
        port=port,
        test_framework=test_framework,
        readiness_score=score,
        warnings=warnings,
        dependencies=dependencies,
        files=norm_files,
    )


def _safe_read_text(path: Path) -> str:
    try:
        raw = path.read_bytes()[:MAX_READ_BYTES]
        return raw.decode("utf-8", errors="replace")
    except OSError:
        return ""


def inspect_workspace_directory(workspace_dir: Path, project_name: str | None = None) -> InspectionReport:
    """Safely walk an isolated workspace directory and inspect its tech stack."""
    collected_files: list[str] = []
    snippet_parts: list[str] = []
    requirements_txt: str | None = None
    package_json: str | None = None
    pyproject_toml: str | None = None

    for root, dirs, files in workspace_dir.walk() if hasattr(Path, "walk") else _os_walk_compat(workspace_dir):
        dirs[:] = sorted(d for d in dirs if d not in IGNORED_DIRS)
        for filename in sorted(files):
            full_path = root / filename
            if full_path.is_symlink():
                continue
            rel = full_path.relative_to(workspace_dir).as_posix()
            collected_files.append(rel)
            if len(collected_files) >= 200:
                break

            if rel == "requirements.txt":
                requirements_txt = _safe_read_text(full_path)
            elif rel == "package.json":
                package_json = _safe_read_text(full_path)
            elif rel == "pyproject.toml":
                pyproject_toml = _safe_read_text(full_path)
            elif filename.endswith(".py") and len(snippet_parts) < 5:
                snippet_parts.append(_safe_read_text(full_path)[:4000])

        if len(collected_files) >= 200:
            break

    resolved_name = (project_name or workspace_dir.name).strip()
    return analyze_project_snapshot(
        project_name=resolved_name,
        files=collected_files,
        requirements_txt=requirements_txt,
        package_json=package_json,
        pyproject_toml=pyproject_toml,
        code_snippets="\n".join(snippet_parts),
    )


def _os_walk_compat(workspace_dir: Path):
    import os

    for root, dirs, files in os.walk(workspace_dir):
        yield Path(root), dirs, files
