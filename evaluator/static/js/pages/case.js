// 题目详情：顶部题号/题目/当前结论 + 紧凑人工复核改判操作组 + 上/下一题；主体左右对照与核验结论；技术详情 Tab。
import {
  escapeHtml, inlineMarkdown, pathRunId, pathCaseId, localTime, duration, compactDuration,
  errorText, infoRows, getCase, postVerdict,
} from "../api.js";
import { verdictLabel, REVIEW_COPY, referenceStatusLabel, displayGradeLabel } from "../copy.js";
import state from "../state.js";
import {
  dimensionLabels, dualDimensionLabels, renderLlmDiff, bindLlmDiff, renderDualDiff, bindDualDiff,
  renderHybridJudgments, renderReferenceBundleHtml, dualSideLabel,
} from "../components/diff.js";
import { sqlTable, renderSqlPanel, reconciliationRows, querySummaryHtml } from "../components/sql.js";
import {
  agentOverview, legacyEvents, executionResult, processReviewPanel, processTimeline,
  performanceTrace, agentRequestResponseBlock,
} from "../components/process.js";
import {
  loadCaseAnnotations, renderAnnotationPanel,
} from "../components/annotation.js";
import { toast } from "../toast.js";

function mdTables(text) {
  if (!text) return "<em>无回答</em>";
  const lines = text.split(/\n/);
  let html = "", inTable = false, rows = [];
  const flush = () => {
    if (!rows.length) return;
    html += "<table class='md-table'>" + rows.map((r, i) => {
      const tag = i === 0 ? "th" : "td";
      if (i === 1 && r.every(c => /^:?-{2,}:?$/.test(c))) return "";
      return "<tr>" + r.map(c => `<${tag}>${inlineMarkdown(c)}</${tag}>`).join("") + "</tr>";
    }).join("") + "</table>";
    rows = [];
  };
  lines.forEach(line => {
    if (line.trim().startsWith("|")) {
      inTable = true;
      rows.push(line.trim().replace(/^\||\|$/g, "").split("|").map(s => s.trim()));
    } else {
      if (inTable) { flush(); inTable = false; }
      if (line.trim()) {
        const heading = line.match(/^#{1,6}\s+(.+)/);
        html += heading ? `<h3>${inlineMarkdown(heading[1])}</h3>` : `<p>${inlineMarkdown(line)}</p>`;
      }
    }
  });
  if (inTable) flush();
  return html || `<pre>${escapeHtml(text)}</pre>`;
}

function reportCheckTable(evaluation, labels) {
  const rows = Object.entries(evaluation.dimensions || {}).map(([key, item]) => {
    const status = { MATCH: "通过", MISMATCH: "未满足", UNKNOWN: "待核验" }[item.status] || "待核验";
    return `<tr><td>${escapeHtml(labels[key] || key)}</td><td>${status}</td><td>${escapeHtml(item.reason || "—")}${item.evidence ? `<p>${escapeHtml(item.evidence)}</p>` : ""}</td></tr>`;
  });
  return rows.length
    ? `<div class="table-scroll"><table><thead><tr><th scope="col">检查项</th><th scope="col">状态</th><th scope="col">依据</th></tr></thead><tbody>${rows.join("")}</tbody></table></div>`
    : "<p>尚无报告评测记录。</p>";
}

function dualPaneHeaderHtml(title, completed, statusText, latencyMs) {
  const statusLabel = completed === true ? "已完成" : statusText === "completed" ? "已完成" : (statusText || (completed === false ? "未完成" : "未知"));
  const statusCls = (completed === true || statusText === "completed") ? "is-ok" : "is-fail";
  const dur = compactDuration(latencyMs);
  return `<strong>${escapeHtml(title)}</strong><span class="pane-badges"><span class="pane-badge ${statusCls}">${escapeHtml(statusLabel)}</span><span class="pane-badge">耗时 ${escapeHtml(dur)}</span></span>`;
}

/* ===== 标题区：题目 + 结论徽章 + 人工复核改判组 + 上/下一题 ===== */

function paintHeader(detail, judgment, isDual, isReference, result) {
  document.getElementById("case-title").textContent = detail.case_id || pathCaseId();
  const question = result.question || (detail.contract || {}).question || "";
  document.getElementById("case-question").textContent = question;
  const kicker = document.getElementById("case-kicker");
  const parts = [result.scene_big, result.result_type];
  if (isDual) parts.push("双智能体对比");
  if (isReference) parts.push(`展示结论 ${displayGradeLabel(result.display_grade)}`, `基准 ${referenceStatusLabel(result.reference_status)}`);
  kicker.textContent = parts.filter(Boolean).join(" · ");

  // 当前结论
  const verdict = judgment.final_verdict || judgment.auto_verdict || "UNEVALUABLE";
  const overridden = Boolean(judgment.manual_verdict) && judgment.manual_verdict !== judgment.auto_verdict;
  const current = document.getElementById("case-verdict-current");
  if (current) {
    current.innerHTML = `<span class="result-tag ${escapeHtml(verdict)}">${escapeHtml(verdictLabel(verdict))}</span>${overridden ? `<span class="verdict-stamp">已改判</span>` : ""}<span class="case-verdict-note">${overridden ? `自动结论：${escapeHtml(verdictLabel(judgment.auto_verdict))}` : ""}</span>`;
  }

  // 人工复核改判操作组：默认折叠，展开后选择结论
  const reviewGroup = document.getElementById("case-review-group");
  const options = isDual
    ? [["A_WIN", "智能体 A 胜"], ["B_WIN", "智能体 B 胜"], ["TIE_CONSISTENT", "一致平局"], ["BOTH_POOR", "双差"], ["UNEVALUABLE", "无法评估"]]
    : [["QUALIFIED", "合格"], ["PARTIAL", "部分作答"], ["UNQUALIFIED", "不合格"], ["UNEVALUABLE", "无法评估"]];
  if (reviewGroup) {
    reviewGroup.innerHTML = `<button type="button" class="btn ghost" id="case-review-toggle" aria-expanded="false">${REVIEW_COPY.action}</button>
      <div class="review-menu" id="case-review-menu" hidden>
        ${options.map(([code, label]) => `<button type="button" class="review-option${code === verdict ? " is-on" : ""}" data-verdict="${escapeHtml(code)}">${escapeHtml(label)}</button>`).join("")}
        ${overridden ? `<button type="button" class="review-option review-restore" data-verdict="__restore__">恢复自动结论（${escapeHtml(verdictLabel(judgment.auto_verdict))}）</button>` : ""}
      </div>`;
    const toggle = reviewGroup.querySelector("#case-review-toggle");
    const menu = reviewGroup.querySelector("#case-review-menu");
    toggle.onclick = () => {
      const open = menu.hidden;
      menu.hidden = !open;
      toggle.setAttribute("aria-expanded", String(open));
    };
  }
}

/* ===== 主：核验结论与差异 ===== */

function paintEvidence(detail, judgment) {
  const diffPane = document.getElementById("tab-diff");
  const result = detail.result || {};
  const isDual = state.run.isDual;
  const isReport = state.run.isReport;
  const isReference = state.run.isReference;
  if (isDual) {
    const agentAName = detail.agent_a_name || result.agent_name || "智能体 A";
    const agentBName = detail.agent_b_name || result.secondary_agent_name || "智能体 B";
    diffPane.innerHTML = renderDualDiff(detail.dual_evaluation, judgment, agentAName, agentBName);
    bindDualDiff(diffPane);
  } else if (isReport) {
    const evaluation = detail.report_evaluation || {};
    diffPane.innerHTML = `<p class="report-summary">${escapeHtml(judgment.summary || "")}</p>` + reportCheckTable(evaluation, detail.report_check_labels || {});
  } else if (isReference) {
    diffPane.innerHTML = renderHybridJudgments(detail) + renderLlmDiff(detail.llm_evaluation || detail.hybrid_evaluation, judgment);
    bindLlmDiff(diffPane);
  } else {
    diffPane.innerHTML = renderLlmDiff(detail.llm_evaluation, judgment);
    bindLlmDiff(diffPane);
  }
}

/* ===== 技术详情 Tab：原始请求/响应、SQL、执行记录、规则码 ===== */

function paintTech(detail) {
  const result = detail.result || {};
  const isDual = state.run.isDual;
  const isReport = state.run.isReport;
  const isReference = state.run.isReference;
  const alignment = result.alignment || {};
  const logs = detail.logs || {};
  const raw = (detail.agent_answer || {}).raw || {};
  const resp = raw.response || {};
  const tech = document.getElementById("tab-tech");
  if (!tech) return;

  const sections = [];
  // 1) 原始请求与响应
  if (isDual) {
    const agentAName = detail.agent_a_name || result.agent_name || "智能体 A";
    const agentBName = detail.agent_b_name || result.secondary_agent_name || "智能体 B";
    const timing = result.agent_timings || {};
    const timingB = detail.agent_b_timings || result.agent_b_timings || (detail.result_b || {}).agent_timings || {};
    const rawA = (detail.agent_answer || {}).raw || {};
    const rawB = (detail.agent_b_answer || {}).raw || {};
    const respA = rawA.response || {};
    const respB = rawB.response || {};
    const statusA = respA.completion_status || result.completion_status;
    const statusB = respB.completion_status || result.agent_b_completion_status || (detail.result_b || {}).completion_status;
    const processA = detail.process || null;
    const processB = detail.process_b || null;
    const resultB = detail.result_b || {
      turn_index: result.turn_index,
      completion_status: statusB || (detail.judgment?.agent_b_completed ? "completed" : "unknown"),
      agent_latency_ms: (timingB.completed_ms ?? timingB.transport_total_ms ?? result.agent_b_latency_ms),
      retries: result.agent_b_retries || 0,
      not_scored_reason: result.agent_b_not_scored_reason,
      primary_failure: result.agent_b_primary_failure,
      error_types: result.agent_b_error_types || [],
    };
    const logsA = Object.assign({}, logs, { agent_error: logs.agent_a_error || logs.agent_error });
    const logsB = detail.logs_b || { agent_error: logs.agent_b_error || respB.error, exceptions: logs.agent_b_exceptions || [] };
    sections.push(`<details class="tech-section"><summary>智能体 A / B 原始请求与返回</summary>
      <section class="dual-agent-block">${agentRequestResponseBlock(`一、${dualSideLabel(agentAName, "A")}请求与返回`, rawA, statusA)}</section>
      <section class="dual-agent-block">${agentRequestResponseBlock(`二、${dualSideLabel(agentBName, "B")}请求与返回`, rawB, statusB)}</section>
    </details>`);
    sections.push(`<details class="tech-section"><summary>执行记录 · ${escapeHtml(dualSideLabel(agentAName, "A"))}</summary>
      <section class="proc-part">
        <h3 class="proc-part-title">一、${escapeHtml(dualSideLabel(agentAName, "A"))}执行记录</h3>
        <div class="proc-block"><h4>1. 运行概览</h4>${agentOverview(result, timing, processA)}</div>
        <div class="proc-block"><h4>2. 执行时间轴</h4>${processA ? processTimeline(processA) : legacyEvents(respA)}${performanceTrace(processA?.performance)}</div>
        <div class="proc-block"><h4>3. 执行结果</h4>${executionResult(result, respA, logsA)}</div>
        <div class="proc-block"><h4>4. 过程评测</h4>${processReviewPanel(processA?.review, Boolean(processA), processA?.narrative)}</div>
      </section></details>`);
    sections.push(`<details class="tech-section"><summary>执行记录 · ${escapeHtml(dualSideLabel(agentBName, "B"))}</summary>
      <section class="proc-part">
        <h3 class="proc-part-title">二、${escapeHtml(dualSideLabel(agentBName, "B"))}执行记录</h3>
        <div class="proc-block"><h4>1. 运行概览</h4>${agentOverview(resultB, timingB, processB)}</div>
        <div class="proc-block"><h4>2. 执行时间轴</h4>${processB ? processTimeline(processB) : legacyEvents(respB)}${performanceTrace(processB?.performance)}</div>
        <div class="proc-block"><h4>3. 执行结果</h4>${executionResult(resultB, respB, logsB)}</div>
        <div class="proc-block"><h4>4. 过程评测</h4>${processReviewPanel(processB?.review, Boolean(processB), processB?.narrative)}</div>
      </section></details>`);
    tech.innerHTML = sections.join("");
    return;
  }

  // 单侧：原始请求/响应
  sections.push(`<details class="tech-section"><summary>智能体原始请求与响应</summary>${agentRequestResponseBlock("", raw, result.completion_status)}</details>`);

  const rechecks = detail.sql_rechecks || [];
  const usableRechecks = rechecks.filter(item => !item.error && ((item.columns || []).length || (item.rows || []).length));
  const supplemental = usableRechecks.length > 0;
  const sql = usableRechecks[usableRechecks.length - 1] || detail.sql_snapshot || rechecks[rechecks.length - 1] || {};
  const queryParams = Object.fromEntries(Object.entries(sql.params || alignment.sql_params || alignment.requested_params || {}).filter(([key]) => !key.startsWith("__text_")));
  const sqlNotice = supplemental ? `事后补查参考结果 · ${localTime(sql.finished_at)}（北京时间） · 不修改原评分` : alignment.query_purpose === "requested_context_reference" ? "按原请求期间查询，尚未与回答期间对齐，不参与评分" : "";

  // 单侧 SQL：只读补查
  if (!isReport && !isReference) {
    const parameterInputs = Object.entries(queryParams).map(([key, value]) => `<label><span>${escapeHtml(key)}</span><input class="sql-param-input" data-param-key="${escapeHtml(key)}" data-param-type="${typeof value}" value="${escapeHtml(value)}" autocomplete="off"></label>`).join("");
    const original = detail.sql_snapshot;
    const sameBindings = original?.params && sql.params &&
      Object.keys(original.params).length === Object.keys(sql.params).length &&
      Object.entries(sql.params).every(([key, value]) => original.params[key] === value);
    const recheckSql = sql.executed_sql || (sameBindings && original.executed_sql) ||
      sql.sql_template || (detail.contract || {}).sql_template || "";
    sections.push(`<details class="tech-section" open><summary>SQL 语句与只读补查</summary>
      <h3>查询摘要</h3>${querySummaryHtml(sql, supplemental)}
      ${sqlNotice ? `<p>${escapeHtml(sqlNotice)}</p>` : ""}${renderSqlPanel(sql, detail.contract || {})}
      <section class="sql-recheck-section"><h3>只读补查</h3><p class="kicker">可修改绑定参数；SQL 模板保持只读。补查结果不覆盖原快照和评分。</p>
      <div class="sql-param-editor">${parameterInputs || "<span class='kicker'>当前 SQL 无绑定参数</span>"}</div>
      <textarea id="sql-recheck-query" class="sql-query-textbox" rows="9" readonly aria-label="完整 SQL 查询" spellcheck="false">${escapeHtml(recheckSql || "暂无可查询 SQL")}</textarea>
      <button id="sql-recheck-submit" class="btn" ${recheckSql ? "" : "disabled"}>查询 SQL</button><p id="sql-recheck-status" role="status"></p>
      </section><h3>补查记录 · ${rechecks.length}</h3>
      ${rechecks.slice().reverse().map(s => `<details class="recheck-record"><summary>${escapeHtml(localTime(s.finished_at))}（北京时间） · ${s.error ? "失败" : `${s.row_count} 行`} · ${duration(s.latency_ms)}</summary><p>${escapeHtml(s.note)}</p>${infoRows(Object.entries(s.params || {}))}${sqlTable(s)}</details>`).join("")}
    </details>`);
  }

  // 执行记录 + 程序复核
  const process = detail.process || null;
  const review = process ? process.review : null;
  sections.push(`<details class="tech-section"><summary>执行日志与时间轴</summary>
    <section class="proc-part">
      <h3 class="proc-part-title">一、智能体执行</h3>
      <div class="proc-block"><h4>1. 智能体运行概览</h4>${agentOverview(result, result.agent_timings || {}, process)}</div>
      <div class="proc-block"><h4>2. 执行时间轴</h4>${process ? processTimeline(process) : legacyEvents(resp)}${performanceTrace(process?.performance)}</div>
      <div class="proc-block"><h4>3. 执行结果</h4>${executionResult(result, resp, logs)}</div>
      <div class="proc-block"><h4>4. 过程评测</h4>${processReviewPanel(review, Boolean(process), process && process.narrative)}</div>
    </section>
    ${isReport || isReference ? "" : `<section class="proc-part">
      <h3 class="proc-part-title">二、SQL 查询与核验</h3>
      <div class="log-columns">
        <section><h3>SQL 查询</h3>${infoRows([["查询状态", sql.error ? "失败" : sql.columns ? "完成" : "未执行"], ["查询耗时", sql.columns ? duration(sql.latency_ms) : "未记录"], ["结果行数", (sql.rows || []).length], ["补查次数", rechecks.length], ["查询错误", errorText(sql.error)]])}
        ${(alignment.sql_attempts || []).length ? `<details><summary>时间回退记录</summary><pre>${escapeHtml(JSON.stringify(alignment.sql_attempts, null, 2))}</pre></details>` : ""}
        </section>
        <section><h3>程序复核</h3>${reconciliationRows(alignment.reconciliation)}</section>
      </div>
    </section>`}
  </details>`);
  tech.innerHTML = sections.join("");

  // 绑定只读补查
  const submit = document.getElementById("sql-recheck-submit");
  if (submit) {
    submit.onclick = async () => {
      const button = document.getElementById("sql-recheck-submit");
      const status = document.getElementById("sql-recheck-status");
      button.disabled = true;
      try {
        const params = {};
        document.querySelectorAll("#tab-tech .sql-param-input").forEach(input => {
          const rawValue = input.value.trim();
          if (input.dataset.paramType === "number") {
            const value = Number(rawValue);
            if (!rawValue || !Number.isFinite(value)) throw new Error(`参数 ${input.dataset.paramKey} 必须是有效数值`);
            params[input.dataset.paramKey] = value;
          } else {
            params[input.dataset.paramKey] = rawValue;
          }
        });
        status.textContent = "数据库查询中";
        const runId = pathRunId();
        const caseId = pathCaseId();
        const snapshot = await (await import("../api.js")).postSqlRecheck(runId, caseId, params);
        status.textContent = snapshot.error ? `查询失败：${snapshot.error}` : `已补查 ${snapshot.row_count} 行，耗时 ${snapshot.latency_ms} ms`;
        if (snapshot.executed_sql) document.getElementById("sql-recheck-query").value = snapshot.executed_sql;
        status.insertAdjacentHTML("afterend", `<div><pre>${escapeHtml(JSON.stringify(snapshot.params))}</pre>${sqlTable(snapshot)}</div>`);
      } catch (error) { status.textContent = error.message; }
      finally { button.disabled = false; }
    };
  }
}

function bindTabs() {
  document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    const panel = document.getElementById("tab-" + btn.dataset.tab);
    if (panel) panel.classList.add("active");
  }));
}

export async function initCase() {
  const runId = pathRunId();
  const caseId = pathCaseId();
  const back = document.getElementById("back");
  if (back) back.href = "/runs/" + encodeURIComponent(runId);
  const detail = await getCase(runId, caseId);
  const result = detail.result || {};
  const judgment = detail.judgment || {};
  const isDual = detail.run_mode === "dual_agent" || Boolean(detail.dual_evaluation || detail.agent_b_answer);
  const isReport = !isDual && Boolean(detail.contract?.report_spec);
  const isReference = !isDual && (Boolean(detail.reference_bundle) || (String(result.reference_source || "") !== "sql" && Boolean(result.reference_source)));
  state.run = state.run || {};
  state.run.id = runId;
  state.run.isDual = isDual;
  state.run.isReport = isReport;
  state.run.isReference = isReference;

  let caseAnnotations = await loadCaseAnnotations(runId, caseId);

  paintHeader(detail, judgment, isDual, isReference, result);

  const agent = (detail.agent_answer || {}).text || "";
  const evidence = document.getElementById("evidence");
  const agentPaneEl = document.getElementById("agent-result").closest(".pane");
  const evidencePane = document.getElementById("sql-result");
  const evidencePaneEl = evidencePane.closest(".pane");

  if (isDual) {
    const agentAName = detail.agent_a_name || result.agent_name || "智能体 A";
    const agentBName = detail.agent_b_name || result.secondary_agent_name || "智能体 B";
    const agentB = (detail.agent_b_answer || {}).text || "";
    const rawA = (detail.agent_answer || {}).raw || {};
    const rawB = (detail.agent_b_answer || {}).raw || {};
    const respA = rawA.response || {};
    const respB = rawB.response || {};
    const timing = result.agent_timings || {};
    const timingB = detail.agent_b_timings || result.agent_b_timings || (detail.result_b || {}).agent_timings || {};
    const latencyA = timing.completed_ms ?? timing.transport_total_ms ?? result.agent_latency_ms;
    const latencyB = timingB.completed_ms ?? timingB.transport_total_ms ?? result.agent_b_latency_ms ?? (detail.result_b || {}).agent_latency_ms;
    const statusA = respA.completion_status || result.completion_status;
    const statusB = respB.completion_status || result.agent_b_completion_status || (detail.result_b || {}).completion_status;
    evidence.dataset.evaluation = "dual";
    agentPaneEl.classList.add("pane-a");
    evidencePaneEl.classList.add("pane-b");
    agentPaneEl.querySelector("header").innerHTML = dualPaneHeaderHtml(dualSideLabel(agentAName, "A"), judgment.agent_a_completed, statusA, latencyA);
    evidencePaneEl.querySelector("header").innerHTML = dualPaneHeaderHtml(dualSideLabel(agentBName, "B"), judgment.agent_b_completed, statusB, latencyB);
    document.getElementById("agent-result").innerHTML = agent ? mdTables(agent) : "<em>无回答</em>";
    evidencePane.innerHTML = agentB ? mdTables(agentB) : "<em>无回答</em>";
    paintEvidence(detail, judgment);
  } else {
    const rechecks = detail.sql_rechecks || [];
    const usableRechecks = rechecks.filter(item => !item.error && ((item.columns || []).length || (item.rows || []).length));
    const sql = usableRechecks[usableRechecks.length - 1] || detail.sql_snapshot || rechecks[rechecks.length - 1] || {};
    document.getElementById("agent-result").innerHTML = agent ? mdTables(agent) : "<em>无回答</em>";
    if (isReport) {
      const evaluation = detail.report_evaluation || {};
      evidence.dataset.evaluation = "report";
      if (!agent && evaluation.artifacts?.length) {
        evidence.dataset.fileOnly = "";
        agentPaneEl.hidden = true;
      }
      evidencePaneEl.querySelector("header strong").textContent = "报告证据";
      const files = (evaluation.artifacts || []).map(file =>
        `<li>${escapeHtml(file.name)} · ${file.content_observed ? "已采集正文" : "待人工打开文件核验"}</li>`).join("");
      const fileBody = detail.agent_answer?.raw?.response?.report_artifacts?.find(item => item.name === evaluation.body_file)?.content;
      evidencePane.innerHTML = `<p>期望期间 ${escapeHtml(evaluation.expected_period || "待核验")}</p>
        ${evaluation.expected_scope ? `<p>期望组织 ${escapeHtml(evaluation.expected_scope)}</p>` : ""}
        ${files ? `<ul>${files}</ul>` : "<p>本轮未观察到结构化文件记录。</p>"}
        ${fileBody ? `<details><summary>查看已采集的文件正文</summary><pre class="payload-code">${escapeHtml(fileBody)}</pre></details>` : ""}
        ${detail.report_workbench_url ? `<p><a href="${escapeHtml(detail.report_workbench_url)}" target="_blank" rel="noopener">在工作台核验产物</a></p>` : ""}
        ${evaluation.clarification ? `<h3>追问与补充</h3><p>${escapeHtml(evaluation.clarification.asked)}</p><p>${escapeHtml(evaluation.clarification.reply)}</p>` : ""}`;
      paintEvidence(detail, judgment);
    } else if (isReference) {
      evidence.dataset.evaluation = "reference";
      evidencePaneEl.querySelector("header strong").textContent = "数据接口基准";
      evidencePane.innerHTML = renderReferenceBundleHtml(detail);
      paintEvidence(detail, judgment);
    } else {
      evidencePane.innerHTML = sqlTable(sql, true);
      paintEvidence(detail, judgment);
    }
  }

  // 技术详情 Tab（独立 Tab，默认折叠/切换才看）
  paintTech(detail);
  bindTabs();

  // 上/下一题
  const prev = document.getElementById("prev");
  const next = document.getElementById("next");
  if (detail.prev_case_id) prev.href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(detail.prev_case_id)}`;
  else { prev.style.opacity = "0.4"; prev.setAttribute("aria-disabled", "true"); prev.removeAttribute("href"); }
  if (detail.next_case_id) next.href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(detail.next_case_id)}`;
  else { next.style.opacity = "0.4"; next.setAttribute("aria-disabled", "true"); next.removeAttribute("href"); }

  renderAnnotationPanel(runId, caseId, judgment, caseAnnotations, isDual);

  // 人工复核改判
  const saveVerdict = async (verdict) => {
    const chosen = verdict === judgment.auto_verdict ? null : verdict;
    try {
      const payload = await postVerdict(runId, caseId, { verdict: chosen });
      Object.assign(judgment, payload.judgment || {});
      paintHeader(detail, judgment, isDual, isReference, result);
      caseAnnotations = await loadCaseAnnotations(runId, caseId);
      renderAnnotationPanel(runId, caseId, judgment, caseAnnotations, isDual);
    } catch (error) {
      toast(error.message, { type: "error" });
    }
  };
  document.getElementById("case-review-group").addEventListener("click", event => {
    const opt = event.target.closest("[data-verdict]");
    if (!opt) return;
    const verdict = opt.dataset.verdict;
    saveVerdict(verdict === "__restore__" ? judgment.auto_verdict : verdict);
  });
}
