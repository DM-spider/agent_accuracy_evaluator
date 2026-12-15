// 首页：测评批次（按模式 Tab + 模式专属列）、题库与参考集视图、发起测评分步流程、顶栏平台胶囊与健康状态。
import { escapeHtml, pct, getHealth, getRuns, api as _api } from "../api.js";
import {
  MODE_LABELS, METRIC_NAMES, HEALTH_LABELS, RUN_STATUS_LABELS, referenceStatusLabel,
  displayGradeLabel, verdictLabel,
} from "../copy.js";
import state, { HOME_TABS } from "../state.js";
import {
  platformSlots, slotEl, getSlotState, slotConnected, secondaryAvailable,
  backendSupportsSlots, platformStatusMatchesBackend, refreshPlatformStatus, ensureVisibleCaptchas,
  loadSecondaryTemplates, notifyPlatformChange, onPlatformChange, activeEvaluationSlot,
} from "../platform.js";
import {
  buildConnectorDrawer, paintConnector, paintPlatformCapsules, openConnectorDrawer, closeConnectorDrawer,
  slotVisible,
} from "../components/connector.js";
import {
  openWizard, closeWizard, paintWizard, setWizardMode, restoredMode, wizardNext, wizardBack, startRun,
  loadReferenceSets, paintReferenceSetSummary, waterLossQuestions, syncSingleAgentNameInput,
} from "../components/wizard.js";
import { toast, toastSuccess, toastError } from "../toast.js";

let referenceImportHandler = null;

/* ===== 顶栏 ===== */

function paintTopbar() {
  const platform = state.platform.raw;
  paintPlatformCapsules();

  // 健康状态图标：正常仅绿点，异常才弹顶部横幅
  const healthNode = document.getElementById("health-indicator");
  const banner = document.getElementById("health-banner");
  const health = state.health;
  if (healthNode) {
    if (!health) {
      healthNode.className = "health-dot is-checking";
      healthNode.setAttribute("title", "正在检查系统状态");
      banner && (banner.hidden = true);
    } else if (health.badItems.length) {
      healthNode.className = "health-dot is-bad";
      healthNode.setAttribute("title", "系统状态异常：" + health.badItems.join("；"));
      if (banner) {
        banner.hidden = false;
        banner.innerHTML = `<span class="health-banner-dot"></span><span>系统状态异常：${escapeHtml(health.badItems.join("；"))}</span>
          <button type="button" class="btn-link" id="health-banner-open">查看详情</button>
          <button type="button" class="btn-link" id="health-banner-close">关闭</button>`;
        banner.querySelector("#health-banner-open").onclick = () => openConnectorDrawer();
        banner.querySelector("#health-banner-close").onclick = () => { banner.hidden = true; };
      }
    } else {
      healthNode.className = "health-dot is-ok";
      healthNode.setAttribute("title", "系统状态正常");
      banner && (banner.hidden = true);
    }
    healthNode.onclick = () => {
      openConnectorDrawer();
      paintConnectorHealth();
    };
  }
  paintConnectorHealth();

  // 主按钮 发起测评
  const newRun = document.getElementById("new-run");
  const hint = document.getElementById("new-run-hint");
  if (newRun) {
    const currentBackend = Boolean(platform && platformStatusMatchesBackend(platform));
    const busy = state.platform.busy || state.platform.slots.primary.busy || state.platform.slots.secondary.busy || state.wizard.submitting;
    let enabled = false;
    let message = "";
    if (!platform) message = "正在检查登录状态";
    else if (!currentBackend) message = "测评服务版本不一致，请重启服务";
    else if (platform.active) message = "测评运行中，完成后再新建";
    else if (busy) message = "正在准备…";
    else { enabled = true; }
    newRun.disabled = !enabled;
    if (hint) { hint.textContent = message; hint.hidden = !message; }
  }
}

/* ===== 健康面板（抽屉底部） ===== */

const HEALTH_ITEMS = (health) => {
  const database = health.database || "";
  const databaseLabel = database === "ok" ? "正常"
    : (database === "skipped" || !database) ? "未启用"
      : database.startsWith("error") ? "异常" : database;
  const agent = health.agent || "";
  const agentLabel = HEALTH_LABELS.agent[agent] || agent || "未记录";
  const llm = health.evaluator_llm || "";
  const llmLabel = HEALTH_LABELS.evaluator_llm[llm] || llm || "未记录";
  return [
    ["黄金集", health.golden === "ok" ? "已就绪" : "缺失", health.golden !== "ok"],
    ["本地存储", health.storage === "ok" ? "正常" : "异常", health.storage !== "ok"],
    ["数据库", databaseLabel, database.startsWith("error")],
    ["智能体接口", agentLabel, agent === "not_configured"],
    ["评估模型", llmLabel, llm === "not_configured"],
    ["CLI 基准 / 参考集", `${HEALTH_LABELS.reference_cli[health.reference_cli] || health.reference_cli || "—"} / ${health.reference_sets ?? "—"}`, false],
  ];
};

function paintConnectorHealth() {
  const box = document.getElementById("connector-health");
  if (!box) return;
  const health = state.health;
  if (!health) { box.innerHTML = '<p class="muted">正在检查系统状态…</p>'; return; }
  box.innerHTML = `<h3 class="connector-health-title">系统状态</h3>
    <div class="health-strip">${health.items.map(([label, value, bad]) =>
      `<span class="health-item${bad ? " is-bad" : ""}"><span class="health-label">${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></span>`
    ).join("")}</div>`;
}

async function loadHealth() {
  try {
    const health = await getHealth();
    const items = HEALTH_ITEMS(health);
    const badItems = items.filter(([, , bad]) => bad).map(([label, value]) => `${label}${value}`);
    state.health = { raw: health, items, badItems };
  } catch (error) {
    state.health = { raw: null, items: [["系统状态", `无法加载：${error.message}`, true]], badItems: [`系统状态无法加载：${error.message}`] };
  }
  paintTopbar();
}

/* ===== 首页 Tabs ===== */

function paintHomeTabs() {
  const box = document.querySelector(".home-tabs");
  if (!box) return;
  box.querySelectorAll("[data-home-tab]").forEach(btn => {
    const active = btn.dataset.homeTab === state.home.tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  const viewRuns = document.getElementById("view-runs");
  const viewAssets = document.getElementById("view-assets");
  if (viewRuns) viewRuns.hidden = state.assetsView;
  if (viewAssets) viewAssets.hidden = !state.assetsView;
}

export function setNavView(view) {
  state.assetsView = view === "assets";
  document.querySelectorAll(".topnav [data-nav-view]").forEach(btn => {
    const active = (view === "assets" && btn.dataset.navView === "assets") || (!state.assetsView && btn.dataset.navView === "runs");
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-current", active ? "page" : "false");
  });
  document.querySelectorAll(".home-tabs [data-home-tab]").forEach(btn => {
    const active = btn.dataset.homeTab === state.home.tab;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-selected", String(active));
  });
  const viewRuns = document.getElementById("view-runs");
  const viewAssets = document.getElementById("view-assets");
  if (viewRuns) viewRuns.hidden = state.assetsView;
  if (viewAssets) viewAssets.hidden = !state.assetsView;
  if (state.assetsView) loadReferenceSets(true).then(paintAssets).catch(e => {});
  else renderRunList();
}

function runMode(r) {
  const s = r.summary || {};
  const h = s.headline_metrics || {};
  const source = s.reference_source || (h.reference_source) || "sql";
  if (source !== "sql") return "reference_benchmark";
  return r.run_mode || h.run_mode || h.mode || (r.secondary_agent_name ? "dual_agent" : "sql_benchmark");
}

function runModeBadge(mode) {
  const label = MODE_LABELS[mode] || mode;
  const cls = { sql_benchmark: "mode-sql", dual_agent: "mode-dual", report: "mode-report", reference_benchmark: "mode-reference" }[mode] || "mode-sql";
  return `<span class="mode-badge ${cls}">${escapeHtml(label)}</span>`;
}

function stamp(status) {
  return `<span class="stamp ${escapeHtml(status || "")}">${escapeHtml(RUN_STATUS_LABELS[status] || status || "—")}</span>`;
}

function runConclusion(r, mode) {
  const s = r.summary || {};
  const h = s.headline_metrics || {};
  if (mode === "dual_agent") {
    const wc = h.winner_counts || s.winner_counts || {};
    const a = wc.A_WIN ?? 0, b = wc.B_WIN ?? 0, tie = wc.TIE_CONSISTENT ?? 0, poor = wc.BOTH_POOR ?? 0;
    if (wc && typeof wc === "object" && Object.keys(wc).length) {
      return `A 胜 ${a} · B 胜 ${b} · 平 ${tie}${poor ? ` · 双差 ${poor}` : ""}`;
    }
    return pct(h.assessability ?? s.assessability_rate);
  }
  const rate = h.pass_rate ?? s.case_pass_rate;
  const quality = h.accuracy ?? s.numeric_accuracy;
  const qualified = h.qualified_questions;
  const evaluable = h.evaluable_questions;
  if (mode === "report" || s.run_mode === "report") {
    return `核验合格率 ${pct(quality)}${evaluable ? `（${qualified ?? 0}/${evaluable}）` : ""}`;
  }
  return `核验合格率 ${pct(quality)}${evaluable ? `（${qualified ?? 0}/${evaluable}）` : ""}`;
}

function runSubline(r, mode) {
  const s = r.summary || {};
  const h = s.headline_metrics || {};
  if (mode === "dual_agent") {
    return r.secondary_agent_name ? `${r.agent_name || "A"} vs ${r.secondary_agent_name}` : (r.agent_name || "");
  }
  if (mode === "reference_benchmark") {
    return s.reference_set_name || s.reference_set_id || "";
  }
  return r.agent_name || s.agent_name || "";
}

function modeSpecificCells(r, mode) {
  const s = r.summary || {};
  const h = s.headline_metrics || {};
  if (mode === "sql_benchmark") {
    return [
      `<td class="num">${escapeHtml(pct(h.pass_rate ?? s.case_pass_rate))}</td>`,
      `<td class="num">${escapeHtml(pct(h.accuracy ?? s.numeric_accuracy))}</td>`,
      `<td class="num">${escapeHtml(pct(h.assessability ?? s.assessability_rate))}</td>`,
    ];
  }
  if (mode === "dual_agent") {
    return [
      `<td class="num">${escapeHtml(pct(h.both_completed_rate ?? h.pass_rate ?? s.case_pass_rate))}</td>`,
      `<td class="num">${escapeHtml(pct(h.consistency_rate ?? h.accuracy ?? s.numeric_accuracy))}</td>`,
      `<td class="num">${escapeHtml(pct(h.assessability ?? s.assessability_rate))}</td>`,
    ];
  }
  if (mode === "report") {
    return [
      `<td class="num">${escapeHtml(pct(h.pass_rate ?? s.case_pass_rate))}</td>`,
      `<td class="num">${escapeHtml(pct(h.accuracy ?? s.numeric_accuracy))}</td>`,
      `<td class="num">${escapeHtml(pct(h.assessability ?? s.assessability_rate))}</td>`,
    ];
  }
  // reference_benchmark
  const grades = h.display_grade_distribution || {};
  const failed = (grades.FAIL_VALUE_OR_CALIBER ?? 0) + (grades.FAIL_CONFLICT_OR_MISSING ?? 0) + (grades.FAIL_HALLUCINATION ?? 0);
  return [
    `<td class="num">${escapeHtml(pct(h.accuracy ?? s.numeric_accuracy))}</td>`,
    `<td class="num">${escapeHtml(String(failed))}</td>`,
    `<td class="num">${escapeHtml(pct(h.assessability ?? s.assessability_rate))}</td>`,
  ];
}

function modeHeaders(mode) {
  if (mode === "dual_agent") {
    return [`${METRIC_NAMES.completion}`, `${METRIC_NAMES.consistency}`, METRIC_NAMES.assessable];
  }
  if (mode === "reference_benchmark") {
    return [METRIC_NAMES.qualified, "失败题数", METRIC_NAMES.assessable];
  }
  return [METRIC_NAMES.completion, METRIC_NAMES.qualified, METRIC_NAMES.assessable];
}

function renderRunList() {
  const box = document.getElementById("run-list");
  if (!box) return;
  const runs = state.home.runs;
  if (!runs.length) {
    box.innerHTML = `<div class="empty">还没有测评批次。点击右上角「发起测评」开始第一批测评。</div>`;
    return;
  }
  const tab = state.home.tab;
  const mode = tab === "all" ? null : tab;
  const filtered = mode ? runs.filter(r => runMode(r) === mode) : runs;
  if (!filtered.length) {
    box.innerHTML = `<div class="empty">没有符合筛选条件的测评批次。</div>`;
    return;
  }
  if (!mode) {
    box.innerHTML = `<div class="table-scroll" tabindex="0" role="region" aria-label="历史测评批次，可横向滚动"><table class="runs-table">
      <thead><tr><th>批次名称</th><th>时间</th><th>模式</th><th>状态</th><th>核心结论</th><th></th></tr></thead>
      <tbody>${filtered.map(r => {
        const rm = runMode(r);
        const encodedId = encodeURIComponent(r.run_id);
        const sub = runSubline(r, rm);
        const when = localWhen(r.started_at || r.created_at || r.finished_at);
        return `<tr class="clickable" data-id="${escapeHtml(r.run_id)}">
          <td><span class="run-id-cell"><span>${escapeHtml(r.run_id)}</span>${sub ? `<span class="run-agents-sub">${escapeHtml(sub)}</span>` : ""}</span></td>
          <td class="nowrap">${escapeHtml(when)}</td>
          <td>${runModeBadge(rm)}</td>
          <td>${stamp(r.status)}</td>
          <td class="conclusion-cell" title="${escapeHtml(runConclusion(r, rm))}">${escapeHtml(runConclusion(r, rm))}</td>
          <td><a href="/runs/${encodedId}">打开</a></td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
  } else {
    const headers = modeHeaders(mode);
    box.innerHTML = `<div class="table-scroll" tabindex="0" role="region" aria-label="模式筛选后的测评批次，可横向滚动"><table class="runs-table mode-table">
      <thead><tr><th>批次名称</th><th>时间</th><th>状态</th>${headers.map(h => `<th class="num">${escapeHtml(h)}</th>`).join("")}<th></th></tr></thead>
      <tbody>${filtered.map(r => {
        const encodedId = encodeURIComponent(r.run_id);
        const sub = runSubline(r, mode);
        const when = localWhen(r.started_at || r.created_at || r.finished_at);
        return `<tr class="clickable" data-id="${escapeHtml(r.run_id)}">
          <td><span class="run-id-cell"><span>${escapeHtml(r.run_id)}</span>${sub ? `<span class="run-agents-sub">${escapeHtml(sub)}</span>` : ""}</span></td>
          <td class="nowrap">${escapeHtml(when)}</td>
          <td>${stamp(r.status)}</td>
          ${modeSpecificCells(r, mode).join("")}
          <td><a href="/runs/${encodedId}">打开</a></td>
        </tr>`;
      }).join("")}</tbody></table></div>`;
  }
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", event => {
    if (event.target.closest("a")) return;
    location.href = "/runs/" + encodeURIComponent(tr.dataset.id);
  }));
}

function localWhen(value) {
  if (!value) return "未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}

async function loadRuns() {
  try {
    const data = await getRuns();
    state.home.runs = Array.isArray(data.runs) ? data.runs : [];
  } catch (error) {
    const box = document.getElementById("run-list");
    if (box) box.innerHTML = `<div class="empty">无法加载历史批次：${escapeHtml(error.message)}</div>`;
    return;
  }
  renderRunList();
}

/* ===== 题库与参考集视图 ===== */

function paintAssets() {
  const sets = state.wizard.referenceSetsCache || [];
  const body = document.getElementById("assets-set-table");
  if (body) {
    if (!sets.length) {
      body.innerHTML = `<div class="empty">还没有导入参考集。可在上方导入用例 CSV 生成冻结参考集。</div>`;
    } else {
      body.innerHTML = `<div class="table-scroll" tabindex="0" role="region" aria-label="参考集列表，可横向滚动"><table class="assets-table">
        <thead><tr><th>参考集名称</th><th class="num">题数</th><th>映射版本</th><th>源文件</th><th>摘要</th></tr></thead>
        <tbody>${sets.map(item => `<tr>
          <td>${escapeHtml(item.name || item.set_id)}</td>
          <td class="num">${escapeHtml(String(item.scoring_unit_count || item.case_count || "—"))}</td>
          <td>${escapeHtml(item.mapping_version || "未记录")}</td>
          <td>${escapeHtml(item.source_filename || "未记录")}</td>
          <td class="mono">${escapeHtml(String(item.source_file_sha256 || item.set_id || "").slice(0, 12))}</td>
        </tr>`).join("")}</tbody></table></div>`;
    }
  }
  paintReferenceSetSummary();
}

async function importAssetsCsv() {
  const fileInput = document.getElementById("assets-csv-file");
  const status = document.getElementById("assets-import-status");
  const file = fileInput.files && fileInput.files[0];
  if (!file) { status.textContent = "请选择 CSV 文件"; toastError("请选择 CSV 文件"); return; }
  if (file.size > 2 * 1024 * 1024) { status.textContent = "CSV 文件超过 2 MB 上限"; toastError("CSV 文件超过 2 MB 上限"); return; }
  status.textContent = "正在导入…";
  try {
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || "").split(",")[1] || "");
      reader.onerror = () => reject(reader.error || new Error("读取文件失败"));
      reader.readAsDataURL(file);
    });
    const created = await _api("/api/reference-sets/import-csv", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        content_base64: content,
        name: (document.getElementById("assets-set-name").value || "").trim(),
      }),
    });
    status.textContent = `已导入 ${created.name || created.set_id}：${created.scoring_unit_count} 个评分单元`;
    toastSuccess(`已导入参考集：${created.name || created.set_id}`);
    await loadReferenceSets(true);
    paintAssets();
  } catch (error) {
    status.textContent = `导入失败：${error.message}`;
    toastError(`导入失败：${error.message}`);
  }
}

/* ===== 初始化 ===== */

function bindTabs() {
  document.querySelectorAll(".home-tabs [data-home-tab]").forEach(btn => {
    btn.onclick = () => {
      if (state.wizard.submitting) return;
      state.home.tab = btn.dataset.homeTab;
      try { localStorage.setItem("evaluator.homeTab", state.home.tab); } catch (e) {}
      // 同时作为发起测评的默认模式
      if (state.home.tab !== "all") setWizardMode(state.home.tab);
      document.querySelectorAll(".home-tabs [data-home-tab]").forEach(b => {
        const active = b.dataset.homeTab === state.home.tab;
        b.classList.toggle("is-active", active);
        b.setAttribute("aria-selected", String(active));
      });
      renderRunList();
    };
  });
}

function restoreHomeTab() {
  try {
    const stored = localStorage.getItem("evaluator.homeTab");
    if (HOME_TABS.includes(stored)) return stored;
  } catch (e) {}
  return "all";
}

export async function initIndex() {
  state.assetsView = false;
  state.home.tab = restoreHomeTab();
  state.wizard.mode = restoredMode();
  state.home.runs = [];

  const platform = state.platform;
  platform.raw = null;
  platform.busy = false;
  platform.currentSlot = "primary";

  // 抽屉
  buildConnectorDrawer(document.getElementById("connector-drawer"), document.getElementById("connector-overlay"));
  // 顶栏导航
  document.querySelectorAll(".topnav [data-nav-view]").forEach(btn => {
    btn.onclick = () => setNavView(btn.dataset.navView);
  });
  // 发起测评
  const newRun = document.getElementById("new-run");
  if (newRun) newRun.onclick = () => openWizard();
  document.getElementById("cancel").onclick = closeWizard;
  document.getElementById("confirm").onclick = startRun;
  const nextBtn = document.getElementById("wizard-next");
  if (nextBtn) nextBtn.onclick = wizardNext;
  const backBtn = document.getElementById("wizard-back");
  if (backBtn) backBtn.onclick = wizardBack;
  document.querySelectorAll("#wizard [data-run-mode]").forEach(btn => {
    btn.onclick = () => setWizardMode(btn.dataset.runMode);
  });
  const wizardOverlay = document.getElementById("wizard-overlay");
  if (wizardOverlay) wizardOverlay.onclick = closeWizard;
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.wizard.open) closeWizard();
  });

  // 表单联动
  const scopeSelect = document.getElementById("scope");
  scopeSelect.value = state.wizard.mode === "report" ? "report" : "sequential10";
  scopeSelect.onchange = () => {
    if (state.wizard.mode === "sql_benchmark" && scopeSelect.value === "report") {
      setWizardMode("report");
      return;
    }
    paintWizard();
  };
  const agentBInput = document.getElementById("agent-b-name");
  if (agentBInput) agentBInput.addEventListener("input", () => { state.wizard.agentBNameDirty = Boolean(agentBInput.value.trim()); paintWizard(); });
  const agentAInput = document.getElementById("agent-name");
  if (agentAInput) agentAInput.addEventListener("input", () => { state.wizard.agentANameDirty = true; paintWizard(); });
  const agentA2 = document.getElementById("agent-a-name");
  if (agentA2) agentA2.addEventListener("input", () => paintWizard());
  const caseIds = document.getElementById("case-ids");
  if (caseIds) caseIds.addEventListener("input", () => { if (state.wizard.step === 3) paintWizard(); });
  const adhoc = document.getElementById("adhoc-text");
  if (adhoc) adhoc.addEventListener("input", () => { if (state.wizard.step === 3) paintWizard(); });

  const loadWaterLoss = document.getElementById("load-water-loss-questions");
  if (loadWaterLoss) loadWaterLoss.onclick = () => {
    const input = document.getElementById("adhoc-text");
    const current = input.value.split(/\r?\n/).map(s => s.trim()).filter(Boolean);
    input.value = [...new Set([...current, ...waterLossQuestions])].join("\n");
    paintWizard();
  };
  const referenceSource = document.getElementById("reference-source");
  if (referenceSource) referenceSource.onchange = () => {
    const st = document.getElementById("reference-import-status");
    if (st) st.textContent = "";
    paintWizard();
  };
  const referenceSet = document.getElementById("reference-set");
  if (referenceSet) referenceSet.onchange = () => { paintReferenceSetSummary(); paintWizard(); };
  const referenceRefresh = document.getElementById("reference-set-refresh");
  if (referenceRefresh) referenceRefresh.onclick = () => loadReferenceSets(true).then(() => paintWizard()).catch(error => {
    const st = document.getElementById("reference-import-status");
    if (st) st.textContent = `参考集加载失败：${error.message}`;
  });
  const referenceImport = document.getElementById("reference-import");
  if (referenceImport) referenceImport.onclick = async () => {
    const status = document.getElementById("reference-import-status");
    const fileInput = document.getElementById("reference-csv-file");
    const file = fileInput.files && fileInput.files[0];
    if (!file) { status.textContent = "请选择 CSV 文件"; return; }
    if (file.size > 2 * 1024 * 1024) { status.textContent = "CSV 文件超过 2 MB 上限"; return; }
    status.textContent = "正在导入…";
    try {
      const content = await new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || "").split(",")[1] || "");
        reader.onerror = () => reject(reader.error || new Error("读取文件失败"));
        reader.readAsDataURL(file);
      });
      const created = await _api("/api/reference-sets/import-csv", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64: content, name: (document.getElementById("reference-set-name").value || "").trim() }),
      });
      status.textContent = `已导入 ${created.name || created.set_id}：${created.scoring_unit_count} 个评分单元`;
      await loadReferenceSets(true);
      document.getElementById("reference-set").value = created.set_id;
      paintReferenceSetSummary();
      paintWizard();
    } catch (error) {
      status.textContent = `导入失败：${error.message}`;
    }
  };
  const assetsImport = document.getElementById("assets-import-btn");
  if (assetsImport) assetsImport.onclick = importAssetsCsv;

  // 平台状态变化 -> 重绘
  onPlatformChange(() => {
    paintTopbar();
    syncSingleAgentNameInput();
    if (state.platform.drawerOpen) paintConnector();
    if (state.wizard.open) paintWizard();
  });

  bindTabs();
  setNavView("runs");
  paintWizard();

  // 首次加载
  await Promise.all([
    refreshPlatformStatus().then(() => ensureVisibleCaptchas({ slotVisible })).catch(error => {
      const box = slotEl("primary", "error");
      if (box) box.textContent = error.message;
      paintTopbar();
    }),
    loadHealth(),
    loadRuns(),
  ]);
  // 恢复首页 Tab（若本地保存了具体模式，同时同步到向导）
  setNavView("runs");
  paintTopbar();

  window.addEventListener("pageshow", event => {
    if (event.persisted) {
      state.platform.busy = false;
      state.platform.slots.primary.busy = false;
      state.platform.slots.secondary.busy = false;
      loadHealth();
      loadRuns();
    }
  });
}

export { paintConnector };
