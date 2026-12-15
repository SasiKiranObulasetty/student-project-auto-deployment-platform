const state = {
  workspaces: [],
  projects: [],
  activeProject: null,
  activeArtifactName: null,
  activeRunId: null,
};

function esc(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function showToast(message, isError = false) {
  const banner = document.getElementById("toast-banner");
  banner.textContent = message;
  banner.className = `toast ${isError ? "err" : "ok"}`;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    banner.className = "toast hidden";
  }, 4500);
}

async function apiJson(url, options = {}) {
  const response = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  if (response.status === 204) {
    return null;
  }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = data.detail || `Request failed (${response.status})`;
    throw new Error(typeof detail === "string" ? detail : JSON.stringify(detail));
  }
  return data;
}

function pillClassForStatus(statusText) {
  const s = String(statusText || "").toLowerCase();
  if (["ok", "passed", "succeeded", "deployed_dry_run", "packaged"].includes(s)) return "pill-ok";
  if (["running", "queued", "preview", "staging"].includes(s)) return "pill-info";
  if (["skipped", "inspected"].includes(s)) return "pill-warn";
  if (["failed", "err", "error"].includes(s)) return "pill-err";
  return "pill-neutral";
}

async function loadHealthAndWorkspaces() {
  try {
    const [health, workspaces] = await Promise.all([
      apiJson("/health"),
      apiJson("/api/workspaces"),
    ]);
    const healthPill = document.getElementById("health-pill");
    healthPill.textContent = `API ${health.status.toUpperCase()} · DB ${health.database}`;
    healthPill.className = "pill pill-ok";

    const wsPill = document.getElementById("workspace-count-pill");
    wsPill.textContent = `${workspaces.length} sample workspaces`;
    wsPill.className = "pill pill-info";

    state.workspaces = workspaces;
    renderWorkspaces();
  } catch (err) {
    const healthPill = document.getElementById("health-pill");
    healthPill.textContent = "API Offline";
    healthPill.className = "pill pill-err";
    showToast(err.message, true);
  }
}

function renderWorkspaces() {
  const container = document.getElementById("workspace-list");
  if (!state.workspaces.length) {
    container.innerHTML = `<div class="empty-state">No sample workspaces found.</div>`;
    return;
  }
  container.innerHTML = state.workspaces
    .map(
      (ws) => `
      <button type="button" class="list-item" data-ws="${esc(ws.relative_path)}">
        <div class="list-item-top">
          <span>${esc(ws.name)}</span>
          <span class="pill pill-neutral">${ws.file_count} files</span>
        </div>
        <div class="list-item-sub">${esc(ws.sample_files.slice(0, 3).join(", "))}</div>
      </button>`
    )
    .join("");

  container.querySelectorAll("[data-ws]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const wsPath = btn.getAttribute("data-ws");
      document.getElementById("ws-path-input").value = wsPath;
      inspectWorkspacePath(wsPath, "");
    });
  });
}

async function loadProjects(selectId = null) {
  try {
    const projects = await apiJson("/api/projects");
    state.projects = projects;
    renderProjectsList();

    const targetId = selectId ?? state.activeProject?.id ?? projects[0]?.id ?? null;
    if (targetId) {
      await selectProject(targetId);
    } else {
      state.activeProject = null;
      document.getElementById("no-project-selected").classList.remove("hidden");
      document.getElementById("project-dashboard").classList.add("hidden");
    }
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderProjectsList() {
  const container = document.getElementById("projects-list");
  if (!state.projects.length) {
    container.innerHTML = `<div class="empty-state">No projects inspected yet.</div>`;
    return;
  }
  container.innerHTML = state.projects
    .map((proj) => {
      const selected = state.activeProject?.id === proj.id ? "selected" : "";
      return `
        <button type="button" class="list-item ${selected}" data-proj-id="${proj.id}">
          <div class="list-item-top">
            <span>${esc(proj.name)}</span>
            <span class="pill ${pillClassForStatus(proj.deploy_state)}">${esc(proj.deploy_state)}</span>
          </div>
          <div class="list-item-sub">${esc(proj.detected_stack)} · readiness ${proj.readiness_score}/100</div>
        </button>`;
    })
    .join("");

  container.querySelectorAll("[data-proj-id]").forEach((btn) => {
    btn.addEventListener("click", () => selectProject(Number(btn.getAttribute("data-proj-id"))));
  });
}

async function selectProject(projectId) {
  try {
    const [project, runs] = await Promise.all([
      apiJson(`/api/projects/${projectId}`),
      apiJson(`/api/projects/${projectId}/pipelines`),
    ]);
    state.activeProject = project;
    state.activeRunId = runs[0]?.id ?? null;
    renderProjectsList();
    renderActiveProject(project, runs);
  } catch (err) {
    showToast(err.message, true);
  }
}

function renderActiveProject(project, runs) {
  document.getElementById("no-project-selected").classList.add("hidden");
  document.getElementById("project-dashboard").classList.remove("hidden");

  document.getElementById("proj-title").textContent = project.name;
  document.getElementById("proj-stack-badge").textContent = project.detected_stack;
  const deployPill = document.getElementById("proj-deploy-state");
  deployPill.textContent = project.deploy_state;
  deployPill.className = `pill ${pillClassForStatus(project.deploy_state)}`;

  document.getElementById("proj-source-meta").textContent =
    project.source_type === "workspace"
      ? `Sandboxed workspace: ${project.workspace_rel_path} · ${project.files.length} files`
      : `Submitted metadata · ${project.files.length} files`;

  document.getElementById("proj-readiness").textContent = `${project.readiness_score}/100`;
  document.getElementById("proj-readiness-bar").style.width = `${project.readiness_score}%`;

  document.getElementById("m-framework").textContent = project.framework;
  document.getElementById("m-runtime").textContent = project.runtime_version;
  document.getElementById("m-pkgmgr").textContent = project.package_manager;
  document.getElementById("m-port").textContent = String(project.port);
  document.getElementById("m-tests").textContent = project.test_framework;
  document.getElementById("m-entrypoint").textContent = project.entrypoint;

  const depsEl = document.getElementById("proj-deps");
  depsEl.innerHTML = project.dependencies.length
    ? project.dependencies.map((d) => `<span class="chip">${esc(d)}</span>`).join("")
    : `<span class="empty-state">No dependencies detected.</span>`;

  const warnEl = document.getElementById("proj-warnings");
  warnEl.innerHTML = project.warnings.length
    ? project.warnings.map((w) => `<li>${esc(w)}</li>`).join("")
    : `<li style="color:#6ee7b7">No critical hygiene warnings found.</li>`;

  renderPipelineSection(runs);
  renderArtifactsSection(project.artifacts);
}

function renderPipelineSection(runs) {
  const metaBar = document.getElementById("pipeline-run-meta");
  const historySelect = document.getElementById("run-history-select");
  const stepper = document.getElementById("stage-stepper");

  if (!runs || !runs.length) {
    metaBar.classList.add("hidden");
    stepper.innerHTML = `<div class="empty-state">No pipeline runs yet. Click <strong>Run Auto-Deploy Pipeline</strong> to execute <code>inspect &rarr; test &rarr; package &rarr; deploy</code>.</div>`;
    return;
  }

  metaBar.classList.remove("hidden");
  historySelect.innerHTML = runs
    .map((r) => `<option value="${r.id}">Run #${r.id} (${r.status} · ${r.target_env})</option>`)
    .join("");

  const activeRun = runs.find((r) => r.id === state.activeRunId) || runs[0];
  state.activeRunId = activeRun.id;
  historySelect.value = String(activeRun.id);

  const statusPill = document.getElementById("run-status-pill");
  statusPill.textContent = `${activeRun.status.toUpperCase()} · ${activeRun.target_env}`;
  statusPill.className = `pill ${pillClassForStatus(activeRun.status)}`;
  document.getElementById("run-summary-text").textContent = activeRun.deploy_url
    ? `${activeRun.summary} Preview: ${activeRun.deploy_url}`
    : activeRun.summary;

  stepper.innerHTML = activeRun.stage_logs
    .map((log) => {
      const output = [log.stdout, log.stderr].filter(Boolean).join("\n--- STDERR ---\n");
      const cmdLine = log.command ? `$ ${log.command}` : "";
      const terminalBody = [cmdLine, output].filter(Boolean).join("\n");
      return `
        <article class="stage-card">
          <div class="stage-card-head">
            <div class="stage-title">
              <span>${log.stage_order}. ${esc(log.stage)}</span>
              <span class="pill ${pillClassForStatus(log.status)}">${esc(log.status)}</span>
            </div>
            <span class="list-item-sub">${log.duration_ms} ms${log.exit_code !== null ? ` · exit ${log.exit_code}` : ""}</span>
          </div>
          <p class="stage-msg">${esc(log.message || "Pending...")}</p>
          ${terminalBody ? `<pre class="terminal-box">${esc(terminalBody)}</pre>` : ""}
        </article>`;
    })
    .join("");
}

function renderArtifactsSection(artifacts) {
  const tabsEl = document.getElementById("artifact-tabs");
  const codeEl = document.getElementById("artifact-code");
  const lintBar = document.getElementById("artifact-lint-bar");
  const dlLink = document.getElementById("download-artifact-link");

  if (!artifacts || !artifacts.length) {
    tabsEl.innerHTML = "";
    lintBar.classList.add("hidden");
    codeEl.textContent = "No artifacts generated for this project stack yet.";
    dlLink.removeAttribute("href");
    return;
  }

  const chosen = artifacts.find((a) => a.name === state.activeArtifactName) || artifacts[0];
  state.activeArtifactName = chosen.name;

  tabsEl.innerHTML = artifacts
    .map(
      (art) => `
      <button type="button" class="tab-btn ${art.name === chosen.name ? "active" : ""}" data-art="${esc(art.name)}">
        ${esc(art.name)}
      </button>`
    )
    .join("");

  tabsEl.querySelectorAll("[data-art]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.activeArtifactName = btn.getAttribute("data-art");
      renderArtifactsSection(state.activeProject.artifacts);
    });
  });

  lintBar.classList.remove("hidden");
  lintBar.innerHTML = `
    <span class="pill ${chosen.lint_passed ? "pill-ok" : "pill-err"}">${chosen.lint_passed ? "LINT PASSED" : "LINT FAILED"}</span>
    <span style="margin-left:0.5rem;">${esc((chosen.lint_notes || []).join(" "))}</span>
  `;

  codeEl.textContent = chosen.content;
  dlLink.href = `/api/projects/${state.activeProject.id}/artifacts/${chosen.name}?raw=true`;
  dlLink.download = chosen.name.split("/").pop();
}

async function inspectWorkspacePath(workspacePath, projectName) {
  try {
    const project = await apiJson("/api/projects/inspect-workspace", {
      method: "POST",
      body: JSON.stringify({
        workspace_path: workspacePath,
        project_name: projectName || null,
        auto_generate: true,
      }),
    });
    showToast(`Inspected '${project.name}' (${project.framework}).`);
    await loadProjects(project.id);
  } catch (err) {
    showToast(err.message, true);
  }
}

function wireEvents() {
  // Left mode tabs
  document.querySelectorAll(".mode-tabs .tab-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const mode = btn.getAttribute("data-mode");
      document.querySelectorAll(".mode-tabs .tab-btn").forEach((b) => b.classList.remove("active"));
      document.querySelectorAll(".mode-panel").forEach((p) => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(`mode-${mode}`).classList.add("active");
    });
  });

  document.getElementById("workspace-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const wsPath = document.getElementById("ws-path-input").value.trim();
    const wsName = document.getElementById("ws-name-input").value.trim();
    await inspectWorkspacePath(wsPath, wsName);
  });

  document.getElementById("metadata-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const files = document
      .getElementById("meta-files")
      .value.split("\n")
      .map((s) => s.trim())
      .filter(Boolean);
    try {
      const project = await apiJson("/api/projects/inspect-metadata", {
        method: "POST",
        body: JSON.stringify({
          project_name: document.getElementById("meta-name").value.trim(),
          files,
          requirements_txt: document.getElementById("meta-reqs").value || null,
          package_json: document.getElementById("meta-pkg").value || null,
          auto_generate: true,
        }),
      });
      showToast(`Detected ${project.framework} for '${project.name}'.`);
      await loadProjects(project.id);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("preset-fastapi").addEventListener("click", () => {
    document.getElementById("meta-name").value = "gradebook-fastapi";
    document.getElementById("meta-files").value = "main.py\nrequirements.txt\ntests/test_api.py";
    document.getElementById("meta-reqs").value = "fastapi==0.115.0\nuvicorn==0.32.0\npytest==8.3.3";
    document.getElementById("meta-pkg").value = "";
  });

  document.getElementById("preset-react").addEventListener("click", () => {
    document.getElementById("meta-name").value = "club-events-ui";
    document.getElementById("meta-files").value = "package.json\npackage-lock.json\nvite.config.ts\nsrc/App.tsx";
    document.getElementById("meta-reqs").value = "";
    document.getElementById("meta-pkg").value = JSON.stringify(
      {
        name: "club-events-ui",
        scripts: { build: "vite build", test: "vitest run" },
        dependencies: { react: "^18.3.1", "react-dom": "^18.3.1" },
        devDependencies: { vite: "^5.4.0", vitest: "^2.1.0" },
      },
      null,
      2
    );
  });

  document.getElementById("preset-nextjs").addEventListener("click", () => {
    document.getElementById("meta-name").value = "campus-marketplace";
    document.getElementById("meta-files").value = "package.json\npackage-lock.json\nnext.config.mjs\napp/page.tsx";
    document.getElementById("meta-reqs").value = "";
    document.getElementById("meta-pkg").value = JSON.stringify(
      {
        name: "campus-marketplace",
        scripts: { build: "next build", start: "next start" },
        dependencies: { next: "15.0.0", react: "^18.3.1", "react-dom": "^18.3.1" },
      },
      null,
      2
    );
  });

  // Security sandbox probe
  document.getElementById("sec-test-valid").addEventListener("click", () => {
    document.getElementById("sec-ws-path").value = "fastapi-student-api";
    document.getElementById("sec-cmd-key").value = "python_syntax_check";
  });
  document.getElementById("sec-test-traversal").addEventListener("click", () => {
    document.getElementById("sec-ws-path").value = "../../backend";
    document.getElementById("sec-cmd-key").value = "python_syntax_check";
  });
  document.getElementById("sec-test-injection").addEventListener("click", () => {
    document.getElementById("sec-ws-path").value = "fastapi-student-api";
    document.getElementById("sec-cmd-key").value = "python_syntax_check; rm -rf /";
  });

  document.getElementById("security-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const out = document.getElementById("security-output");
    try {
      const res = await apiJson("/api/security/validate-check", {
        method: "POST",
        body: JSON.stringify({
          workspace_path: document.getElementById("sec-ws-path").value,
          command_key: document.getElementById("sec-cmd-key").value,
        }),
      });
      out.textContent = JSON.stringify(res, null, 2);
    } catch (err) {
      out.textContent = `BLOCKED / ERROR:\n${err.message}`;
    }
  });

  document.getElementById("refresh-projects-btn").addEventListener("click", () => loadProjects());

  document.getElementById("delete-project-btn").addEventListener("click", async () => {
    if (!state.activeProject) return;
    try {
      await apiJson(`/api/projects/${state.activeProject.id}`, { method: "DELETE" });
      showToast(`Deleted '${state.activeProject.name}'.`);
      state.activeProject = null;
      await loadProjects();
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("run-pipeline-btn").addEventListener("click", async () => {
    if (!state.activeProject) return;
    const btn = document.getElementById("run-pipeline-btn");
    btn.disabled = true;
    btn.textContent = "Running Pipeline...";
    try {
      const run = await apiJson(`/api/projects/${state.activeProject.id}/pipelines`, {
        method: "POST",
        body: JSON.stringify({
          target_env: document.getElementById("pipeline-env-select").value,
          run_live_tests: document.getElementById("pipeline-live-tests").checked,
        }),
      });
      state.activeRunId = run.id;
      showToast(`Pipeline #${run.id} finished with status: ${run.status}.`, run.status !== "succeeded");
      await selectProject(state.activeProject.id);
    } catch (err) {
      showToast(err.message, true);
    } finally {
      btn.disabled = false;
      btn.textContent = "Run Auto-Deploy Pipeline";
    }
  });

  document.getElementById("run-history-select").addEventListener("change", async (e) => {
    state.activeRunId = Number(e.target.value);
    const runs = await apiJson(`/api/projects/${state.activeProject.id}/pipelines`);
    renderPipelineSection(runs);
  });

  document.getElementById("regenerate-btn").addEventListener("click", async () => {
    if (!state.activeProject) return;
    const rawPort = document.getElementById("override-port").value;
    const payload = rawPort ? { port: Number(rawPort) } : {};
    try {
      await apiJson(`/api/projects/${state.activeProject.id}/generate`, {
        method: "POST",
        body: JSON.stringify(payload),
      });
      showToast("Regenerated Dockerfile, Compose, and CI/CD artifacts.");
      await selectProject(state.activeProject.id);
    } catch (err) {
      showToast(err.message, true);
    }
  });

  document.getElementById("copy-artifact-btn").addEventListener("click", async () => {
    const code = document.getElementById("artifact-code").textContent;
    try {
      await navigator.clipboard.writeText(code);
      showToast(`Copied ${state.activeArtifactName || "config"} to clipboard.`);
    } catch {
      showToast("Clipboard unavailable; select and copy manually.", true);
    }
  });
}

document.addEventListener("DOMContentLoaded", async () => {
  wireEvents();
  await loadHealthAndWorkspaces();
  await loadProjects();
});
