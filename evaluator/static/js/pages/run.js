// 批次概览：三层减负（核心 KPI → 结论分布条 + 细分诊断折叠 → 题目结果表 + 快捷筛选）。
import { escapeHtml, pct, metricValue, compactDuration, localTime, pathRunId, getRun, getProgress, getRunCases } from "../api.js";
import {
  METRIC_NAMES, METRIC_HINTS, runStatusLabel, verdictLabel, referenceStatusLabel, displayGradeLabel,
  MODE_LABELS,
} from "../copy.js";
import state from "../state.js";
import { issueTypeLabels, dualDimensionLabels, dualDimensionOrder, consistencyLabel } from "../components/diff.js";

const STATUS_SEGMENTS = [
  ["QUALIFIED", "合格"],
  ["PARTIAL", "部分作答"],
  ["UNQUALIFIED", "不合格"],
  ["UNEVALUABLE", "无法评估"],
];

const DUAL_SEGMENTS = [
  ["A_WIN", "智能体 A 胜"],
  ["B_WIN", "智能体 B 胜"],
  ["TIE_CONSISTENT", "一致平局"],
  ["BOTH_POOR", "双差"],
  ["UNEVALUABLE", "无法评估"],
];

let quickFilter = ""; // "" | "failed" | "review"

function renderRunProgress(progress, status) {
  const box = document.getElementById("run-progress");
  if (!box) return;
  const running = status === "RUNNING" || status === "PENDING";
  const total = Number(progress.total) || 0;
  if (!running || !total) { box.hidden = true; box.innerHTML = ""; return; }
  const done = Number(progress.done) || 0;
  const ratio = Math.max(0, Math.min(100, Math.round(done / total * 100)));
  const phases = {
    preparing: "准备问数", sql: "SQL 核对", evaluating: "整理与评测",
    asking_a: "智能体 A 问数中", asking_b: "智能体 B 问数中",
    comparing: "双智能体对比评估", dual_evaluating: "双智能体对比评估",
  };
  const active = (progress.active_cases || []).map(item => {
    const label = item.phase === "asking"
      ? `${localTime(item.ask_started_at)} 开始问数（北京时间） · 已用 ${compactDuration(item.ask_elapsed_ms)}`
      : phases[item.phase];
    return `<li><strong>${escapeHtml(item.case_id)}</strong> · ${escapeHtml(label || "执行中")}</li>`;
  });
  const pending = done >= total ? "正在汇总评测" : "等待问数开始";
  box.hidden = false;
  box.innerHTML = `<div class="progress-head"><strong>执行进度 ${done} / ${total}</strong><span>${ratio}%</span></div>
    <div class="progress-bar" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${ratio}"><i style="width:${ratio}%"></i></div>
    ${progress.current_question ? `<p class="progress-question">当前题目：${escapeHtml(String(progress.current_question))}</p>` : ""}
    ${active.length ? `<ul class="progress-cases">${active.join("")}</ul>` : `<p class="progress-cases">${pending}</p>`}`;
}

/* ===== 第一层：核心 KPI 卡 ===== */

function kpiCard(label, value, hint, index) {
  return `<div class="card stat primary-metric metric-${index}">
    <div class="label">${escapeHtml(label)}</div>
    <div class="value">${escapeHtml(value)}</div>
    <div class="hint">${escapeHtml(hint)}</div>
  </div>`;
}

/* ===== 第二层：结论分布条 + 细分诊断 ===== */

function renderStatusBar(segments, counts, total, extraHtml = "") {
  const sum = segments.reduce((acc, [key]) => acc + (Number(counts[key]) || 0), 0);
  const denominator = total || sum || 1;
  const bar = segments.map(([key, label]) => {
    const n = Number(counts[key]) || 0;
    if (!n) return "";
    const w = (n / denominator) * 100;
    return `<span class="seg seg-${escapeHtml(key)}" style="width:${w.toFixed(2)}%" title="${escapeHtml(label)} ${n} 题（${pct(n / denominator)}）"></span>`;
  }).join("");
  const legend = segments.map(([key, label]) => {
    const n = Number(counts[key]) || 0;
    return `<li class="legend-item legend-${escapeHtml(key)}"><span class="legend-dot"></span><span class="legend-label">${escapeHtml(label)}</span><strong>${n}</strong></li>`;
  }).join("");
  return `<div class="conclusion-bar" role="img" aria-label="结论分布">${bar || '<span class="seg seg-empty" style="width:100%"></span>'}</div>
    <ul class="conclusion-legend">${legend}</ul>${extraHtml}`;
}

function paintBreakdown(metrics, isDual, isReference) {
  const box = document.getElementById("status-breakdown");
  if (!box) return;
  const e = metrics;
  const blocks = [];
  if (isDual) {
    const dual = e.dual || {};
    const cc = dual.consistency_counts || {};
    blocks.push(`<div class="breakdown-block"><h4>一致性分布</h4><ul class="breakdown-list">
      <li>一致 <strong>${cc.CONSISTENT ?? 0}</strong></li>
      <li>部分一致 <strong>${cc.PARTIALLY_CONSISTENT ?? cc.PARTIAL ?? 0}</strong></li>
      <li>不一致 <strong>${cc.INCONSISTENT ?? cc.DIVERGENT ?? 0}</strong></li>
      <li>待确认 <strong>${cc.UNKNOWN ?? 0}</strong></li></ul>
      <p class="breakdown-hint">平均耗时 A ${escapeHtml(compactDuration(dual.avg_latency_a_ms))} vs B ${escapeHtml(compactDuration(dual.avg_latency_b_ms))}</p></div>`);
    const dims = e.dimension_metrics || {};
    blocks.push(`<div class="breakdown-block"><h4>六维一致情况</h4><div class="table-scroll"><table class="mini-table"><thead><tr><th>维度</th><th>一致</th><th>部分</th><th>不一致</th><th>可评估</th></tr></thead><tbody>${
      dualDimensionOrder.map(key => {
        const d = dims[key] || {};
        return `<tr><td>${escapeHtml(dualDimensionLabels[key] || key)}</td><td>${d.matched ?? 0}</td><td>${d.partial ?? 0}</td><td>${d.mismatched ?? 0}</td><td>${d.evaluable ?? 0}</td></tr>`;
      }).join("")
    }</tbody></table></div></div>`);
  } else {
    const distribution = Object.entries(e.primary_issue_distribution || {}).sort((a, b) => b[1] - a[1]);
    blocks.push(`<div class="breakdown-block"><h4>主要问题分布</h4>${distribution.length
      ? `<ul class="breakdown-list">${distribution.slice(0, 6).map(([code, count]) => `<li>${escapeHtml(issueTypeLabels[code] || code)} <strong>${count}</strong></li>`).join("")}</ul>`
      : '<p class="breakdown-hint">暂无问题记录。</p>'}</div>`);
    if (isReference) {
      const grades = (e.reference && e.reference.display_grade_distribution) || {};
      blocks.push(`<div class="breakdown-block"><h4>展示结论分布</h4>${Object.keys(grades).length
        ? `<ul class="breakdown-list">${Object.entries(grades).map(([key, count]) => `<li>${escapeHtml(displayGradeLabel(key))} <strong>${count}</strong></li>`).join("")}</ul>`
        : '<p class="breakdown-hint">暂无展示结论。</p>'}</div>`);
      const refStatuses = (e.reference && e.reference.status_counts) || {};
      blocks.push(`<div class="breakdown-block"><h4>基准状态分布</h4>${Object.keys(refStatuses).length
        ? `<ul class="breakdown-list">${Object.entries(refStatuses).map(([key, count]) => `<li>${escapeHtml(referenceStatusLabel(key))} <strong>${count}</strong></li>`).join("")}</ul>`
        : '<p class="breakdown-hint">暂无基准状态。</p>'}</div>`);
    } else if (e.report) {
      const checks = e.report.checks || [];
      blocks.push(`<div class="breakdown-block"><h4>报告检查项</h4>${checks.length
        ? `<ul class="breakdown-list">${checks.map(item => `<li>${escapeHtml(item.label)} <strong>通过 ${item.passed} · 未满足 ${item.failed} · 待核验 ${item.unknown}</strong></li>`).join("")}</ul>`
        : '<p class="breakdown-hint">等待报告评测结果。</p>'}</div>`);
    } else {
      const dims = e.dimension_metrics || {};
      const order = ["period", "scope", "grain", "field_coverage", "row_coverage", "numeric_accuracy", "unit_caliber"];
      blocks.push(`<div class="breakdown-block"><h4>七维核验一致率</h4><div class="table-scroll"><table class="mini-table"><thead><tr><th>维度</th><th>一致率</th><th>一致</th><th>部分</th><th>不一致</th></tr></thead><tbody>${
        order.map(key => {
          const d = dims[key] || {};
          return `<tr><td>${escapeHtml((d.label || key).replace("一致率", ""))}</td><td>${d.rate === null || d.rate === undefined ? "—" : pct(d.rate)}</td><td>${d.matched ?? 0}</td><td>${d.partial ?? 0}</td><td>${d.mismatched ?? 0}</td></tr>`;
        }).join("")
      }</tbody></table></div></div>`);
    }
  }
  box.innerHTML = blocks.join("");
}

export function paintRun(metrics, isDual, isReference, reportRun) {
  // 第一层：KPI
  const s = state.run.summary || {};
  const e = metrics || {};
  const final = e.final || {};
  const quality = e.report || e.numeric || {};
  const assessability = e.assessability || {};
  state.run.isDual = isDual;
  state.run.isReference = isReference;
  state.run.metrics = metrics;

  const cardsBox = document.getElementById("metric-cards");
  const helpBox = document.getElementById("kpi-help");
  if (isDual) {
    const dual = e.dual || {};
    const wc = dual.winner_counts || final.statuses || {};
    const cc = dual.consistency_counts || {};
    const totalQ = e.total_questions || 0;
    const evalQ = dual.evaluable_questions ?? assessability.evaluable_questions ?? 0;
    cardsBox.innerHTML = [
      kpiCard(METRIC_NAMES.consistency, metricValue(dual.consistency_rate), hintOf(METRIC_NAMES.consistency), 0),
      kpiCard(METRIC_NAMES.completion, metricValue(dual.both_completed_rate ?? final.pass_rate, "暂无题目"), `${dual.both_completed ?? 0} / ${totalQ} 道题双边完成（A ${dual.a_completed ?? 0} · B ${dual.b_completed ?? 0}）`, 1),
      kpiCard(METRIC_NAMES.winnerDistribution, `A胜 ${wc.A_WIN ?? 0} · B胜 ${wc.B_WIN ?? 0} · 平 ${wc.TIE_CONSISTENT ?? 0}`, `可评估 ${evalQ} 题 · ${METRIC_NAMES.assessable} ${metricValue(assessability.rate, "—")}`, 2),
    ].join("");
    if (helpBox) helpBox.innerHTML = `<details class="kpi-help"><summary>指标口径说明</summary><ul>
      <li>${escapeHtml(METRIC_NAMES.consistency)}：${escapeHtml(METRIC_HINTS.consistency)}</li>
      <li>${escapeHtml(METRIC_NAMES.completion)}：${escapeHtml(METRIC_HINTS.completion)}</li>
      <li>${escapeHtml(METRIC_NAMES.winnerDistribution)}：${escapeHtml(METRIC_HINTS.winnerDistribution)}</li>
    </ul></details>`;
    paintStatusBar(DUAL_SEGMENTS, final.statuses || wc, totalQ);
  } else {
    const anti = s.anti_fabrication || (e.reference && e.reference.anti_fabrication) || {};
    if (isReference) {
      cardsBox.innerHTML = [
        kpiCard(METRIC_NAMES.qualified, metricValue(quality.accuracy), `${quality.qualified_questions || 0} / ${quality.evaluable_questions || 0} 道可评估题合格（部分作答不计）`, 0),
        kpiCard(METRIC_NAMES.completion, metricValue(final.pass_rate, "暂无题目"), `${final.generated_questions || 0} / ${e.total_questions || 0} 道题已生成结果`, 1),
        kpiCard(`${METRIC_NAMES.antiHallucination}`, anti.score === null || anti.score === undefined ? "暂无样本" : pct(anti.score), `已核验 ${anti.checked ?? 0} 题 · 通过 ${anti.passed ?? 0} · 失败 ${anti.failed ?? 0} · 待复核 ${anti.review ?? 0}`, 2),
      ].join("");
    } else {
      const label2 = reportRun ? METRIC_NAMES.qualified : METRIC_NAMES.qualified;
      cardsBox.innerHTML = [
        kpiCard(label2, metricValue(quality.accuracy), `${quality.qualified_questions || 0} / ${quality.evaluable_questions || 0} 道可评估题合格（部分作答不计）`, 0),
        kpiCard(METRIC_NAMES.completion, metricValue(final.pass_rate, "暂无题目"), `${final.generated_questions || 0} / ${e.total_questions || 0} 道题${reportRun ? "已完整响应" : "智能体已生成结果"}`, 1),
        kpiCard(METRIC_NAMES.assessable, metricValue(assessability.rate), `${assessability.evaluable_questions || 0} / ${e.total_questions || 0} 道题可自动比对或已人工复核`, 2),
      ].join("");
    }
    if (helpBox) {
      const extra = isReference
        ? `<li>${escapeHtml(METRIC_NAMES.antiHallucination)}：${escapeHtml(METRIC_HINTS.antiHallucination)}</li>`
        : "";
      helpBox.innerHTML = `<details class="kpi-help"><summary>指标口径说明</summary><ul>
        <li>${escapeHtml(METRIC_NAMES.qualified)}：${escapeHtml(METRIC_HINTS.qualified)}</li>
        <li>${escapeHtml(METRIC_NAMES.completion)}：${escapeHtml(METRIC_HINTS.completion)}</li>
        <li>${escapeHtml(METRIC_NAMES.assessable)}：${escapeHtml(METRIC_HINTS.assessable)}</li>${extra}
      </ul></details>`;
    }
    paintStatusBar(STATUS_SEGMENTS, final.statuses || {}, e.total_questions || 0);
  }
  paintBreakdown(e, isDual, isReference);
}

function hintOf(label) {
  return METRIC_HINTS[label === METRIC_NAMES.consistency ? "consistency" : label === METRIC_NAMES.completion ? "completion" : "winnerDistribution"];
}

function paintStatusBar(segments, counts, total) {
  const box = document.getElementById("status-summary");
  if (!box) return;
  const extra = `<details class="diagnostics-details"><summary>细分诊断（按原因 / 基准状态）</summary><div id="status-breakdown" class="status-breakdown"></div></details>`;
  // 只重建分布条部分，保留 breakdown 节点由 paintBreakdown 渲染
  const existing = document.getElementById("status-breakdown");
  const container = document.createElement("div");
  container.innerHTML = renderStatusBar(segments, counts, total, extra);
  // 如果已有折叠区，保持打开状态
  const wasOpen = box.querySelector(".diagnostics-details")?.open || false;
  box.innerHTML = container.innerHTML;
  const details = box.querySelector(".diagnostics-details");
  if (details) details.open = wasOpen;
}

/* ===== 第三层：题目结果表 ===== */

function verdictNote(c) {
  if (c.reason_label) return c.summary || c.reason_label;
  const refLabel = c.reference_source && c.reference_source !== "sql" ? "接口基准" : "SQL 基准";
  if (c.final_verdict === "UNEVALUABLE" || c.auto_verdict === "UNEVALUABLE") return "无法自动比对";
  if (c.final_verdict === "PARTIAL" || c.auto_verdict === "PARTIAL") return "部分正确";
  if (c.final_verdict === "QUALIFIED" || c.auto_verdict === "QUALIFIED") return `与${refLabel}一致`;
  return `与${refLabel}不一致`;
}

function dualVerdictNote(c) {
  if (c.summary) return c.summary;
  const verdict = c.final_verdict || c.auto_verdict;
  if (verdict === "A_WIN") return "智能体 A 综合表现更优";
  if (verdict === "B_WIN") return "智能体 B 综合表现更优";
  if (verdict === "TIE_CONSISTENT") return "双边回答结论一致";
  if (verdict === "BOTH_POOR") return "双边回答均存在明显不足";
  return "无法自动评估";
}

export function resultCell(c) {
  const verdict = c.final_verdict || "UNEVALUABLE";
  const overridden = Boolean(c.manual_verdict) && c.manual_verdict !== c.auto_verdict;
  const mark = overridden ? '<span class="verdict-stamp" aria-label="已人工改判">已改判</span>' : "";
  return `<span class="result-cell">${mark}<span class="result-tag ${escapeHtml(verdict)}">${escapeHtml(verdictLabel(verdict))}</span></span>`;
}

function isReviewCase(c) {
  return Boolean(c.manual_verdict) && c.manual_verdict !== c.auto_verdict;
}

function isFailedCase(c) {
  const v = c.final_verdict || "UNEVALUABLE";
  if (state.run.isDual) return v !== "TIE_CONSISTENT" && v !== "A_WIN" && v !== "B_WIN";
  if (state.run.isReference) {
    const grade = c.display_grade;
    if (grade) return /^FAIL_|^NEEDS_REVIEW/.test(grade);
  }
  return v === "UNQUALIFIED" || v === "PARTIAL";
}

function syncQuickFilters(total, shown) {
  const label = document.getElementById("case-count");
  if (label) label.textContent = `显示 ${shown} / ${total} 题`;
  document.querySelectorAll("[data-quick-filter]").forEach(btn => {
    btn.classList.toggle("is-active", btn.dataset.quickFilter === quickFilter);
    btn.setAttribute("aria-pressed", String(btn.dataset.quickFilter === quickFilter));
  });
}

export async function renderCaseTable(runId, isDual = false, runStatus = state.run.status) {
  const requestSeq = ++state.run.tableSeq;
  const params = new URLSearchParams();
  const q = document.getElementById("q").value;
  const status = document.getElementById("status").value;
  const resultType = document.getElementById("result-type").value;
  if (q) params.set("q", q);
  if (status) params.set("status", status);
  if (resultType) params.set("result_type", resultType);
  const data = await getRunCases(runId, params);
  if (requestSeq !== state.run.tableSeq) return false;
  const box = document.getElementById("case-table");
  const all = data.cases || [];
  const filteredWant = !q && !status && !resultType;
  let shown = all;
  if (quickFilter === "failed") shown = all.filter(isFailedCase);
  if (quickFilter === "review") shown = all.filter(isReviewCase);
  state.run.lastCases = all;
  if (!all.length) {
    let message;
    if (q || status || resultType) message = "没有符合筛选的题目。";
    else if (runStatus === "RUNNING") message = "正在执行首道题目，完成后将实时展示…";
    else if (runStatus === "PENDING") message = "批次已开始，正在准备题目…";
    else message = "本批次没有题目结果。";
    box.innerHTML = `<div class="empty">${escapeHtml(message)}</div>`;
    syncQuickFilters(0, 0);
    return true;
  }
  if (!shown.length) {
    box.innerHTML = `<div class="empty">没有符合快捷筛选的题目。</div>`;
    syncQuickFilters(all.length, 0);
    return true;
  }
  const cell = (text, title, cls = "") => `<td class="${cls}" title="${escapeHtml(title)}"><span class="cell-clamp">${escapeHtml(text)}</span></td>`;
  if (isDual) {
    box.innerHTML = `<div class="table-scroll" tabindex="0" role="region" aria-label="题目结果，可横向滚动"><table class="dual-case-table"><thead><tr><th>题号</th><th>对比结论</th><th>一致性</th><th>问题</th><th>双边耗时</th><th>结论说明</th></tr></thead><tbody>${
      shown.map(c => {
        const note = dualVerdictNote(c);
        const question = c.question || "";
        const consistency = c.consistency || "UNKNOWN";
        const aMs = (c.agent_timings || {}).completed_ms ?? (c.agent_timings || {}).transport_total_ms ?? c.agent_latency_ms ?? c.latency_a_ms;
        const bMs = (c.agent_b_timings || {}).completed_ms ?? (c.agent_b_timings || {}).transport_total_ms ?? c.agent_b_latency_ms ?? c.latency_b_ms;
        const timing = `A ${compactDuration(aMs)} · B ${compactDuration(bMs)}`;
        return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}">
          <td class="nowrap">${escapeHtml(c.case_id)}</td>
          <td>${resultCell(c)}</td>
          <td><span class="consistency-tag ${escapeHtml(consistency)}">${escapeHtml(consistencyLabel(consistency))}</span></td>
          ${cell(question, question, "question-cell")}
          <td class="nowrap" title="${escapeHtml(timing)}">${escapeHtml(timing)}</td>
          ${cell(note, note, "note-cell")}
        </tr>`;
      }).join("")
    }</tbody></table></div>`;
  } else {
    const isReference = shown.some(c => c.reference_source && c.reference_source !== "sql");
    box.innerHTML = isReference
      ? `<div class="table-scroll" tabindex="0" role="region" aria-label="题目结果，可横向滚动"><table><thead><tr><th>题号</th><th>结果</th><th>展示结论</th><th>基准状态</th><th>主要问题</th><th>问题</th><th>结论说明</th></tr></thead><tbody>${
          shown.map(c => {
            const note = c.plain_explanation || verdictNote(c);
            const question = c.question || "";
            const issue = issueTypeLabels[c.primary_issue_code] || c.reason_label || "—";
            return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}"><td class="nowrap">${escapeHtml(c.case_id)}</td><td>${resultCell(c)}</td><td class="nowrap">${escapeHtml(displayGradeLabel(c.display_grade))}</td><td class="nowrap">${escapeHtml(referenceStatusLabel(c.reference_status))}</td><td class="nowrap">${escapeHtml(issue)}</td>${cell(question, question, "question-cell")}${cell(note, note, "note-cell")}</tr>`;
          }).join("")
        }</tbody></table></div>`
      : `<div class="table-scroll" tabindex="0" role="region" aria-label="题目结果，可横向滚动"><table><thead><tr><th>题号</th><th>结果</th><th>主要问题</th><th>问题</th><th>耗时</th><th>结论说明</th></tr></thead><tbody>${
          shown.map(c => {
            const note = verdictNote(c);
            const question = c.question || "";
            const issue = issueTypeLabels[c.primary_issue_code] || c.reason_label || "—";
            const agentMs = (c.agent_timings || {}).completed_ms ?? (c.agent_timings || {}).transport_total_ms ?? c.agent_latency_ms;
            const timing = `智能体 ${compactDuration(agentMs)}` + (c.result_type === "report" ? "" : ` · SQL ${compactDuration(c.sql_latency_ms)}`);
            return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}"><td class="nowrap">${escapeHtml(c.case_id)}</td><td>${resultCell(c)}</td><td class="nowrap">${escapeHtml(issue)}</td>${cell(question, question, "question-cell")}<td class="nowrap" title="${escapeHtml(timing)}">${escapeHtml(timing)}</td>${cell(note, note, "note-cell")}</tr>`;
          }).join("")
        }</tbody></table></div>`;
  }
  syncQuickFilters(all.length, shown.length);
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => location.href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(tr.dataset.id)}`));
  return true;
}

function syncRunStatusFilterOptions(isDual) {
  const select = document.getElementById("status");
  if (!select) return;
  const targetMode = isDual ? "dual" : "standard";
  if (select.dataset.mode === targetMode) return;
  const previous = select.value;
  const options = isDual
    ? [["", "全部状态"], ["A_WIN", "智能体 A 胜"], ["B_WIN", "智能体 B 胜"], ["TIE_CONSISTENT", "一致平局"], ["BOTH_POOR", "双差"], ["UNEVALUABLE", "无法评估"]]
    : [["", "全部状态"], ["QUALIFIED", "合格"], ["PARTIAL", "部分作答"], ["UNQUALIFIED", "不合格"], ["UNEVALUABLE", "无法评估"]];
  select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  if (options.some(([value]) => value === previous)) select.value = previous;
  select.dataset.mode = targetMode;
}

export async function initRun() {
  const runId = pathRunId();
  state.run.id = runId;

  const apply = async () => {
    const run = await getRun(runId);
    const s = run.summary || {};
    state.run.summary = s;
    state.run.status = run.status;
    const e = run.evaluation_metrics || {};
    const isDual = e.run_mode === "dual_agent" || run.run_mode === "dual_agent" || Boolean(e.dual);
    const isReference = (s.reference_source || "sql") !== "sql";
    const reportRun = Boolean(e.report);
    const progress = (run.status === "RUNNING" || run.status === "PENDING") ? await getProgress(runId) : {};
    const sessionName = run.platform_session?.name;
    const secondarySessionName = run.secondary_platform_session?.name
      || (run.platform_session?.secondary_ref ? `测评-${String(run.platform_session.secondary_ref).slice(0, 8)}` : "");
    const boundSlot = run.platform_session?.slot;
    const slotLabel = boundSlot === "secondary" ? "平台 B" : boundSlot === "primary" ? "平台 A" : "";
    const sessionMeta = [slotLabel, sessionName, secondarySessionName].filter(Boolean).join(" / ");
    const modeKey = isDual ? "dual_agent" : reportRun ? "report" : isReference ? "reference_benchmark" : "sql_benchmark";
    document.getElementById("run-title").textContent = "批次概览";
    document.getElementById("run-mode-badge").innerHTML = `<span class="mode-badge ${{ sql_benchmark: "mode-sql", dual_agent: "mode-dual", report: "mode-report", reference_benchmark: "mode-reference" }[modeKey]}">${escapeHtml(MODE_LABELS[modeKey])}</span>`;
    const subtitle = document.getElementById("run-subtitle");
    if (subtitle) {
      if (isDual) {
        const dual = e.dual || {};
        const nameA = dual.agent_a_name || run.agent_name || "智能体 A";
        const nameB = dual.agent_b_name || run.secondary_agent_name || "智能体 B";
        subtitle.hidden = false;
        subtitle.innerHTML = `<span class="agent-pill agent-pill-a">A · ${escapeHtml(nameA)}</span><span>vs</span><span class="agent-pill agent-pill-b">B · ${escapeHtml(nameB)}</span>`;
      } else {
        subtitle.hidden = true;
        subtitle.innerHTML = "";
      }
    }
    const refPart = isReference ? ` · 基准 ${escapeHtml(s.reference_source)} · ${escapeHtml(s.reference_set_name || s.reference_set_id || "未记录")} · 评判 ${escapeHtml(s.judge_mode || "v2")}` : "";
    document.getElementById("run-meta").innerHTML = `${escapeHtml(run.run_id)} · ${escapeHtml(runStatusLabel(run.status))}${sessionMeta ? ` · ${escapeHtml(sessionMeta)}` : ""}${refPart} · 基准时间 ${escapeHtml(localTime(s.anchor_time || run.anchor_time))}${s.watermark_stable === false ? " · 数据水位发生变化" : ""}`;
    renderRunProgress(progress, run.status);
    paintRun(e, isDual, isReference, reportRun);
    syncRunStatusFilterOptions(isDual);
    await renderCaseTable(runId, isDual, run.status);
    if (run.status === "RUNNING" || run.status === "PENDING") setTimeout(apply, 1200);
  };

  document.getElementById("export-json").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=json`;
  document.getElementById("export-xlsx").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=xlsx`;
  document.getElementById("export-html").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=html`;
  ["q", "status", "result-type"].forEach(id => {
    const el = document.getElementById(id);
    if (!el) return;
    el.addEventListener("input", () => renderCaseTable(runId, state.run.isDual, state.run.status));
    el.addEventListener("change", () => renderCaseTable(runId, state.run.isDual, state.run.status));
  });
  document.querySelectorAll("[data-quick-filter]").forEach(btn => {
    btn.onclick = () => {
      quickFilter = quickFilter === btn.dataset.quickFilter ? "" : btn.dataset.quickFilter;
      renderCaseTable(runId, state.run.isDual, state.run.status);
    };
  });
  try {
    await apply();
  } catch (err) {
    document.getElementById("case-table").innerHTML = `<div class="empty">${escapeHtml(err.message)}</div>`;
  }
}
