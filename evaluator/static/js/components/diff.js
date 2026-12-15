// 结果对比：LLM 七维核验差异、双智能体六维对比、参考基准差异（自动比对差异）。
import { escapeHtml, comparisonNumber, comparisonValue, localTime, compactDuration, duration, infoRows } from "../api.js";
import {
  verdictLabel, referenceStatusLabel, ruleCodeLabel, DIFF_SECTION_TITLE,
} from "../copy.js";

export const dimensionLabels = {
  period: "期间", scope: "范围", grain: "粒度", field_coverage: "字段",
  row_coverage: "行覆盖", numeric_accuracy: "数值", unit_caliber: "单位口径",
};
export const dualDimensionOrder = [
  "period", "scope", "caliber_unit", "numeric_consistency", "completeness", "clarity_actionability",
];
export const dualDimensionLabels = {
  period: "期间对齐",
  scope: "对象范围",
  caliber_unit: "口径与单位",
  numeric_consistency: "数值一致性",
  completeness: "回答完整性",
  clarity_actionability: "表达清晰度",
};
export const consistencyLabels = {
  CONSISTENT: "一致", PARTIALLY_CONSISTENT: "部分一致", PARTIAL: "部分一致",
  INCONSISTENT: "不一致", DIVERGENT: "分歧", UNKNOWN: "待确认", UNEVALUABLE: "无法评估",
};
export const dualIssueTypeLabels = {
  PERIOD_DIFF: "期间差异", PERIOD_MISMATCH: "期间差异", SCOPE_DIFF: "范围差异", SCOPE_MISMATCH: "范围差异",
  CALIBER_DIFF: "口径与单位差异", CALIBER_MISMATCH: "口径差异", UNIT_MISMATCH: "单位差异",
  NUMERIC_MISMATCH: "数值差异", NUMERIC_DIFF: "数值差异", VALUE_DIFF: "数值差异",
  COMPLETENESS_DIFF: "完整性差异", MISSING_INFO: "信息缺失", INTERPRETATION_DIFF: "解读与结论差异",
  CLARITY_DIFF: "表达清晰度差异", CONCLUSION_DIFF: "结论分歧", METHOD_DIFF: "分析方法差异",
  OTHER_DIFF: "其他差异", OTHER: "其他差异",
};
export const dimensionStatusLabels = { MATCH: "一致", PARTIAL: "部分", MISMATCH: "不一致", UNKNOWN: "未知", NA: "不适用" };
export const issueTypeLabels = {
  PERIOD_MISMATCH: "期间不一致", SCOPE_MISMATCH: "范围不一致", GRAIN_MISMATCH: "粒度不一致",
  MISSING_FIELD: "漏指标", MISSING_ROW: "漏行", WRONG_VALUE: "错值", UNIT_MISMATCH: "单位不一致",
  CALIBER_MISMATCH: "口径不一致", CONTRADICTORY_TEXT: "回答自相矛盾", INSUFFICIENT_EVIDENCE: "证据不足",
  LLM_CALL_FAILED: "评估调用失败", LLM_RESPONSE_INVALID: "评估返回非法", LLM_INPUT_TOO_LARGE: "证据超出上限",
  LLM_OUTPUT_TRUNCATED: "评估输出截断", REFERENCE_FETCH_FAILED: "基准取数失败", AGENT_FAIL: "智能体回答未完成",
  FOLLOWUP_UNSUPPORTED: "不支持同一会话追问",
  NOT_SENT_SESSION_BLOCKED: "会话阻塞未发送", CONFLICT_UNDECLARED: "口径冲突未并列",
  FABRICATED_DATA: "编造或冒充数据", MISSING_DISCLOSURE: "缺少必要披露",
  ZERO_VS_MISSING_CONFUSED: "真实零值与缺数混淆", CLOSURE_NOT_VERIFIED: "分组加和不闭合",
  EVIDENCE_AMBIGUOUS: "关键证据歧义", MINOR_OMISSION: "次要漏项",
  REPORT_REQUIREMENTS_FAILED: "报告要求未满足", REPORT_EVIDENCE_INSUFFICIENT: "报告证据不足",
  REPORT_SOURCE_UNAVAILABLE: "前置专项结果不可用", REPORT_REQUEST_FAILED: "报告请求未完成",
  NO_LLM_EVALUATION: "尚无评估",
};
export const necessityLabels = {
  ACCEPTABLE_SUPPLEMENT: "合理补充", EQUIVALENT_REPRESENTATION: "等价表述",
  MINOR_OMISSION: "次要漏项", CRITICAL_OMISSION: "关键漏项",
  CALIBER_OR_VALUE_ERROR: "数值/口径错误", CONFLICT_UNDECLARED: "口径冲突未并列",
  FABRICATED_DATA: "编造/冒充数据", EVIDENCE_AMBIGUOUS: "证据歧义",
};
export const impactLabels = { NONE: "不影响", WARNING: "提示/部分", ERROR: "判定失败" };
export const caliberStateLabels = { confirmed: "口径已确认", pending_confirmation: "口径待确认", source_blocked: "数据源异常" };
export const alignmentStatusLabels = {
  HIT: "命中", DEVIATED: "偏差", MISSING_IN_AGENT: "缺失",
  EXTRA_IN_AGENT: "多出项", AMBIGUOUS: "待确认", INFO: "提示",
};

export function consistencyLabel(status) {
  return consistencyLabels[status] || status || "—";
}

export function differenceDimension(type) {
  return {
    PERIOD_MISMATCH: "period", SCOPE_MISMATCH: "scope", GRAIN_MISMATCH: "grain",
    MISSING_FIELD: "field_coverage", MISSING_ROW: "row_coverage", WRONG_VALUE: "numeric_accuracy",
    UNIT_MISMATCH: "unit_caliber", CALIBER_MISMATCH: "unit_caliber",
  }[type] || "other";
}

export function comparisonDelta(item) {
  const agent = typeof item.normalized_agent_value === "number" ? comparisonNumber(item.normalized_agent_value) : null;
  const sql = typeof item.normalized_sql_value === "number" ? comparisonNumber(item.normalized_sql_value) : null;
  if (item.type !== "WRONG_VALUE" || agent === null || sql === null) return { delta: null, ratio: null };
  const delta = agent - sql;
  return { delta: Number.isFinite(delta) ? delta : null, ratio: sql === 0 || !Number.isFinite(delta / Math.abs(sql)) ? null : delta / Math.abs(sql) };
}

export function displayReferenceValue(table, column, raw) {
  if (table?.row_key?.includes(column)) return String(raw ?? "—");
  const value = comparisonNumber(raw);
  return comparisonValue(table?.field_scales?.[column] === "ratio01" && value !== null ? value * 100 : raw);
}

/* ===== 数据接口基准：基准证据 + 自动比对差异 ===== */

export function renderReferenceBundleHtml(detail) {
  const bundle = detail.reference_bundle || {};
  const alignment = detail.alignment_summary || {};
  if (!bundle.tables && !bundle.error) return '<p class="kicker">未记录数据接口基准。</p>';
  const notes = [];
  if (bundle.error) notes.push(`<p class="notice">取数失败：${escapeHtml(bundle.error)}</p>`);
  if (bundle.unavailable_reason) notes.push(`<p class="notice">数据源异常：${escapeHtml(bundle.unavailable_reason)}</p>`);
  if ((bundle.missing_entities || []).length) notes.push(`<p class="notice">缺少主体：${escapeHtml(bundle.missing_entities.join("、"))}</p>`);
  const tables = (bundle.tables || []).map(refTable => {
    const rows = refTable.rows || [];
    const columns = refTable.columns || [...new Set(rows.flatMap(row => Object.keys(row)))];
    const units = refTable.units || {};
    const head = `<thead><tr>${columns.map(column => `<th>${escapeHtml(column + (units[column] ? `（${units[column]}）` : ""))}</th>`).join("")}</tr></thead>`;
    const body = `<tbody>${rows.map(row => `<tr>${columns.map(column => `<td>${escapeHtml(displayReferenceValue(refTable, column, row[column]))}</td>`).join("")}</tr>`).join("")}</tbody>`;
    return `<h4>${escapeHtml(refTable.label || refTable.name || "基准表")}</h4><div class="llm-table-scroll"><table>${head}${body}</table></div>`;
  }).join("");
  const alignedRows = (alignment.items || []).filter(item => item.status !== "HIT").map(item =>
    `<tr><td>${escapeHtml(alignmentStatusLabels[item.status] || item.status)}</td><td>${escapeHtml(item.table || "")}</td><td>${escapeHtml(item.key || "")}</td><td>${escapeHtml(item.field || "")}</td><td>${escapeHtml(displayReferenceValue(bundle.tables?.find(t => t.name === item.table), item.field, item.reference_value))}</td><td>${escapeHtml(comparisonValue(item.agent_value))}</td><td>${escapeHtml((item.answer_span || item.reason || "").slice(0, 200))}</td></tr>`
  ).join("");
  return `${notes.join("")}
    <p class="kicker">来源 ${escapeHtml(bundle.source_type || "")} · 参考集 ${escapeHtml(bundle.reference_set_id || "未记录")} · 状态 ${escapeHtml(referenceStatusLabel(bundle.status))} · 口径 ${escapeHtml(caliberStateLabels[bundle.caliber_state] || bundle.caliber_state || "")} · 耗时 ${escapeHtml(duration(bundle.latency_ms))}</p>
    ${tables}
    <h4>${DIFF_SECTION_TITLE}</h4>
    ${alignedRows ? `<div class="llm-table-scroll"><table><thead><tr><th>状态</th><th>表</th><th>行键</th><th>字段</th><th>基准值</th><th>智能体值</th><th>证据</th></tr></thead><tbody>${alignedRows}</tbody></table></div>` : `<p class="kicker">${DIFF_SECTION_TITLE}未发现差异。</p>`}`;
}

export function renderHybridJudgments(detail) {
  const artifact = detail.hybrid_evaluation || {};
  const data = artifact.evaluation || {};
  if (!data.schema_version) return "";
  const rows = (data.table_diff_judgments || []).map(item =>
    `<tr><td>${escapeHtml(item.item_id || "")}</td><td>${escapeHtml(item.item_label || item.category || "")}</td><td><span class="necessity-tag necessity-${escapeHtml(item.necessity || "")}">${escapeHtml(necessityLabels[item.necessity] || item.necessity || "")}</span></td><td>${escapeHtml(impactLabels[item.impact] || item.impact || "")}</td><td>${escapeHtml(item.reason || "")}</td></tr>`
  ).join("");
  const ruleIds = (data.rule_ids || []).join("、") || "—";
  const rulePlain = (data.rule_ids || []).map(code => ruleCodeLabel(code) || code).join("、") || "—";
  return `<section class="llm-overall">
    <div class="llm-verdict-line"><span class="result-tag ${escapeHtml(data.overall_verdict || "")}">${escapeHtml(verdictLabel(data.overall_verdict))}</span><strong>${escapeHtml(displayGradeLabel(data.display_grade))}</strong></div>
    <p class="llm-summary">${escapeHtml(data.plain_explanation || data.summary || "")}</p>
    <p class="llm-meta">模型原判 ${escapeHtml(verdictLabel(data.original_verdict || data.overall_verdict))} · 程序改判 ${escapeHtml(data.override_reason || "无")} · 规则 ${escapeHtml(rulePlain)}<span class="rule-code">（技术码：${escapeHtml(ruleIds)}）</span></p>
  </section>
  ${rows ? `<section class="hybrid-judgments"><h4>差异必要性判断</h4><div class="llm-table-scroll"><table><thead><tr><th>条目 ID</th><th>差异项</th><th>必要性</th><th>影响</th><th>理由</th></tr></thead><tbody>${rows}</tbody></table></div></section>` : ""}`;
}

function displayGradeLabel(grade) {
  return {
    PASS_EXACT: "精确通过", PASS_WITH_SUPPLEMENT: "补充通过", PARTIAL_ACCEPTABLE: "可接受的部分作答",
    FAIL_VALUE_OR_CALIBER: "数值/口径失败", FAIL_CONFLICT_OR_MISSING: "冲突或缺失失败",
    FAIL_HALLUCINATION: "编造数据失败", NEEDS_REVIEW: "待人工复核",
  }[grade] || grade || "—";
}

/* ===== LLM 七维核验差异 ===== */

export function renderLlmDiff(evaluation, judgment) {
  const artifact = evaluation || {};
  const data = artifact.evaluation || null;
  if (!data) return '<div class="llm-empty"><strong>尚无评估结果</strong><p>评估完成后，将显示总体结论、七个检查维度和差异明细。</p></div>';
  const verdict = (judgment || {}).final_verdict || data.overall_verdict;
  const overridden = (judgment || {}).manual_verdict && judgment.manual_verdict !== judgment.auto_verdict;
  const confidence = data.confidence;
  const dimensions = data.dimensions || {};
  const items = data.differences || [];
  const counts = Object.keys(dimensionLabels).reduce((result, key) => {
    const status = dimensions[key]?.status || "UNKNOWN";
    result[status] = (result[status] || 0) + 1;
    return result;
  }, {});
  const checks = [`${counts.MATCH || 0} / 7 个维度一致`, counts.MISMATCH ? `${counts.MISMATCH} 个不一致` : "",
    counts.PARTIAL ? `${counts.PARTIAL} 个部分一致` : "", counts.UNKNOWN ? `${counts.UNKNOWN} 个待确认` : "",
    counts.NA ? `${counts.NA} 个不适用` : ""].filter(Boolean).join(" · ");
  const dimensionRows = Object.entries(dimensionLabels).map(([key, label]) => {
    const dimension = dimensions[key] || {};
    const status = dimension.status || "UNKNOWN";
    const count = items.filter(item => differenceDimension(item.type) === key).length;
    return `<button type="button" class="llm-dim-cell llm-dim status-${escapeHtml(status)}" data-diff-dimension="${key}" data-status="${escapeHtml(status)}" data-reason="${escapeHtml(dimension.reason || "未记录核验说明")}" aria-pressed="false"><span class="llm-dim-name">${escapeHtml(label)}</span><span class="llm-dim-status ${escapeHtml(status)}">${escapeHtml(dimensionStatusLabels[status] || status)}</span>${count ? `<span class="llm-dim-badge">${count} 项差异</span>` : ""}</button>`;
  }).join("");
  const differences = items.map(item => {
    const coordinate = Object.entries(item.coordinate || {}).map(([key, value]) => `${key}：${value}`).join(" · ") || "—";
    const { delta, ratio } = comparisonDelta(item);
    const signed = value => value === null ? "—" : `${value > 0 ? "+" : ""}${comparisonValue(value)}`;
    const evidence = item.evidence && item.evidence !== item.explanation ? `<details class="llm-evidence"><summary>查看证据</summary><p>${escapeHtml(item.evidence)}</p></details>` : "";
    const numberClass = value => (typeof value === "number" ? "llm-number" : "");
    return `<tr data-dimension="${differenceDimension(item.type)}" data-ratio="${ratio === null ? "" : Math.abs(ratio)}"><td><span class="llm-issue ${item.severity === "ERROR" ? "error" : "warning"}">${escapeHtml(issueTypeLabels[item.type] || item.type)}</span><small>${item.severity === "ERROR" ? "错误" : "需复核"}</small></td><td>${escapeHtml(coordinate)}</td><td>${escapeHtml(item.field || "—")}</td><td class="${numberClass(item.agent_value)}">${escapeHtml(comparisonValue(item.agent_value))}</td><td class="${numberClass(item.sql_value)}">${escapeHtml(comparisonValue(item.sql_value))}</td><td class="llm-number">${escapeHtml(signed(delta))}</td><td class="llm-number">${ratio === null ? "—" : `${ratio > 0 ? "+" : ""}${(ratio * 100).toFixed(1)}%`}</td><td>${escapeHtml(item.explanation || (item.evidence ? "见核验证据" : "未记录说明"))}${evidence}</td></tr>`;
  }).join("");
  const meta = [artifact.model, artifact.prompt_version, localTime(artifact.created_at), artifact.latency_ms ? compactDuration(artifact.latency_ms) : ""].filter(Boolean).join(" · ");
  return `<section class="llm-overall"><div class="llm-verdict-line">
      <span class="result-tag ${verdict}">${verdictLabel(verdict)}</span>
      ${overridden ? '<span class="verdict-stamp">已改判</span>' : ""}
      <span class="llm-confidence" title="评估模型返回的判断置信度，不代表核验合格率">模型判断置信度 ${confidence === null || confidence === undefined ? "—" : Math.round(Number(confidence) * 100) + "%"}</span></div>
      <p class="llm-check-count">${checks} · ${items.length} 项差异</p>
      <p class="llm-summary">${escapeHtml(data.summary || "无结论说明")}</p>
      ${overridden ? `<p class="llm-meta">已人工复核改判结论；以下维度和差异保留自动评估记录。</p>` : ""}
    </section>
    <h3 class="llm-section-title">检查维度</h3><div class="llm-dim-strip">${dimensionRows}</div>
    <p class="llm-dim-note llm-dim-reason" data-dim-note hidden></p>
    <section class="llm-detail-section"><div class="llm-detail-heading"><h3 class="llm-section-title">差异明细 <span data-diff-count>${items.length} 项</span></h3><button type="button" class="btn ghost" data-diff-reset>查看全部</button><label>排序 <select data-diff-sort><option value="original">原始顺序</option><option value="ratio">差异率从高到低</option></select></label></div>
    <p class="llm-detail-note" data-diff-note>差值 = 标准化回答值 − 标准化基准值；差异率 = 差值 / 基准值绝对值。未完成标准化或基准为零时，相关结果显示“—”。</p>
    ${differences.length
      ? `<div class="llm-table-scroll" tabindex="0" role="region" aria-label="差异明细，可横向滚动"><table class="llm-differences"><thead><tr><th>问题类型</th><th>数据位置</th><th>指标 / 字段</th><th>回答值</th><th>基准值</th><th>标准化差值</th><th>差异率</th><th>说明 / 证据</th></tr></thead><tbody>${differences}</tbody></table></div>`
      : ""}
    <p class="llm-empty" data-diff-empty ${items.length ? "hidden" : ""}>${verdict === "QUALIFIED" ? "本次评估未发现差异。" : "未记录差异明细，请结合总体结论与维度说明判断。"}</p></section>
    <p class="llm-meta">${escapeHtml(meta || "评估元信息未记录")}</p>`;
}

export function bindLlmDiff(panel) {
  const rows = [...panel.querySelectorAll(".llm-differences tbody tr")];
  const cells = [...panel.querySelectorAll("[data-diff-dimension]")];
  const diffNote = panel.querySelector("[data-diff-note]");
  const dimNote = panel.querySelector("[data-dim-note]");
  const tableWrap = panel.querySelector(".llm-detail-section .llm-table-scroll");
  const countLabel = panel.querySelector("[data-diff-count]");
  if (!diffNote) return;
  if (tableWrap && rows.length === 0) tableWrap.hidden = true;
  if (rows.length === 0) diffNote.hidden = true;
  const filter = key => {
    cells.forEach(cell => cell.setAttribute("aria-pressed", String(cell.dataset.diffDimension === key)));
    rows.forEach(row => { row.hidden = Boolean(key) && row.dataset.dimension !== key; });
    const visible = rows.filter(row => !row.hidden).length;
    const activeCell = key ? cells.find(item => item.dataset.diffDimension === key) : null;
    const status = activeCell ? activeCell.dataset.status : "";
    countLabel.textContent = key
      ? (visible ? `${visible} 项 / 全部 ${rows.length} 项` : `无逐项差异（全部 ${rows.length} 项）`)
      : `${visible} 项`;
    if (dimNote) {
      dimNote.hidden = !activeCell;
      dimNote.textContent = activeCell ? `${dimensionLabels[key]}：${activeCell.dataset.reason || "未记录核验说明"}` : "";
      dimNote.className = "llm-dim-note llm-dim-reason" + (activeCell ? ` status-${status}` : "");
    }
    if (tableWrap) tableWrap.hidden = visible === 0;
    diffNote.hidden = visible === 0;
    const empty = panel.querySelector("[data-diff-empty]");
    empty.hidden = visible > 0;
    if (visible > 0) return;
    if (!key || !activeCell) {
      empty.textContent = "未记录差异明细，请结合总体结论与维度说明判断。";
      return;
    }
    const flag = `<span class="llm-diff-flag ${escapeHtml(status)}">${escapeHtml(dimensionLabels[key])} · ${escapeHtml(dimensionStatusLabels[status] || status)}</span>`;
    empty.innerHTML = status === "MATCH"
      ? `${flag}该维度判定为一致，没有逐项差异。`
      : `${flag}评估未记录该维度的逐项差异，判定依据见上方核验说明。`;
  };
  cells.forEach(cell => cell.addEventListener("click", () => filter(cell.getAttribute("aria-pressed") === "true" ? "" : cell.dataset.diffDimension)));
  panel.querySelector("[data-diff-reset]").addEventListener("click", () => filter(""));
  const hashKey = (location.hash.match(/^#dim-(.+)$/) || [])[1];
  if (hashKey && cells.some(item => item.dataset.diffDimension === hashKey)) filter(hashKey);
  panel.querySelector("[data-diff-sort]").addEventListener("change", event => {
    const ordered = event.target.value === "ratio" ? [...rows].sort((a, b) => (b.dataset.ratio === "" ? -1 : Number(b.dataset.ratio)) - (a.dataset.ratio === "" ? -1 : Number(a.dataset.ratio))) : rows;
    ordered.forEach(row => row.parentNode.appendChild(row));
  });
}

/* ===== 双智能体六维对比差异 ===== */

export function dualDimAdvantage(dim) {
  const raw = String(dim?.winner || dim?.better || dim?.advantage || dim?.preferred || "").trim().toUpperCase();
  if (raw === "A" || raw === "A_WIN" || raw === "AGENT_A") return { code: "A", text: "A 占优" };
  if (raw === "B" || raw === "B_WIN" || raw === "AGENT_B") return { code: "B", text: "B 占优" };
  if (raw === "TIE" || raw === "EQUAL" || raw === "BOTH" || raw === "NONE" || raw === "DRAW") return { code: "TIE", text: "持平" };
  if (raw === "NEITHER" || raw === "BOTH_POOR") return { code: "NEITHER", text: "均欠佳" };
  return { code: "", text: "" };
}

export function dualDifferenceDimension(item) {
  if (item?.dimension && dualDimensionLabels[item.dimension]) return item.dimension;
  const type = String(item?.type || item?.category || "").toUpperCase();
  return {
    PERIOD_DIFF: "period", PERIOD_MISMATCH: "period", SCOPE_DIFF: "scope", SCOPE_MISMATCH: "scope",
    CALIBER_DIFF: "caliber_unit", CALIBER_MISMATCH: "caliber_unit", UNIT_MISMATCH: "caliber_unit",
    NUMERIC_MISMATCH: "numeric_consistency", NUMERIC_DIFF: "numeric_consistency", VALUE_DIFF: "numeric_consistency",
    WRONG_VALUE: "numeric_consistency", COMPLETENESS_DIFF: "completeness", MISSING_INFO: "completeness",
    MISSING_FIELD: "completeness", MISSING_ROW: "completeness",
    INTERPRETATION_DIFF: "clarity_actionability", CLARITY_DIFF: "clarity_actionability",
  }[type] || "other";
}

export function dualSeverityInfo(severity) {
  const raw = String(severity || "").toUpperCase();
  if (raw === "MAJOR") return { cls: "error", label: "重大" };
  if (raw === "MINOR") return { cls: "warning", label: "轻微" };
  if (raw === "HIGH" || raw === "ERROR" || raw === "CRITICAL") return { cls: "error", label: "高" };
  if (raw === "MEDIUM" || raw === "WARNING" || raw === "WARN") return { cls: "warning", label: "中" };
  if (raw === "LOW" || raw === "INFO") return { cls: "info", label: "低" };
  return { cls: "warning", label: raw || "—" };
}

export function dualSideLabel(name, side, verbose = true) {
  const clean = String(name || "").trim();
  const s = side === "B" ? "B" : "A";
  if (!clean) return `智能体 ${s}`;
  if (new RegExp(`[（(](?:智能体\\s*)?${s}[）)]$`, "i").test(clean)) return clean;
  return verbose ? `${clean}（智能体 ${s}）` : `${clean}（${s}）`;
}

export function renderDualDiff(dualEvaluation, judgment, agentAName, agentBName) {
  const artifact = dualEvaluation || {};
  const data = artifact.evaluation || null;
  const judge = judgment || {};
  if (!data) {
    const note = judge.summary ? `<p>${escapeHtml(judge.summary)}</p>` : "<p>双智能体对比评估完成后，将显示胜负结论、一致性判定、六维对比和差异明细。</p>";
    return `<div class="llm-empty"><strong>尚无双智能体对比结果</strong>${note}</div>`;
  }
  const verdict = judge.final_verdict || data.winner || "UNEVALUABLE";
  const consistency = judge.consistency || data.consistency || "UNKNOWN";
  const overridden = Boolean(judge.manual_verdict) && judge.manual_verdict !== judge.auto_verdict;
  const confidence = data.confidence;
  const dimensions = data.dimensions || judge.dimensions || {};
  const items = Array.isArray(data.differences) ? data.differences : [];
  const counts = dualDimensionOrder.reduce((acc, key) => {
    const status = dimensions[key]?.status || "UNKNOWN";
    acc[status] = (acc[status] || 0) + 1;
    return acc;
  }, {});
  const checks = [
    `${counts.MATCH || 0} / ${dualDimensionOrder.length} 个维度一致`,
    counts.PARTIAL ? `${counts.PARTIAL} 个部分一致` : "",
    counts.MISMATCH ? `${counts.MISMATCH} 个不一致` : "",
    counts.UNKNOWN ? `${counts.UNKNOWN} 个待确认` : "",
    counts.NA ? `${counts.NA} 个不适用` : "",
  ].filter(Boolean).join(" · ");

  const dimensionCells = dualDimensionOrder.map(key => {
    const dim = dimensions[key] || {};
    const status = dim.status || "UNKNOWN";
    const adv = dualDimAdvantage(dim);
    const count = items.filter(item => dualDifferenceDimension(item) === key).length;
    return `<button type="button" class="llm-dim-cell status-${escapeHtml(status)}" data-dual-dim="${escapeHtml(key)}" data-status="${escapeHtml(status)}" data-adv="${escapeHtml(adv.text)}" data-reason="${escapeHtml(dim.reason || "未记录对比说明")}" aria-pressed="false">
      <span class="llm-dim-name">${escapeHtml(dualDimensionLabels[key] || key)}</span>
      <span class="llm-dim-status ${escapeHtml(status)}">${escapeHtml(dimensionStatusLabels[status] || status)}</span>
      ${adv.text ? `<span class="dual-dim-adv adv-${escapeHtml(adv.code)}">${escapeHtml(adv.text)}</span>` : ""}
      ${count ? `<span class="llm-dim-badge">${count} 项差异</span>` : ""}
    </button>`;
  }).join("");

  const diffRows = items.map(item => {
    const dimKey = dualDifferenceDimension(item);
    const rawType = String(item.type || item.category || "OTHER");
    const typeLabel = dualIssueTypeLabels[rawType] || issueTypeLabels[rawType] || rawType;
    const sev = dualSeverityInfo(item.severity);
    const coord = item.coordinate && typeof item.coordinate === "object"
      ? Object.entries(item.coordinate).map(([k, v]) => `${k}：${v}`).join(" · ")
      : "";
    const aspectParts = [item.aspect || item.metric || item.field || "", coord].filter(Boolean);
    const aspectText = aspectParts.join(" · ") || "—";
    const valA = item.agent_a_value ?? item.a_value ?? item.value_a;
    const valB = item.agent_b_value ?? item.b_value ?? item.value_b;
    const explanation = item.explanation || item.detail || item.reason || "未记录说明";
    const evidence = item.evidence && item.evidence !== explanation
      ? `<details class="llm-evidence"><summary>查看证据</summary><p>${escapeHtml(item.evidence)}</p></details>`
      : "";
    return `<tr data-dual-dimension="${escapeHtml(dimKey)}">
      <td><span class="llm-issue ${escapeHtml(sev.cls)}">${escapeHtml(typeLabel)}</span></td>
      <td>${escapeHtml(sev.label)}</td>
      <td>${escapeHtml(aspectText)}</td>
      <td>${escapeHtml(comparisonValue(valA))}</td>
      <td>${escapeHtml(comparisonValue(valB))}</td>
      <td>${escapeHtml(explanation)}${evidence}</td>
    </tr>`;
  }).join("");

  const summaryA = data.agent_a_summary || judge.agent_a_summary || "";
  const summaryB = data.agent_b_summary || judge.agent_b_summary || "";
  const meta = [artifact.model, artifact.prompt_version, artifact.created_at ? localTime(artifact.created_at) : "", artifact.latency_ms ? compactDuration(artifact.latency_ms) : ""].filter(Boolean).join(" · ");

  return `<section class="llm-overall dual-overall verdict-${escapeHtml(verdict)}">
      <div class="llm-verdict-line">
        <span class="result-tag ${escapeHtml(verdict)}">${escapeHtml(verdictLabel(verdict))}</span>
        <span class="consistency-tag ${escapeHtml(consistency)}">一致性：${escapeHtml(consistencyLabel(consistency))}</span>
        ${overridden ? '<span class="verdict-stamp">已改判</span>' : ""}
        ${data.needs_human_review ? '<span class="dual-review-flag">建议人工复核</span>' : ""}
        <span class="llm-confidence" title="评估模型返回的判断置信度">模型判断置信度 ${confidence === null || confidence === undefined ? "—" : Math.round(Number(confidence) * 100) + "%"}</span>
      </div>
      <p class="llm-check-count">${escapeHtml(checks)} · ${items.length} 项差异</p>
      <p class="llm-summary">${escapeHtml(data.summary || judge.summary || "无总评说明")}</p>
      ${overridden ? `<p class="llm-meta">已人工复核改判结论；以下维度和差异保留自动对比记录。</p>` : ""}
      ${(summaryA || summaryB) ? `<div class="dual-agent-summaries">
        <div class="dual-summary-card"><strong>${escapeHtml(dualSideLabel(agentAName, "A"))}摘要</strong><p>${escapeHtml(summaryA || "无")}</p></div>
        <div class="dual-summary-card is-b"><strong>${escapeHtml(dualSideLabel(agentBName, "B"))}摘要</strong><p>${escapeHtml(summaryB || "无")}</p></div>
      </div>` : ""}
    </section>
    <h3 class="llm-section-title">六维对比</h3>
    <div class="llm-dim-strip dual-dim-strip">${dimensionCells}</div>
    <p class="llm-dim-note" data-dual-dim-note hidden></p>
    <section class="llm-detail-section">
      <div class="llm-detail-heading">
        <h3 class="llm-section-title">差异明细 <span data-dual-diff-count>${items.length} 项</span></h3>
        <button type="button" class="btn ghost" data-dual-diff-reset>查看全部</button>
      </div>
      ${diffRows
        ? `<div class="llm-table-scroll" tabindex="0" role="region" aria-label="双智能体差异明细，可横向滚动"><table class="llm-differences dual-differences"><thead><tr><th>差异类型</th><th>严重度</th><th>指标 / 方面</th><th>${escapeHtml(dualSideLabel(agentAName, "A", false))}</th><th>${escapeHtml(dualSideLabel(agentBName, "B", false))}</th><th>说明</th></tr></thead><tbody>${diffRows}</tbody></table></div>`
        : ""}
      <p class="llm-empty" data-dual-diff-empty ${items.length ? "hidden" : ""}>${consistency === "CONSISTENT" ? "双边回答高度一致，未发现明显差异。" : "未记录逐项差异明细，请结合总评与六维说明判断。"}</p>
    </section>
    <p class="llm-meta">${escapeHtml(meta || "评估元信息未记录")}</p>`;
}

export function bindDualDiff(panel) {
  const rows = [...panel.querySelectorAll(".dual-differences tbody tr")];
  const cells = [...panel.querySelectorAll("[data-dual-dim]")];
  const dimNote = panel.querySelector("[data-dual-dim-note]");
  const tableWrap = panel.querySelector(".llm-detail-section .llm-table-scroll");
  const countLabel = panel.querySelector("[data-dual-diff-count]");
  const empty = panel.querySelector("[data-dual-diff-empty]");
  if (!cells.length) return;
  if (tableWrap && rows.length === 0) tableWrap.hidden = true;
  const filter = key => {
    cells.forEach(cell => cell.setAttribute("aria-pressed", String(cell.dataset.dualDim === key)));
    rows.forEach(row => { row.hidden = Boolean(key) && row.dataset.dualDimension !== key; });
    const visible = rows.filter(row => !row.hidden).length;
    const activeCell = key ? cells.find(item => item.dataset.dualDim === key) : null;
    const status = activeCell ? activeCell.dataset.status : "";
    const adv = activeCell ? activeCell.dataset.adv : "";
    if (countLabel) {
      countLabel.textContent = key
        ? (visible ? `${visible} 项 / 全部 ${rows.length} 项` : `无逐项差异（全部 ${rows.length} 项）`)
        : `${visible} 项`;
    }
    if (dimNote) {
      dimNote.hidden = !activeCell;
      const head = activeCell ? `${dualDimensionLabels[key] || key}（${dimensionStatusLabels[status] || status}${adv ? ` · ${adv}` : ""}）` : "";
      dimNote.textContent = activeCell ? `${head}：${activeCell.dataset.reason || "未记录对比说明"}` : "";
      dimNote.className = "llm-dim-note" + (activeCell ? ` status-${status}` : "");
    }
    if (tableWrap) tableWrap.hidden = visible === 0;
    if (empty) {
      empty.hidden = visible > 0;
      if (visible === 0) {
        if (!key || !activeCell) {
          empty.textContent = "未记录逐项差异明细，请结合总评与六维说明判断。";
        } else {
          const flag = `<span class="llm-diff-flag ${escapeHtml(status)}">${escapeHtml(dualDimensionLabels[key] || key)} · ${escapeHtml(dimensionStatusLabels[status] || status)}</span>`;
          empty.innerHTML = status === "MATCH"
            ? `${flag}该维度双边判定为一致，没有逐项差异。`
            : `${flag}评估未记录该维度的逐项差异，判定依据见上方对比说明。`;
        }
      }
    }
  };
  cells.forEach(cell => cell.addEventListener("click", () => filter(cell.getAttribute("aria-pressed") === "true" ? "" : cell.dataset.dualDim)));
  const resetBtn = panel.querySelector("[data-dual-diff-reset]");
  if (resetBtn) resetBtn.addEventListener("click", () => filter(""));
}
