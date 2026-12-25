const WORKFLOW_STAGES = [
  ["research", "1. Research"],
  ["source_approval", "2. Source Approval"],
  ["motion_planning", "3. Motion Planning"],
  ["video_generation", "4. Video Generation"],
  ["quality_inspection", "5. Quality Inspection"],
  ["human_approval", "6. Human Approval"],
  ["export", "7. Export"],
];

let studioConfig = null;
let currentJobId = null;

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window._toastTimer);
  window._toastTimer = setTimeout(() => el.classList.add("hidden"), 4000);
}

async function api(url, opts = {}) {
  const res = await fetch(url, opts);
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = text; }
  if (!res.ok) {
    throw new Error((data && data.detail) || `HTTP ${res.status}`);
  }
  return data;
}

function pill(status) {
  return `<span class="pill pill-${esc(status)}">${esc(status.replaceAll("_", " "))}</span>`;
}

function switchTab(tabId) {
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.tab === tabId));
  document.querySelectorAll(".tab-panel").forEach((p) => p.classList.toggle("active", p.id === `tab-${tabId}`));
  const titles = {
    overview: "Overview",
    sources: "Sources & Research",
    jobs: "Production Jobs",
    exports: "Exports",
    audio: "Ambient Audio",
    history: "Audit & Settings",
  };
  document.getElementById("pageTitle").textContent = titles[tabId] || "Studio";
  if (tabId === "sources") loadSources();
  if (tabId === "jobs") loadJobs();
  if (tabId === "exports") loadExports();
  if (tabId === "audio") loadAudio();
  if (tabId === "history") loadHistory();
}

async function loadConfig() {
  studioConfig = await api("/api/v1/config");
  const catOptions = studioConfig.categories
    .map((c) => `<option value="${esc(c.id)}">${esc(c.label)}</option>`)
    .join("");
  ["researchCategory", "uploadCategory", "jobCategory"].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.innerHTML = catOptions;
  });
  const s = studioConfig.schedule;
  const lead = s.approval_lead_minutes.join("–");
  document.getElementById("scheduleBanner").textContent =
    `Daily slot: ${s.daily_post_time} (${s.timezone}) · Approval window: ${lead} min prior · State: ${s.state.replaceAll("_", " ")}`;
  const dbBackend = studioConfig.providers.database.backend;
  document.getElementById("dbBadge").textContent =
    dbBackend === "neon_postgresql" ? "DB: Neon PostgreSQL" : "DB: SQLite (local dev fallback)";
  document.getElementById("audioFolderHint").textContent =
    `Drop field recordings (.wav/.mp3/.flac/.m4a) into: ${studioConfig.folders.ambient_audio}`;
}

async function loadOverview() {
  const [stats, jobs, pending] = await Promise.all([
    api("/api/v1/dashboard/stats"),
    api("/api/v1/jobs"),
    api("/api/v1/approvals/pending"),
  ]);

  document.getElementById("statsGrid").innerHTML = [
    ["Sources (Approved)", `${stats.approved_sources} / ${stats.total_sources}`, ""],
    ["Pending Source Review", stats.pending_source_approvals, stats.pending_source_approvals ? "stat-warn" : ""],
    ["Jobs Awaiting Approval", stats.awaiting_source_approval_jobs + stats.awaiting_human_approval_jobs,
      stats.awaiting_source_approval_jobs + stats.awaiting_human_approval_jobs ? "stat-warn" : ""],
    ["Awaiting Drop-In Clips", stats.awaiting_dropin_jobs, stats.awaiting_dropin_jobs ? "stat-warn" : ""],
    ["Completed Exports", stats.completed_exports, "stat-ok"],
    ["Failed Jobs", stats.failed_jobs, stats.failed_jobs ? "stat-bad" : ""],
  ]
    .map(([label, val, cls]) => `<div class="stat-card ${cls}"><div class="stat-label">${esc(label)}</div><div class="stat-val">${esc(val)}</div></div>`)
    .join("");

  const queueItems = [
    ...pending.source_approval_jobs.map((j) => ({ kind: "Source Approval", job: j })),
    ...pending.human_approval_jobs.map((j) => ({ kind: "Final Human Approval", job: j })),
    ...pending.awaiting_dropin_jobs.map((j) => ({ kind: "Manual Clip Drop-in", job: j })),
  ];
  document.getElementById("actionQueue").innerHTML = queueItems.length
    ? `<table><thead><tr><th>Gate</th><th>Job</th><th>Category</th><th></th></tr></thead><tbody>` +
      queueItems.map(({ kind, job }) => `
        <tr>
          <td>${pill("awaiting_approval")} <span class="muted">${esc(kind)}</span></td>
          <td>${esc(job.title)}</td>
          <td>${esc(job.category)}</td>
          <td><button class="btn btn-sm btn-primary" onclick="openJobDetail('${esc(job.id)}')">Inspect</button></td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">No pending job gates. Queue is clear.</div>`;

  renderJobsTable("recentJobsTable", jobs.slice(0, 8));
}

function renderJobsTable(elId, jobs) {
  const el = document.getElementById(elId);
  if (!jobs.length) {
    el.innerHTML = `<div class="empty">No jobs yet. Click <strong>+ New Job</strong> to start a pipeline run.</div>`;
    return;
  }
  el.innerHTML = `<table><thead><tr>
    <th>Title</th><th>Category</th><th>Stage</th><th>Status</th><th>Provider</th><th>QA</th><th></th>
  </tr></thead><tbody>` +
    jobs.map((j) => `
      <tr>
        <td>${esc(j.title)} ${j.dry_run ? '<span class="pill pill-fixture">dry-run</span>' : ""}</td>
        <td>${esc(j.category)}</td>
        <td>${esc(j.current_stage.replaceAll("_", " "))}</td>
        <td>${pill(j.status)}</td>
        <td>${esc(j.video_provider)}</td>
        <td>${j.latest_qa_passed === null ? "—" : pill(j.latest_qa_passed ? "pass" : "fail") + ` ${j.latest_qa_score ?? ""}`}</td>
        <td><button class="btn btn-sm btn-secondary" onclick="openJobDetail('${esc(j.id)}')">Open</button></td>
      </tr>`).join("") + `</tbody></table>`;
}

async function loadSources() {
  const status = document.getElementById("sourceStatusFilter").value;
  const qs = status ? `?approval_status=${encodeURIComponent(status)}` : "";
  const assets = await api(`/api/v1/sources${qs}`);

  // Update job modal source dropdown
  const sel = document.getElementById("jobSourceSelect");
  if (sel) {
    sel.innerHTML = `<option value="">Auto-research from category</option>` +
      assets.filter((a) => a.approval_status !== "rejected")
        .map((a) => `<option value="${esc(a.id)}">[${esc(a.approval_status)}] ${esc(a.title)} (${esc(a.category)})</option>`)
        .join("");
  }

  const grid = document.getElementById("sourcesGrid");
  if (!assets.length) {
    grid.innerHTML = `<div class="empty">No source photos ingested yet. Upload one above or run the Research Agent.</div>`;
    return;
  }
  grid.innerHTML = assets.map((a) => `
    <div class="source-card">
      <div class="source-img-wrap">
        <img src="${esc(a.cropped_preview_url || a.preview_url)}" alt="${esc(a.title)}" loading="lazy" />
      </div>
      <div class="source-body">
        <div class="source-title">${esc(a.title)}</div>
        <div>${pill(a.approval_status)} ${a.is_synthetic_test_fixture ? '<span class="pill pill-fixture">fixture</span>' : ""}</div>
        <div class="muted">${esc(a.origin)} · ${a.width}×${a.height} · ${esc(a.category)}</div>
        <div class="muted">License: ${esc(a.license_name)}</div>
        <div class="source-actions">
          ${a.approval_status !== "approved" ? `<button class="btn btn-sm btn-primary" onclick="decideSource('${esc(a.id)}','approved')">Approve</button>` : ""}
          ${a.approval_status !== "rejected" ? `<button class="btn btn-sm btn-danger" onclick="decideSource('${esc(a.id)}','rejected')">Reject</button>` : ""}
        </div>
      </div>
    </div>`).join("");
}

async function decideSource(id, decision) {
  try {
    await api(`/api/v1/sources/${id}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, notes: `Reviewed in dashboard` }),
    });
    toast(`Source ${decision}.`);
    loadSources();
    loadOverview();
  } catch (err) { toast(`Error: ${err.message}`); }
}

async function loadJobs() {
  const status = document.getElementById("jobStatusFilter").value;
  const qs = status ? `?status=${encodeURIComponent(status)}` : "";
  const jobs = await api(`/api/v1/jobs${qs}`);
  renderJobsTable("allJobsTable", jobs);
}

async function openJobDetail(jobId) {
  currentJobId = jobId;
  switchTab("jobs");
  const d = await api(`/api/v1/jobs/${jobId}`);
  const j = d.job;
  document.getElementById("jobDetailCard").classList.remove("hidden");
  document.getElementById("detailTitle").textContent = j.title;
  document.getElementById("detailMeta").textContent = `ID: ${j.id} · ${j.category} · provider: ${j.video_provider} · duration: ${j.target_duration_sec}s`;

  const currentIdx = WORKFLOW_STAGES.findIndex(([id]) => id === j.current_stage);
  const stepper = WORKFLOW_STAGES.map(([id, label], idx) => {
    const cls = idx < currentIdx || j.status === "completed" ? "done" : (id === j.current_stage && (id.includes("approval")) ? "gate" : "");
    return `<div class="stage-chip ${cls}">${esc(label)}</div>`;
  }).join('<span class="arrow">→</span>');

  let gateHtml = "";
  if (j.current_stage === "source_approval" && j.status === "awaiting_approval") {
    gateHtml = `
      <div class="gate-bar">
        <div><strong>Source Approval Gate</strong> — Confirm this is a genuine, permitted nature photograph before planning motion.</div>
        <div>
          <button class="btn btn-primary btn-sm" onclick="jobGate('${j.id}','source-approval','approved')">Approve Source &amp; Continue</button>
          <button class="btn btn-danger btn-sm" onclick="jobGate('${j.id}','source-approval','rejected')">Reject</button>
        </div>
      </div>`;
  } else if (j.current_stage === "human_approval" && j.status === "awaiting_approval") {
    gateHtml = `
      <div class="gate-bar">
        <div><strong>Final Human Approval Gate</strong> — Review QA report &amp; footage side-by-side before exporting.</div>
        <div>
          <button class="btn btn-primary btn-sm" onclick="jobGate('${j.id}','human-approval','approved')">Approve &amp; Export</button>
          <button class="btn btn-warn btn-sm" onclick="jobGate('${j.id}','human-approval','request_retry')">Retry Generation</button>
          <button class="btn btn-danger btn-sm" onclick="jobGate('${j.id}','human-approval','rejected')">Reject</button>
        </div>
      </div>`;
  } else if (j.status === "awaiting_dropin") {
    gateHtml = `
      <div class="gate-bar">
        <div><strong>Manual Video Drop-In Needed</strong> — Upload your generated 9:16 10–15s MP4 below to run normalization + QA.</div>
        <form onsubmit="uploadClip(event,'${j.id}')" style="display:flex;gap:8px;align-items:center;">
          <input type="file" name="file" accept=".mp4,.mov,.mkv,.webm" required />
          <button type="submit" class="btn btn-primary btn-sm">Upload Clip &amp; Inspect</button>
        </form>
      </div>`;
  } else if (j.status === "failed") {
    gateHtml = `
      <div class="gate-bar">
        <div><strong>Failed:</strong> ${esc(j.last_error || "Unknown error")}</div>
        <button class="btn btn-warn btn-sm" onclick="retryJob('${j.id}')">Retry Current Stage</button>
      </div>`;
  }

  const srcImg = d.source_asset ? (d.source_asset.cropped_preview_url || d.source_asset.preview_url) : null;
  const latestGen = d.video_generations[0];
  const latestPlan = d.motion_plans[0];
  const latestQa = d.quality_inspections[0];

  const compareHtml = (srcImg || (latestGen && latestGen.normalized_url)) ? `
    <div class="media-compare">
      ${srcImg ? `<div class="media-box"><div class="muted" style="margin-bottom:6px">Approved Source 9:16 Photo (${esc(d.source_asset.origin)})</div><img src="${esc(srcImg)}" /></div>` : ""}
      ${latestGen && latestGen.normalized_url ? `<div class="media-box"><div class="muted" style="margin-bottom:6px">Normalized Video ${latestGen.is_synthetic_test_fixture ? '<span class="pill pill-fixture">synthetic dry-run fixture</span>' : ""}</div><video src="${esc(latestGen.normalized_url)}" controls loop muted></video></div>` : ""}
    </div>` : "";

  const qaHtml = latestQa ? `
    <h3>Quality Inspection — ${pill(latestQa.passed ? "pass" : "fail")} Score ${latestQa.overall_score}/100 <span class="muted">(${esc(latestQa.inspector_backend)})</span></h3>
    <table><thead><tr><th>Check</th><th>Status</th><th>Measured</th><th>Threshold</th><th>Notes</th></tr></thead><tbody>
      ${latestQa.report_json.checks.map((c) => `
        <tr>
          <td>${esc(c.name)}</td>
          <td>${pill(c.passed ? "pass" : "fail")}</td>
          <td>${esc(c.measured)}</td>
          <td class="muted">${esc(c.threshold)}</td>
          <td class="muted">${esc(c.details)}</td>
        </tr>`).join("")}
    </tbody></table>` : "";

  const planHtml = latestPlan ? `
    <h3>Motion Director Plan (v${latestPlan.version} · ${esc(latestPlan.planner_backend)})</h3>
    <div class="code-box">${esc(JSON.stringify(latestPlan.plan_json, null, 2))}</div>` : "";

  const exportHtml = d.exports.length ? `
    <h3>Export Bundles</h3>
    ${d.exports.map((e) => `<p>v${e.version} · <a href="${esc(e.zip_url)}" target="_blank">Download ZIP</a> · <span class="muted">${esc(e.local_export_dir)}</span></p>`).join("")}` : "";

  const runsHtml = `
    <h3>Orchestrator Stage History</h3>
    <table><thead><tr><th>Stage</th><th>Agent</th><th>Attempt</th><th>Status</th><th>Duration</th><th>Error</th></tr></thead><tbody>
      ${d.stage_runs.map((r) => `
        <tr>
          <td>${esc(r.stage)}</td>
          <td>${esc(r.agent_name)}</td>
          <td>#${r.attempt}</td>
          <td>${pill(r.status === "succeeded" ? "completed" : r.status)}</td>
          <td>${r.duration_ms ?? "—"} ms</td>
          <td class="muted">${esc(r.error_message || "")}</td>
        </tr>`).join("")}
    </tbody></table>`;

  document.getElementById("detailBody").innerHTML = `
    <div class="pipeline-strip" style="margin-bottom:12px">${stepper}</div>
    ${gateHtml}
    ${compareHtml}
    ${exportHtml}
    ${qaHtml}
    ${planHtml}
    ${runsHtml}
  `;
}

async function jobGate(jobId, endpoint, decision) {
  try {
    await api(`/api/v1/jobs/${jobId}/${endpoint}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision, notes: `Decision from dashboard` }),
    });
    toast(`Gate decision recorded: ${decision}`);
    openJobDetail(jobId);
    loadOverview();
    loadJobs();
  } catch (err) { toast(`Error: ${err.message}`); }
}

async function retryJob(jobId) {
  try {
    await api(`/api/v1/jobs/${jobId}/retry`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ notes: "Manual retry from dashboard" }),
    });
    toast("Retry triggered.");
    openJobDetail(jobId);
    loadJobs();
  } catch (err) { toast(`Error: ${err.message}`); }
}

async function uploadClip(evt, jobId) {
  evt.preventDefault();
  const fd = new FormData(evt.target);
  try {
    await api(`/api/v1/jobs/${jobId}/upload-clip`, { method: "POST", body: fd });
    toast("Clip uploaded, normalized, and inspected!");
    openJobDetail(jobId);
    loadJobs();
  } catch (err) { toast(`Upload error: ${err.message}`); }
}

async function loadExports() {
  const items = await api("/api/v1/exports");
  document.getElementById("exportsList").innerHTML = items.length
    ? `<table><thead><tr><th>Title</th><th>Version</th><th>Platforms</th><th>Mode</th><th>Download</th><th>Folder</th></tr></thead><tbody>` +
      items.map((e) => `
        <tr>
          <td>${esc(e.title || e.job_id)} ${e.is_synthetic_test_fixture ? '<span class="pill pill-fixture">fixture - do not post</span>' : ""}</td>
          <td>v${e.version}</td>
          <td>${esc(e.platforms.join(", "))}</td>
          <td>${pill("completed")} Manual only</td>
          <td><a href="${esc(e.zip_url)}" target="_blank">ZIP Bundle</a></td>
          <td class="muted">${esc(e.local_export_dir)}</td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">No export bundles yet. Approve a job at Final Human Approval to generate one.</div>`;
}

async function loadAudio() {
  const items = await api("/api/v1/audio");
  document.getElementById("audioList").innerHTML = items.length
    ? `<table><thead><tr><th>Title</th><th>Tags</th><th>Duration</th><th>License</th><th>Preview</th></tr></thead><tbody>` +
      items.map((a) => `
        <tr>
          <td>${esc(a.title)}</td>
          <td>${esc((a.category_tags || []).join(", "))}</td>
          <td>${a.duration_sec}s</td>
          <td>${esc(a.license_name)}</td>
          <td><audio src="${esc(a.url)}" controls preload="none"></audio></td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">No ambient field recordings scanned yet. Add files to your ambient audio folder and click Scan.</div>`;
}

async function loadHistory() {
  const [events, cfg] = await Promise.all([api("/api/v1/audit"), api("/api/v1/config")]);
  const p = cfg.providers;
  document.getElementById("providerStatusGrid").innerHTML = [
    ["Database", p.database.backend, p.database.configured_env ? "Neon/Env configured" : "Local SQLite fallback"],
    ["Object Storage", p.storage.backend, p.storage.s3_configured ? "S3/R2 configured" : "Local filesystem"],
    ["Stock Photos", "local / pexels / unsplash", `Pexels: ${p.stock.pexels ? "ON" : "off"} · Unsplash: ${p.stock.unsplash ? "ON" : "off"}`],
    ["Video Engine", p.video.active_provider, `Kling: ${p.video.kling ? "ON" : "off"} · Veo: ${p.video.veo ? "ON" : "off"} · Manual: ON`],
    ["Vision LLM", p.llm.gemini ? "Gemini ON" : "Deterministic fallback", p.llm.model],
    ["Publishing", "Disabled (MVP)", p.publishing.note],
  ].map(([k, v, sub]) => `<div class="stat-card"><div class="stat-label">${esc(k)}</div><div style="font-weight:600;margin-top:4px">${esc(v)}</div><div class="muted">${esc(sub)}</div></div>`).join("");

  document.getElementById("auditTable").innerHTML = events.length
    ? `<table><thead><tr><th>Time</th><th>Actor</th><th>Event</th><th>Message</th></tr></thead><tbody>` +
      events.map((e) => `
        <tr>
          <td class="muted">${esc(e.created_at)}</td>
          <td>${esc(e.actor)}</td>
          <td><code>${esc(e.event_type)}</code></td>
          <td>${esc(e.message)}</td>
        </tr>`).join("") + `</tbody></table>`
    : `<div class="empty">No audit events recorded yet.</div>`;
}

function wireEvents() {
  document.querySelectorAll(".nav-btn").forEach((b) => b.addEventListener("click", () => switchTab(b.dataset.tab)));
  document.getElementById("refreshBtn").addEventListener("click", () => { loadConfig(); loadOverview(); loadSources(); loadJobs(); });
  document.getElementById("sourceStatusFilter").addEventListener("change", loadSources);
  document.getElementById("jobStatusFilter").addEventListener("change", loadJobs);
  document.getElementById("closeDetailBtn").addEventListener("click", () => document.getElementById("jobDetailCard").classList.add("hidden"));

  const modal = document.getElementById("newJobModal");
  document.getElementById("newJobModalBtn").addEventListener("click", () => { loadSources(); modal.classList.remove("hidden"); });
  document.getElementById("closeModalBtn").addEventListener("click", () => modal.classList.add("hidden"));
  document.getElementById("cancelModalBtn").addEventListener("click", () => modal.classList.add("hidden"));

  document.getElementById("researchForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      const out = await api("/api/v1/sources/research", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          category: f.category.value,
          include_local: f.include_local.checked,
          include_pexels: f.include_pexels.checked,
          include_unsplash: f.include_unsplash.checked,
          user_attested_real: f.user_attested_real.checked,
        }),
      });
      const box = document.getElementById("researchResult");
      box.textContent = JSON.stringify(out, null, 2);
      box.classList.remove("hidden");
      toast(`Ingested ${out.candidates_ingested} photo(s).`);
      loadSources();
      loadOverview();
    } catch (err) { toast(`Research error: ${err.message}`); }
  });

  document.getElementById("uploadSourceForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const fd = new FormData(e.target);
    fd.set("attest_real_photograph", e.target.attest_real_photograph.checked ? "true" : "false");
    try {
      await api("/api/v1/sources/upload", { method: "POST", body: fd });
      toast("Photo uploaded and cropped to 9:16.");
      e.target.reset();
      loadSources();
      loadOverview();
    } catch (err) { toast(`Upload error: ${err.message}`); }
  });

  document.getElementById("createJobForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    try {
      const job = await api("/api/v1/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: f.title.value,
          category: f.category.value,
          source_asset_id: f.source_asset_id.value || null,
          video_provider: f.video_provider.value,
          target_duration_sec: parseFloat(f.target_duration_sec.value),
          dry_run: f.dry_run.checked,
          auto_advance: true,
        }),
      });
      modal.classList.add("hidden");
      f.reset();
      toast(`Job created (${job.current_stage}: ${job.status})`);
      loadOverview();
      openJobDetail(job.id);
    } catch (err) { toast(`Create job error: ${err.message}`); }
  });

  document.getElementById("scanAudioBtn").addEventListener("click", async () => {
    try {
      const out = await api("/api/v1/audio/scan", { method: "POST" });
      toast(`Scanned ambient audio: ${out.added_count} new file(s).`);
      loadAudio();
    } catch (err) { toast(`Audio scan error: ${err.message}`); }
  });
}

(async function init() {
  wireEvents();
  try {
    await loadConfig();
    await loadOverview();
  } catch (err) {
    toast(`Startup error: ${err.message}`);
  }
})();
