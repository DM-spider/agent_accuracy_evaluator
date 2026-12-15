// 发起测评：分步流程（步骤 1 选模式并确认平台就绪 → 步骤 2 题目范围/参考集 → 步骤 3 命名与确认摘要）。
import { escapeHtml, pct, metricValue } from "../api.js";
import { MODE_LABELS, REVIEW_COPY } from "../copy.js";
import state from "../state.js";
import {
  platformSlots, slotEl, getSlotState, slotConnected, isSlotReady, platformSessionLabel,
  platformStatusMatchesBackend, backendSupportsSlots, secondaryAvailable, activeEvaluationSlot,
  defaultAgentBName, autoAgentNameFor, refreshPlatformStatus, createSlotSession, platformSlotAction,
  notifyPlatformChange,
} from "../platform.js";
import { openConnectorDrawer } from "./connector.js";
import { getCatalog, getReportCases, getReferenceSets, postRun, postTemplate, postPlatformSession } from "../api.js";
import { toast, toastError, toastSuccess } from "../toast.js";

const MODE_CARDS = [
  { key: "sql_benchmark", title: "SQL 核验", desc: "智能体回答与 SQL 查询基准逐题核验" },
  { key: "dual_agent", title: "双智能体对比", desc: "A、B 两个智能体同题作答，对比胜负与一致性" },
  { key: "report", title: "报告评测", desc: "评测智能体输出的业务报告是否满足要求" },
  { key: "reference_benchmark", title: "数据接口基准", desc: "使用冻结参考集或只读 CLI 取数作为基准" },
];

const REPORT_SCOPE = "report";

export function currentMode() { return state.wizard.mode; }

export function setWizardMode(mode) {
  if (state.wizard.submitting || !MODE_CARDS.some(m => m.key === mode)) return;
  state.wizard.mode = mode;
  try { localStorage.setItem("evaluator.runMode", mode); } catch (e) {}
  const scope = document.getElementById("scope");
  if (scope) {
    if (mode === "report") scope.value = REPORT_SCOPE;
    else if (scope.value === REPORT_SCOPE) scope.value = "sequential10";
  }
  notifyPlatformChange();
}

export function syncSingleAgentNameInput() {
  const input = document.getElementById("agent-name");
  if (!input || state.wizard.agentANameDirty) return;
  input.value = autoAgentNameFor(activeEvaluationSlot());
}

export function restoredMode() {
  try {
    const stored = localStorage.getItem("evaluator.runMode");
    if (["sql_benchmark", "dual_agent", "report", "reference_benchmark"].includes(stored)) return stored;
  } catch (e) {}
  return "sql_benchmark";
}

function modeRequiresSlot(mode) {
  if (mode === "report") return "primary";
  if (mode === "dual_agent") return "both";
  return state.platform.currentSlot;
}

function slotReadyText(slot, { forMode = state.wizard.mode } = {}) {
  const platform = state.platform.raw;
  if (!platform) return { ok: false, text: "正在检查平台连接…" };
  const enabled = Boolean(platform.enabled);
  const data = getSlotState(slot);
  const label = slot === "secondary" ? "智能体 B" : "智能体 A";
  if (!enabled) return { ok: true, text: `${label} · 常规接口（无需登录）` };
  if (!data) return { ok: false, text: `${label} · 当前服务未启用该平台` };
  if (!data.connected) return { ok: false, text: `${label} · 未登录`, needLogin: true };
  if (data.blocked || data.selected_session?.blocked) return { ok: false, text: `${label} · 会话待确认，请先解除暂停`, blocked: true };
  if (data.selected_session) return { ok: true, text: `${label} · ${platformSessionLabel(data.selected_session.ref)} 已就绪` };
  return { ok: true, text: `${label} · 已登录，启动时自动准备测试会话` };
}

function slotNeeded(mode) {
  if (state.platform.raw && !state.platform.raw.enabled) return [];
  if (mode === "dual_agent") return ["primary", "secondary"];
  if (mode === "report") return ["primary"];
  return [activeEvaluationSlot()];
}

function canSubmitRun() {
  const platform = state.platform.raw;
  if (!platform || !platformStatusMatchesBackend(platform) || platform.active) return false;
  if (state.platform.busy || state.platform.slots.primary.busy || state.platform.slots.secondary.busy) return false;
  if (!platform.enabled) return state.wizard.mode !== "report";
  const needed = slotNeeded(state.wizard.mode);
  return needed.every(slot => slotConnected(slot));
}

/* ===== 渲染步骤条与面板 ===== */

export function paintWizard() {
  const dialog = document.getElementById("wizard");
  if (!dialog) return;
  syncSingleAgentNameInput();
  const step = state.wizard.step;
  dialog.querySelectorAll("[data-wizard-step]").forEach(el => {
    el.hidden = Number(el.dataset.wizardStep) !== step;
  });
  document.querySelectorAll(".wizard-stepper [data-step]").forEach(el => {
    const n = Number(el.dataset.step);
    el.classList.toggle("is-active", n === step);
    el.classList.toggle("is-done", n < step);
  });
  const backBtn = document.getElementById("wizard-back");
  const nextBtn = document.getElementById("wizard-next");
  const submitBtn = document.getElementById("confirm");
  if (backBtn) backBtn.hidden = step === 1 || state.wizard.submitting;
  if (nextBtn) {
    nextBtn.hidden = step === 3;
    nextBtn.textContent = step === 2 ? "下一步：命名确认" : "下一步";
    nextBtn.disabled = state.wizard.submitting;
  }
  if (submitBtn) submitBtn.disabled = state.wizard.submitting || !canSubmitRun();

  // 模式卡片选中态
  document.querySelectorAll("#wizard [data-run-mode]").forEach(btn => {
    const on = btn.dataset.runMode === state.wizard.mode;
    btn.classList.toggle("is-active", on);
    btn.setAttribute("aria-checked", String(on));
    btn.disabled = state.wizard.submitting || (btn.dataset.runMode === "report" && state.platform.raw?.enabled === false)
      || (btn.dataset.runMode === "dual_agent" && state.platform.raw?.enabled && !state.platform.raw.slots?.secondary);
  });

  paintStep1();
  paintStep2();
  paintStep3();
}

function paintStep1() {
  const box = document.getElementById("wizard-ready");
  if (!box) return;
  const mode = state.wizard.mode;
  const needed = slotNeeded(mode);
  const platform = state.platform.raw;
  const rows = needed.map(slot => {
    const info = slotReadyText(slot, { forMode: mode });
    const label = slot === "secondary" ? "智能体 B" : "智能体 A";
    return `<li class="ready-row ${info.ok ? "is-ok" : "is-blocked"}">
      <span class="ready-dot"></span>
      <span class="ready-text">${escapeHtml(info.text)}</span>
      ${info.ok ? "" : `<button type="button" class="btn-link" data-open-connector>${info.needLogin ? "去登录" : "去处理"}</button>`}
    </li>`;
  });
  const sessionLine = mode === "dual_agent"
    ? ""
    : (() => {
      const slot = activeEvaluationSlot();
      const slotLabel = getSlotState(slot)?.label || (slot === "secondary" ? "智能体 B" : "智能体 A");
      const activeRef = getSlotState(slot)?.selected_session?.ref;
      return `<p class="wizard-hint">被测平台：${escapeHtml(slotLabel)}${activeRef ? ` · 测试会话 ${escapeHtml(platformSessionLabel(activeRef))}` : ""}</p>`;
    })();
  box.innerHTML = `<ul class="ready-list">${rows.join("")}</ul>${sessionLine}`;
  box.querySelectorAll("[data-open-connector]").forEach(btn => btn.addEventListener("click", () => {
    closeWizard();
    openConnectorDrawer();
  }));
}

export async function loadReportOptions() {
  if (!state.wizard.reportOptionsRequest) {
    state.wizard.reportOptionsRequest = getReportCases().then(({ cases }) => {
      const container = document.getElementById("report-case-options");
      container.replaceChildren(...cases.map(item => {
        const label = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = item.case_id;
        input.checked = true;
        label.append(input, document.createTextNode(item.question));
        return label;
      }));
      const controls = document.getElementById("report-selection");
      controls.hidden = false;
      controls.querySelectorAll("[data-report-select]").forEach(button => {
        button.onclick = () => container.querySelectorAll("input").forEach(input => {
          input.checked = button.dataset.reportSelect === "all";
        });
      });
      return cases;
    }).catch(error => {
      state.wizard.reportOptionsRequest = null;
      throw error;
    });
  }
  return state.wizard.reportOptionsRequest;
}

export async function loadReferenceSets(force = false) {
  if (state.wizard.referenceSetsRequest && !force) return state.wizard.referenceSetsRequest;
  state.wizard.referenceSetsRequest = getReferenceSets().then(data => {
    state.wizard.referenceSetsCache = Array.isArray(data.reference_sets) ? data.reference_sets : [];
    const select = document.getElementById("reference-set");
    if (select) {
      const previous = select.value;
      select.replaceChildren(...state.wizard.referenceSetsCache.map(item => new Option(
        `${item.name || item.set_id} · ${item.scoring_unit_count || item.case_count} 题 · ${item.source_file_sha256 ? item.source_file_sha256.slice(0, 8) : item.set_id}`,
        item.set_id,
      )));
      if (state.wizard.referenceSetsCache.some(item => item.set_id === previous)) select.value = previous;
    }
    paintReferenceSetSummary();
    return state.wizard.referenceSetsCache;
  }).catch(error => {
    state.wizard.referenceSetsRequest = null;
    throw error;
  });
  return state.wizard.referenceSetsRequest;
}

export function paintReferenceSetSummary() {
  const select = document.getElementById("reference-set");
  const box = document.getElementById("reference-set-summary");
  if (!select || !box) return;
  const chosen = state.wizard.referenceSetsCache.find(item => item.set_id === select.value);
  box.textContent = chosen
    ? `已选 ${chosen.name || chosen.set_id} · ${chosen.scoring_unit_count || chosen.case_count} 个评分单元 · 映射 ${chosen.mapping_version || "未记录"} · 文件 ${chosen.source_filename || "未记录"}`
    : "尚未导入参考集，请先导入用例 CSV，或前往「题库与参考集」导入。";
}

function paintStep2() {
  const mode = state.wizard.mode;
  const scope = document.getElementById("scope");
  const isDual = mode === "dual_agent";
  const isReference = mode === "reference_benchmark";
  const isReport = mode === "report" || (!isReference && scope.value === REPORT_SCOPE);
  const reportOption = scope.querySelector('option[value="report"]');
  if (reportOption) {
    reportOption.hidden = isDual || isReference || isReport;
    reportOption.disabled = isDual || isReference || state.platform.raw?.enabled === false;
  }
  if ((isDual || isReference) && scope.value === REPORT_SCOPE) scope.value = "sequential10";

  const scopeSelectWrap = document.getElementById("scope-select-wrap");
  if (scopeSelectWrap) scopeSelectWrap.hidden = isReport || isReference;
  const customIds = document.getElementById("custom-ids");
  if (customIds) customIds.hidden = isReference || isReport || scope.value !== "custom";
  const adhoc = document.getElementById("adhoc-questions");
  if (adhoc) adhoc.hidden = isReference || isReport || scope.value !== "adhoc";
  const reportQs = document.getElementById("report-questions");
  if (reportQs) reportQs.hidden = !isReport;
  const referenceFields = document.getElementById("reference-fields");
  if (referenceFields) referenceFields.hidden = !isReference;
  if (isReference) {
    const source = document.getElementById("reference-source");
    const isSnapshot = !source || source.value !== "cli";
    const snapshotFields = document.getElementById("reference-snapshot-fields");
    const cliFields = document.getElementById("reference-cli-fields");
    if (snapshotFields) snapshotFields.hidden = !isSnapshot;
    if (cliFields) cliFields.hidden = isSnapshot;
    if (isSnapshot) {
      loadReferenceSets().then(() => paintStep3()).catch(error => {
        const status = document.getElementById("reference-import-status");
        if (status) status.textContent = `参考集加载失败：${error.message}`;
      });
    }
  }
  if (isReport) {
    loadReportOptions().then(() => paintStep3()).catch(error => {
      const err = document.getElementById("start-error");
      if (err) err.textContent = error.message;
    });
  }
  const dualFields = document.getElementById("dual-agent-fields");
  if (dualFields) dualFields.hidden = !isDual;
  const singleFields = document.getElementById("single-agent-fields");
  if (singleFields) singleFields.hidden = isDual;
  // 基准时间不再提供输入框（启动时自动记录），仅在确认摘要说明
}

function selectedReportCaseIds() {
  return [...document.querySelectorAll("#report-case-options input:checked")].map(input => input.value);
}

function scopeSummary() {
  const scope = document.getElementById("scope");
  const mode = state.wizard.mode;
  if (mode === "report" || scope.value === REPORT_SCOPE) {
    return `报告评测题 · 已勾选 ${selectedReportCaseIds().length} 题`;
  }
  if (mode === "reference_benchmark") {
    const source = document.getElementById("reference-source");
    if (source && source.value === "cli") return "只读 CLI 取数（已审核题目）";
    const set = state.wizard.referenceSetsCache.find(item => item.set_id === document.getElementById("reference-set").value);
    return set ? `CSV 冻结参考集 · ${set.name || set.set_id}（${set.scoring_unit_count || set.case_count} 题）` : "尚未选择参考集";
  }
  const label = scope.options[scope.selectedIndex]?.textContent || scope.value;
  if (scope.value === "custom") {
    const ids = document.getElementById("case-ids").value.split(/[,，\s]+/).filter(Boolean);
    return `指定题号 · ${ids.length} 题${ids.length ? `（${ids.join("、")}）` : ""}`;
  }
  if (scope.value === "adhoc") {
    const lines = adhocQuestionList();
    return `自定义题目（临时题） · ${lines.length} 题`;
  }
  return `${label}`;
}

function paintStep3() {
  const summary = document.getElementById("wizard-summary");
  if (!summary) return;
  const mode = state.wizard.mode;
  const isDual = mode === "dual_agent";
  const platform = state.platform.raw;
  const sessionContext = document.getElementById("run-session-context");
  const sessionRef = platform?.enabled ? getSlotState(activeEvaluationSlot())?.selected_session?.ref : null;
  if (sessionContext) {
    if (isDual) {
      sessionContext.textContent = "";
      sessionContext.hidden = true;
    } else {
      const slot = activeEvaluationSlot();
      const slotLabel = getSlotState(slot)?.label || (slot === "secondary" ? "智能体 B" : "智能体 A");
      sessionContext.textContent = `被测平台：${slotLabel}${sessionRef ? ` · 测试会话 ${platformSessionLabel(sessionRef)}` : " · 启动时自动准备测试会话"}`;
      sessionContext.hidden = platform?.enabled === false;
    }
  }
  const rows = [
    ["评测模式", MODE_LABELS[mode] || mode],
    ["题目范围", scopeSummary()],
    ["基准时间", "启动时自动记录"],
  ];
  if (isDual) {
    rows.push(["智能体 A 名称", (document.getElementById("agent-a-name")?.value || "").trim() || "漏损智能体（A）"]);
    rows.push(["智能体 B 名称", (document.getElementById("agent-b-name")?.value || "").trim() || defaultAgentBName()]);
  } else if (mode !== "report") {
    rows.push(["智能体名称", (document.getElementById("agent-name")?.value || "").trim() || "water-loss-agent"]);
  }
  const ready = slotNeeded(mode).map(slot => slotReadyText(slot)).filter(Boolean).map(r => r.text);
  if (ready.length) rows.push(["平台就绪", ready.join("；")]);
  summary.innerHTML = `<dl class="summary-list">${rows.map(([k, v]) => `<div><dt>${escapeHtml(k)}</dt><dd>${escapeHtml(v)}</dd></div>`).join("")}</dl>`;
  const confirmBtn = document.getElementById("confirm");
  if (confirmBtn) confirmBtn.disabled = state.wizard.submitting || !canSubmitRun();
}

/* ===== 范围解析 ===== */

function shuffled(items) {
  const copy = items.slice();
  for (let i = copy.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
}

async function questionCases(all = false, predicate = null) {
  const catalog = await getCatalog();
  let cases = (catalog.cases || []).filter(item => !String(item.case_id || "").startsWith("TMP-"));
  if (!all) cases = cases.filter(item => item.numeric_evaluable && item.realtime_ready);
  if (predicate) cases = cases.filter(predicate);
  return cases;
}

async function questionPool(all = false, predicate = null) {
  return (await questionCases(all, predicate)).map(item => item.case_id);
}

function groupByScene(cases) {
  const groups = new Map();
  for (const item of cases) {
    const key = item.scene_big || "未分类";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item.case_id);
  }
  return [...groups.values()];
}
function perCategoryFirst(cases, count = 2) { return groupByScene(cases).flatMap(ids => ids.slice(0, count)); }
function perCategoryRandom(cases, count = 5) { return groupByScene(cases).flatMap(ids => shuffled(ids).slice(0, count)); }

export async function resolveScope(scope) {
  if (scope === "custom") {
    const caseIds = document.getElementById("case-ids").value.split(/[,，\s]+/).filter(Boolean);
    if (!caseIds.length) throw new Error("请输入题号");
    const known = new Set(await questionPool(true));
    if (new Set(caseIds).size !== caseIds.length || caseIds.some(id => !known.has(id))) {
      throw new Error("题号必须存在且不能重复");
    }
    return caseIds;
  }
  if (scope === "verified") {
    const ids = await questionPool(false, item => item.business_verified);
    if (!ids.length) throw new Error("当前范围没有可测评题目");
    return ids;
  }
  if (scope === "percategory2") {
    const cases = await questionCases(false);
    if (!cases.length) throw new Error("当前范围没有可测评题目");
    return perCategoryFirst(cases, 2);
  }
  if (scope === "percategoryrandom5") {
    const cases = await questionCases(false);
    if (!cases.length) throw new Error("当前范围没有可测评题目");
    return perCategoryRandom(cases, 5);
  }
  const pool = await questionPool(scope === "all");
  if (!pool.length) throw new Error("当前范围没有可测评题目");
  if (scope === "all") return pool;
  if (scope === "sequential10") return pool.slice(0, 10);
  if (scope === "random10") return shuffled(pool).slice(0, 10);
  throw new Error("请选择题目范围");
}

export function adhocQuestionList() {
  const raw = document.getElementById("adhoc-text").value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
  return [...new Set(raw)];
}

export const waterLossQuestions = [
  "龙华水务10月高漏耗小区数相较于9月新增了哪些?按照布龙运营中心、龙华运营中心、观澜运营中心分别列表统计",
  "宝安10月高漏耗小区数相较于9月新增了哪些?按照多个运营中心分别列表统计生成宝安分公司的产销差报告",
  ...["宝安分公司", "龙华分公司", "集团公司"].flatMap(scope => [
    "①给当月产销差率、当月供水量、售水量、产销差量",
    "②按集团15%口径筛高漏耗小区，给数量、合计漏水量和完整明细",
    "③把上述小区与同月物理漏损预警、夜间小流预警按dmaid关联，给条数、连续天数、处置状态（上述小区指按集团15%口径筛出的高漏耗小区）",
    "④关联同期维修工单，给工单数、状态、是否销单（关联对象为按集团15%口径筛出的高漏耗小区）",
    "⑤预警持续但无工单闭环的判为疑似处置不彻底，未达15%但有持续物理预警且夜间流量超限又无工单的判为疑似隐藏暗漏",
    "⑥单列数据缺口，不得由无工单直接判定存在暗漏。"
  ].map(question => `以${scope}2026年8月为范围：${question}`))
];

/* ===== 打开 / 关闭 / 提交 ===== */

export function openWizard() {
  const dialog = document.getElementById("wizard");
  if (!dialog) return;
  const startError = document.getElementById("start-error");
  if (startError) startError.textContent = "";
  document.getElementById("wizard-form-reset-marker");
  if (!state.wizard.agentBNameDirty) {
    const inputB = document.getElementById("agent-b-name");
    if (inputB) inputB.value = defaultAgentBName();
  }
  state.wizard.open = true;
  state.wizard.step = 1;
  dialog.classList.add("show");
  dialog.setAttribute("aria-hidden", "false");
  paintWizard();
  if (state.wizard.mode === "report") loadReportOptions().then(() => paintStep3()).catch(() => {});
  if (state.wizard.mode === "reference_benchmark") loadReferenceSets().then(() => paintStep3()).catch(() => {});
}

export function closeWizard() {
  const dialog = document.getElementById("wizard");
  if (!dialog) return;
  state.wizard.open = false;
  dialog.classList.remove("show");
  dialog.setAttribute("aria-hidden", "true");
}

export function wizardNext() {
  if (state.wizard.step === 1) {
    state.wizard.step = 2;
    paintWizard();
  } else if (state.wizard.step === 2) {
    state.wizard.step = 3;
    const err = document.getElementById("start-error");
    if (err) err.textContent = "";
    paintWizard();
  }
}

export function wizardBack() {
  if (state.wizard.step > 1) {
    state.wizard.step -= 1;
    paintWizard();
  }
}

export async function startRun() {
  if (state.wizard.submitting || !canSubmitRun()) return;
  const button = document.getElementById("confirm");
  state.wizard.submitting = true;
  const dialog = document.getElementById("wizard");
  dialog.inert = true;
  notifyPlatformChange();
  if (button) {
    button.disabled = true;
    button.textContent = "正在准备…";
  }
  const errorEl = document.getElementById("start-error");
  if (errorEl) errorEl.textContent = "";
  // 冻结本次提交的模式、槽位与范围，避免异步准备期间被界面切换影响。
  const mode = state.wizard.mode;
  const activeSlot = mode === "report" ? "primary" : state.platform.currentSlot;
  const templateId = state.platform.slots.secondary.selectedTemplateId;
  const scopeValue = document.getElementById("scope").value;
  const agentNameInput = document.getElementById("agent-name");
  const agentName = state.wizard.agentANameDirty ? (agentNameInput?.value || "").trim() : "";
  try {
    let body;
    if (mode === "dual_agent") {
      if (state.platform.raw?.enabled && (!slotConnected("primary") || !slotConnected("secondary"))) {
        throw new Error("请先在平台连接中完成平台 A 与平台 B 的登录");
      }
      const agentAName = (document.getElementById("agent-a-name").value || "").trim() || "漏损智能体（A）";
      const agentBName = (document.getElementById("agent-b-name").value || "").trim() || defaultAgentBName();
      body = { run_mode: "dual_agent", agent_name: agentAName, secondary_agent_name: agentBName };
      if (scopeValue === "adhoc") {
        const questions = adhocQuestionList();
        if (!questions.length) throw new Error("请至少输入一道题");
        body.adhoc_questions = questions;
      } else {
        body.case_ids = await resolveScope(scopeValue);
        body.numeric_only = scopeValue !== "all";
      }
    } else if (mode === "reference_benchmark") {
      const referenceSource = document.getElementById("reference-source").value;
      const referenceAgentName = (agentName || document.getElementById("agent-name").value || "water-loss-agent").trim();
      body = { run_mode: "sql_benchmark", reference_source: referenceSource, numeric_only: false, agent_name: referenceAgentName };
      if (referenceSource === "snapshot") {
        await loadReferenceSets();
        const setId = document.getElementById("reference-set").value;
        if (!setId) throw new Error("请先导入并选择冻结参考集");
        body.reference_set_id = setId;
      }
      if (state.platform.raw?.enabled) body.platform_slot = activeSlot;
    } else if (mode === "report" || scopeValue === REPORT_SCOPE) {
      await loadReportOptions();
      const reportCaseIds = selectedReportCaseIds();
      if (!reportCaseIds.length) throw new Error("请至少选择一道报告评测题");
      body = { run_mode: "report", report_case_ids: reportCaseIds, platform_slot: activeSlot };
      if (agentName) body.agent_name = agentName;
    } else if (scopeValue === "adhoc") {
      const questions = adhocQuestionList();
      if (!questions.length) throw new Error("请至少输入一道题");
      body = { numeric_only: true, adhoc_questions: questions, anchor_time: null };
      if (state.platform.raw?.enabled) body.platform_slot = activeSlot;
      if (agentName) body.agent_name = agentName;
    } else {
      const case_ids = await resolveScope(scopeValue);
      body = { numeric_only: scopeValue !== "all", case_ids, anchor_time: null };
      if (state.platform.raw?.enabled) body.platform_slot = activeSlot;
      if (agentName) body.agent_name = agentName;
    }
    if (mode !== "dual_agent" && activeSlot === "secondary") body.template_id = templateId;

    // 先校验范围，再按 A→B 串行补缺会话，复查后仅提交一次。
    if (state.platform.raw?.enabled) {
      const slots = mode === "dual_agent" ? ["primary", "secondary"] : [activeSlot];
      const before = slots.map(slot => getSlotState(slot));
      await refreshPlatformStatus();
      const checkSlots = () => {
        if (!canSubmitRun() || slots.some((slot, i) => {
          const now = getSlotState(slot);
          const old = before[i];
          return now?.account_name !== old?.account_name ||
            (old?.selected_session && now?.selected_session?.ref !== old.selected_session.ref) ||
            (slot === "secondary" && templateId !== state.platform.slots.secondary.selectedTemplateId);
        })) throw new Error("账号、模板或会话状态已变化，请核对后重新开始");
      };
      checkSlots();
      for (const slot of slots) {
        if (!slotConnected(slot)) {
          throw new Error(slot === "secondary" ? "请先在平台连接中登录平台 B" : "请先在平台连接中登录平台 A");
        }
        if (getSlotState(slot)?.selected_session) continue;
        if (button) button.textContent = "正在准备测试会话…";
        await createSlotSession(slot);
        await refreshPlatformStatus();
        checkSlots();
        if (!getSlotState(slot)?.selected_session) {
          throw new Error("测试会话未就绪，请稍后重试");
        }
      }
    }

    if (mode === "dual_agent") {
      const primaryRef = getSlotState("primary")?.selected_session?.ref;
      const secondaryRef = getSlotState("secondary")?.selected_session?.ref;
      if (state.platform.raw?.enabled && (!primaryRef || !secondaryRef)) {
        throw new Error("测试会话未就绪，请稍后重试");
      }
      if (primaryRef) body.session_ref = primaryRef;
      if (secondaryRef) body.secondary_session_ref = secondaryRef;
      if (state.platform.raw?.enabled) body.secondary_template_id = templateId;
    } else {
      const activeRef = getSlotState(activeSlot)?.selected_session?.ref;
      if (state.platform.raw?.enabled && !activeRef) {
        throw new Error("测试会话未就绪，请稍后重试");
      }
      if (activeRef) body.session_ref = activeRef;
    }

    if (button) button.textContent = "正在启动测评…";
    const created = await postRun(body).catch(error => {
      if (!error.code) throw new Error("启动结果未知，请先核对历史批次，避免重复发问");
      throw error;
    });
    location.href = "/runs/" + encodeURIComponent(created.run_id);
  } catch (err) {
    const box = document.getElementById("start-error");
    if (box) box.textContent = err.message;
    if (err.code?.startsWith("platform_auth_")) await refreshPlatformStatus().catch(() => {});
    await import("../platform.js").then(m => m.ensureVisibleCaptchas()).catch(() => {});
  } finally {
    state.wizard.submitting = false;
    dialog.inert = false;
    if (button) button.textContent = "开始";
    notifyPlatformChange();
  }
}

export { MODE_LABELS };
