async function api(path, options) {
  const res = await fetch(path, Object.assign({ headers: { "Content-Type": "application/json" } }, options));
  if (!res.ok) {
    let detail;
    try { detail = (await res.json()).detail; } catch (e) {}
    const error = new Error(detail?.message || (detail && JSON.stringify(detail)) || res.statusText);
    error.code = detail?.code;
    throw error;
  }
  const type = res.headers.get("content-type") || "";
  if (type.includes("application/json")) return res.json();
  return res;
}

function pct(v) {
  if (v === null || v === undefined) return "—";
  return (Number(v) * 100).toFixed(1) + "%";
}

function duration(v) {
  return v === null || v === undefined ? "未记录" : (Number(v) / 1000).toFixed(2) + " 秒";
}

function compactDuration(ms) {
  const value = Number(ms);
  if (!Number.isFinite(value) || value <= 0) return "—";
  return (value / 1000).toFixed(value >= 10000 ? 1 : 2) + "秒";
}

function traceDuration(ms) {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "未记录";
  if (ms === 0) return "0秒";
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return compactDuration(ms);
  return `${Math.floor(tenths / 600)}分${((tenths % 600) / 10).toFixed(1)}秒`;
}

function metricValue(value, empty = "暂无可评估题") {
  return value === null || value === undefined ? empty : pct(value);
}

function localTime(value) {
  if (!value) return "未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", {timeZone: "Asia/Shanghai", hour12: false});
}

function inlineMarkdown(value) {
  return escapeHtml(value).replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
}

const dimensionLabels = {
  period: "期间", scope: "范围", grain: "粒度", field_coverage: "字段",
  row_coverage: "行覆盖", numeric_accuracy: "数值", unit_caliber: "单位口径"
};
const dualDimensionOrder = [
  "period", "scope", "caliber_unit", "numeric_consistency", "completeness", "clarity_actionability"
];
const dualDimensionLabels = {
  period: "期间对齐",
  scope: "对象范围",
  caliber_unit: "口径与单位",
  numeric_consistency: "数值一致性",
  completeness: "回答完整性",
  clarity_actionability: "表达清晰度"
};
const consistencyLabels = {
  CONSISTENT: "一致",
  PARTIALLY_CONSISTENT: "部分一致",
  PARTIAL: "部分一致",
  INCONSISTENT: "不一致",
  DIVERGENT: "分歧",
  UNKNOWN: "待确认",
  UNEVALUABLE: "无法评估"
};
const dualIssueTypeLabels = {
  PERIOD_DIFF: "期间差异",
  PERIOD_MISMATCH: "期间差异",
  SCOPE_DIFF: "范围差异",
  SCOPE_MISMATCH: "范围差异",
  CALIBER_DIFF: "口径与单位差异",
  CALIBER_MISMATCH: "口径差异",
  UNIT_MISMATCH: "单位差异",
  NUMERIC_MISMATCH: "数值差异",
  NUMERIC_DIFF: "数值差异",
  VALUE_DIFF: "数值差异",
  COMPLETENESS_DIFF: "完整性差异",
  MISSING_INFO: "信息缺失",
  INTERPRETATION_DIFF: "解读与结论差异",
  CLARITY_DIFF: "表达清晰度差异",
  CONCLUSION_DIFF: "结论分歧",
  METHOD_DIFF: "分析方法差异",
  OTHER_DIFF: "其他差异",
  OTHER: "其他差异"
};
const dimensionStatusLabels = {MATCH: "一致", PARTIAL: "部分", MISMATCH: "不一致", UNKNOWN: "未知", NA: "不适用"};
const issueTypeLabels = {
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
  NO_LLM_EVALUATION: "尚无评估"
};
const necessityLabels = {
  ACCEPTABLE_SUPPLEMENT: "合理补充",
  EQUIVALENT_REPRESENTATION: "等价表述",
  MINOR_OMISSION: "次要漏项",
  CRITICAL_OMISSION: "关键漏项",
  CALIBER_OR_VALUE_ERROR: "数值/口径错误",
  CONFLICT_UNDECLARED: "口径冲突未并列",
  FABRICATED_DATA: "编造/冒充数据",
  EVIDENCE_AMBIGUOUS: "证据歧义",
};
const impactLabels = { NONE: "不影响", WARNING: "提示/部分", ERROR: "判定失败" };
const caliberStateLabels = {
  confirmed: "口径已确认",
  pending_confirmation: "口径待确认",
  source_blocked: "源端阻塞",
};
const alignmentStatusLabels = {
  HIT: "命中",
  DEVIATED: "偏差",
  MISSING_IN_AGENT: "缺失",
  EXTRA_IN_AGENT: "多出项",
  AMBIGUOUS: "待确认",
  INFO: "提示",
};

function stamp(status) {
  const labels = {
    RUNNING: "运行中", PENDING: "等待中", COMPLETED: "已完成",
    FAILED: "运行失败", INTERRUPTED: "已中断"
  };
  return `<span class="stamp ${escapeHtml(status || "")}">${escapeHtml(labels[status] || status || "—")}</span>`;
}

function verdictLabel(status) {
  return {
    QUALIFIED: "合格",
    PARTIAL: "部分作答",
    UNQUALIFIED: "不合格",
    UNEVALUABLE: "无法评估",
    A_WIN: "智能体 A 胜",
    B_WIN: "智能体 B 胜",
    TIE_CONSISTENT: "一致平局",
    BOTH_POOR: "双差"
  }[status] || status || "无法评估";
}

function consistencyLabel(status) {
  return consistencyLabels[status] || status || "—";
}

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

function resultCell(c) {
  const verdict = c.final_verdict || "UNEVALUABLE";
  const overridden = Boolean(c.manual_verdict) && c.manual_verdict !== c.auto_verdict;
  const mark = overridden ? '<span class="verdict-stamp" aria-label="已平反">平反</span>' : "";
  return `<span class="result-cell">${mark}<span class="result-tag ${escapeHtml(verdict)}">${escapeHtml(verdictLabel(verdict))}</span></span>`;
}

function runIdFromPath() {
  const m = location.pathname.match(/\/runs\/([^/]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

function caseIdFromPath() {
  const m = location.pathname.match(/\/cases\/([^/]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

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

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function renderSqlPanel(sql, contract) {
  const template = sql.sql_template || (contract && contract.sql_template) || "";
  return `<div class="sql-layout"><section><h3>SQL 模板</h3><pre class="sql-code">${escapeHtml(template || "无")}</pre>
    </section>
    <section><h3>绑定参数</h3><pre>${escapeHtml(JSON.stringify(sql.params || {}, null, 2))}</pre></section></div>
    ${sql.error ? `<h3>查询错误</h3><pre>${escapeHtml(errorText(sql.error))}</pre>` : ""}`;
}

function infoRows(entries) {
  return `<dl class="info-rows">${entries.map(([key, value]) => `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(value ?? "未记录")}</dd></div>`).join("")}</dl>`;
}

// 程序按契约容差做的逐行比对。不可比时说明原因，由 LLM 语义判分兜底。
function reconciliationRows(recon) {
  if (!recon) return '<p class="empty">本条结果产生于程序复核上线前，重跑后可看到</p>';
  if (!recon.available) {
    const reason = {no_table: "回答里没有可解析的表格", no_sql_rows: "基准没有返回数据", no_measure_columns: "表头对不上契约指标", no_row_key: "契约缺少行键"}[recon.reason] || recon.reason;
    return `<p class="empty">未做逐行比对：${escapeHtml(reason || "不可比")}</p>`;
  }
  const pct = value => (value === null || value === undefined ? "—" : `${Math.round(value * 1000) / 10}%`);
  const counts = recon.counts || null;
  const rows = [
    ["行命中", `${recon.matched_rows ?? 0} / ${recon.sql_rows ?? 0}`],
    ["数值命中", `${recon.hit_values ?? 0} / ${recon.checked_values ?? 0}`],
    ["行命中率", pct(recon.row_hit_rate)],
    ["数值命中率", pct(recon.value_hit_rate)],
  ];
  // v2 语义：coverage 是基准值被正确给出的比例，value_recall 只看已定位部分。
  if (recon.coverage !== undefined && recon.coverage !== null) {
    rows.push(["基准值覆盖率", pct(recon.coverage)]);
    rows.push(["已定位正确率", pct(recon.value_recall)]);
    rows.push(["未定位项", `${counts?.absent ?? 0} 个（不算答错）`]);
  }
  rows.push(["缺失行", (recon.missing_rows || []).join("、") || "无"]);
  rows.push(["多出行", (recon.extra_rows || []).join("、") || "无"]);
  return infoRows(rows);
}

// psycopg/pg8000 的错误是字典（M 是消息），直接 escapeHtml 只会得到 [object Object]。
function errorText(value) {
  if (!value || typeof value !== "object") return value;
  return value.M || value.message || JSON.stringify(value);
}

function formatSqlValue(value) {
  if (value === null || value === undefined || value === "") return "";
  const text = String(value).trim();
  if (!/^-?\d+(\.\d+)?([eE][-+]?\d+)?$/.test(text)) return text;
  const number = Number(text);
  if (!Number.isFinite(number)) return text;
  const rounded = Math.round(number);
  if (Math.abs(number - rounded) < 1e-9) {
    if (rounded >= 200001 && rounded <= 209912 && rounded % 100 >= 1 && rounded % 100 <= 12) return String(rounded);
    if (Math.abs(rounded) >= 1) return String(rounded);
    return (0).toFixed(4);
  }
  return number.toFixed(4);
}

function sqlTable(snapshot, resultsOnly = false) {
  if (snapshot && snapshot.error) return resultsOnly ? `<em>SQL 查询失败：${escapeHtml(snapshot.error)}</em>` : `<p>SQL 查询失败</p><pre>${escapeHtml(snapshot.error)}</pre>`;
  const rows = (snapshot && snapshot.rows) || [];
  const cols = (snapshot && snapshot.columns) || (rows[0] ? Object.keys(rows[0]) : []);
  if (!cols.length) return resultsOnly ? "<em>无可用结果</em>" : "<em>未执行 SQL，尚无查询快照</em>";
  const pageSize = resultsOnly ? rows.length : 50;
  const shown = rows.slice(0, pageSize);
  let table;
  if (shown.length <= 1) {
    const row = shown[0] || {};
    const body = cols.map(c => `<tr><th>${escapeHtml(c)}</th><td>${escapeHtml(formatSqlValue(row[c]))}</td></tr>`).join("");
    table = `<table class="sql-result-table"><thead><tr><th>指标</th><th>数值</th></tr></thead><tbody>${body}</tbody></table>`;
  } else {
    const head = "<tr>" + cols.map(c => `<th>${escapeHtml(c)}</th>`).join("") + "</tr>";
    const body = shown.map(r => "<tr>" + cols.map(c => `<td>${escapeHtml(formatSqlValue(r[c]))}</td>`).join("") + "</tr>").join("");
    table = `<table class="sql-result-table">${head}${body}</table>`;
  }
  if (resultsOnly) return table;
  const more = rows.length > pageSize ? `<p>仅显示前 ${pageSize} 行，共 ${rows.length} 行。</p>` : "";
  return `<div class="kicker">耗时 ${snapshot.latency_ms || 0} ms · ${rows.length} 行${snapshot.truncated ? "（截断）" : ""}</div>${table}${more}`;
}

function comparisonNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const text = String(value).trim();
  if (!/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(text)) return null;
  const number = Number(text.replace(/,/g, ""));
  return Number.isFinite(number) ? number : null;
}

function comparisonValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") {
    if (Array.isArray(value)) return value.map(item => comparisonValue(item)).join(" / ");
    if ("column" in value && "sample" in value) {
      return value.sample ? `${value.column}（示例：${value.sample}）` : String(value.column);
    }
    try { return JSON.stringify(value); } catch { return String(value); }
  }
  const number = comparisonNumber(value);
  return number === null ? String(value) : number.toLocaleString("zh-CN", {maximumFractionDigits: 12});
}

function differenceDimension(type) {
  return {PERIOD_MISMATCH: "period", SCOPE_MISMATCH: "scope", GRAIN_MISMATCH: "grain",
    MISSING_FIELD: "field_coverage", MISSING_ROW: "row_coverage", WRONG_VALUE: "numeric_accuracy",
    UNIT_MISMATCH: "unit_caliber", CALIBER_MISMATCH: "unit_caliber"}[type] || "other";
}

function comparisonDelta(item) {
  const agent = typeof item.normalized_agent_value === "number" ? comparisonNumber(item.normalized_agent_value) : null;
  const sql = typeof item.normalized_sql_value === "number" ? comparisonNumber(item.normalized_sql_value) : null;
  if (item.type !== "WRONG_VALUE" || agent === null || sql === null) return {delta: null, ratio: null};
  const delta = agent - sql;
  return {delta: Number.isFinite(delta) ? delta : null, ratio: sql === 0 || !Number.isFinite(delta / Math.abs(sql)) ? null : delta / Math.abs(sql)};
}

function displayReferenceValue(table, column, raw) {
  if (table?.row_key?.includes(column)) return String(raw ?? "—");
  const value = comparisonNumber(raw);
  return comparisonValue(table?.field_scales?.[column] === "ratio01" && value !== null ? value * 100 : raw);
}

function renderReferenceBundleHtml(detail) {
  const bundle = detail.reference_bundle || {};
  const alignment = detail.alignment_summary || {};
  if (!bundle.tables && !bundle.error) return '<p class="kicker">未记录数据接口基准。</p>';
  const notes = [];
  if (bundle.error) notes.push(`<p class="notice">取数失败：${escapeHtml(bundle.error)}</p>`);
  if (bundle.unavailable_reason) notes.push(`<p class="notice">源端阻塞：${escapeHtml(bundle.unavailable_reason)}</p>`);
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
    <h4>阶段 A 确定性差异</h4>
    ${alignedRows ? `<div class="llm-table-scroll"><table><thead><tr><th>状态</th><th>表</th><th>行键</th><th>字段</th><th>基准值</th><th>智能体值</th><th>证据</th></tr></thead><tbody>${alignedRows}</tbody></table></div>` : '<p class="kicker">阶段 A 未发现确定性差异。</p>'}`;
}

function renderHybridJudgments(detail) {
  const artifact = detail.hybrid_evaluation || {};
  const data = artifact.evaluation || {};
  if (!data.schema_version) return "";
  const grade = data.display_grade || "—";
  const rows = (data.table_diff_judgments || []).map(item =>
    `<tr><td>${escapeHtml(item.item_id || "")}</td><td>${escapeHtml(item.item_label || item.category || "")}</td><td><span class="necessity-tag necessity-${escapeHtml(item.necessity || "")}">${escapeHtml(necessityLabels[item.necessity] || item.necessity || "")}</span></td><td>${escapeHtml(impactLabels[item.impact] || item.impact || "")}</td><td>${escapeHtml(item.reason || "")}</td></tr>`
  ).join("");
  return `<section class="llm-overall">
    <div class="llm-verdict-line"><span class="result-tag ${escapeHtml(data.overall_verdict || "")}">${escapeHtml(verdictLabel(data.overall_verdict))}</span><strong>${escapeHtml(displayGradeLabel(grade))}</strong></div>
    <p class="llm-summary">${escapeHtml(data.plain_explanation || data.summary || "")}</p>
    <p class="llm-meta">模型原判 ${escapeHtml(verdictLabel(data.original_verdict || data.overall_verdict))} · 程序改判 ${escapeHtml(data.override_reason || "无")} · 规则 ${escapeHtml((data.rule_ids || []).join("、") || "—")}</p>
  </section>
  ${rows ? `<section class="hybrid-judgments"><h4>差异必要性判断</h4><div class="llm-table-scroll"><table><thead><tr><th>条目 ID</th><th>差异项</th><th>必要性</th><th>影响</th><th>理由</th></tr></thead><tbody>${rows}</tbody></table></div></section>` : ""}`;
}

function renderLlmDiff(evaluation, judgment) {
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
    const {delta, ratio} = comparisonDelta(item);
    const signed = value => value === null ? "—" : `${value > 0 ? "+" : ""}${comparisonValue(value)}`;
    const evidence = item.evidence && item.evidence !== item.explanation ? `<details class="llm-evidence"><summary>查看证据</summary><p>${escapeHtml(item.evidence)}</p></details>` : "";
    const numberClass = value => (typeof value === "number" ? "llm-number" : "");
    return `<tr data-dimension="${differenceDimension(item.type)}" data-ratio="${ratio === null ? "" : Math.abs(ratio)}"><td><span class="llm-issue ${item.severity === "ERROR" ? "error" : "warning"}">${escapeHtml(issueTypeLabels[item.type] || item.type)}</span><small>${item.severity === "ERROR" ? "错误" : "需复核"}</small></td><td>${escapeHtml(coordinate)}</td><td>${escapeHtml(item.field || "—")}</td><td class="${numberClass(item.agent_value)}">${escapeHtml(comparisonValue(item.agent_value))}</td><td class="${numberClass(item.sql_value)}">${escapeHtml(comparisonValue(item.sql_value))}</td><td class="llm-number">${escapeHtml(signed(delta))}</td><td class="llm-number">${ratio === null ? "—" : `${ratio > 0 ? "+" : ""}${(ratio * 100).toFixed(1)}%`}</td><td>${escapeHtml(item.explanation || (item.evidence ? "见核验证据" : "未记录说明"))}${evidence}</td></tr>`;
  }).join("");
  const meta = [artifact.model, artifact.prompt_version, localTime(artifact.created_at), artifact.latency_ms ? compactDuration(artifact.latency_ms) : ""].filter(Boolean).join(" · ");
  return `<section class="llm-overall"><div class="llm-verdict-line">
      <span class="result-tag ${verdict}">${verdictLabel(verdict)}</span>
      ${overridden ? '<span class="verdict-stamp">平反</span>' : ""}
      <span class="llm-confidence" title="评估模型返回的判断置信度，不代表准确率或通过率">模型判断置信度 ${confidence === null || confidence === undefined ? "—" : Math.round(Number(confidence) * 100) + "%"}</span></div>
      <p class="llm-check-count">${checks} · ${items.length} 项差异</p>
      <p class="llm-summary">${escapeHtml(data.summary || "无结论说明")}</p>
      ${overridden ? `<p class="llm-meta">已人工调整结论；以下维度和差异保留自动评估记录。</p>` : ""}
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

function bindLlmDiff(panel) {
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

function dualDimAdvantage(dim) {
  const raw = String(dim?.winner || dim?.better || dim?.advantage || dim?.preferred || "").trim().toUpperCase();
  if (raw === "A" || raw === "A_WIN" || raw === "AGENT_A") return {code: "A", text: "A 占优"};
  if (raw === "B" || raw === "B_WIN" || raw === "AGENT_B") return {code: "B", text: "B 占优"};
  if (raw === "TIE" || raw === "EQUAL" || raw === "BOTH" || raw === "NONE" || raw === "DRAW") return {code: "TIE", text: "持平"};
  if (raw === "NEITHER" || raw === "BOTH_POOR") return {code: "NEITHER", text: "均欠佳"};
  return {code: "", text: ""};
}

function dualDifferenceDimension(item) {
  if (item?.dimension && dualDimensionLabels[item.dimension]) return item.dimension;
  const type = String(item?.type || item?.category || "").toUpperCase();
  return {
    PERIOD_DIFF: "period",
    PERIOD_MISMATCH: "period",
    SCOPE_DIFF: "scope",
    SCOPE_MISMATCH: "scope",
    CALIBER_DIFF: "caliber_unit",
    CALIBER_MISMATCH: "caliber_unit",
    UNIT_MISMATCH: "caliber_unit",
    NUMERIC_MISMATCH: "numeric_consistency",
    NUMERIC_DIFF: "numeric_consistency",
    VALUE_DIFF: "numeric_consistency",
    WRONG_VALUE: "numeric_consistency",
    COMPLETENESS_DIFF: "completeness",
    MISSING_INFO: "completeness",
    MISSING_FIELD: "completeness",
    MISSING_ROW: "completeness",
    INTERPRETATION_DIFF: "clarity_actionability",
    CLARITY_DIFF: "clarity_actionability",
  }[type] || "other";
}

function dualSeverityInfo(severity) {
  const raw = String(severity || "").toUpperCase();
  if (raw === "MAJOR") return {cls: "error", label: "重大"};
  if (raw === "MINOR") return {cls: "warning", label: "轻微"};
  if (raw === "HIGH" || raw === "ERROR" || raw === "CRITICAL") return {cls: "error", label: "高"};
  if (raw === "MEDIUM" || raw === "WARNING" || raw === "WARN") return {cls: "warning", label: "中"};
  if (raw === "LOW" || raw === "INFO") return {cls: "info", label: "低"};
  return {cls: "warning", label: raw || "—"};
}

function dualSideLabel(name, side, verbose = true) {
  const clean = String(name || "").trim();
  const s = side === "B" ? "B" : "A";
  if (!clean) return `智能体 ${s}`;
  if (new RegExp(`[（(](?:智能体\\s*)?${s}[）)]$`, "i").test(clean)) return clean;
  return verbose ? `${clean}（智能体 ${s}）` : `${clean}（${s}）`;
}

function renderDualDiff(dualEvaluation, judgment, agentAName, agentBName) {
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
  const meta = [
    artifact.model,
    artifact.prompt_version,
    artifact.created_at ? localTime(artifact.created_at) : "",
    artifact.latency_ms ? compactDuration(artifact.latency_ms) : "",
  ].filter(Boolean).join(" · ");

  return `<section class="llm-overall dual-overall verdict-${escapeHtml(verdict)}">
      <div class="llm-verdict-line">
        <span class="result-tag ${escapeHtml(verdict)}">${escapeHtml(verdictLabel(verdict))}</span>
        <span class="consistency-tag ${escapeHtml(consistency)}">一致性：${escapeHtml(consistencyLabel(consistency))}</span>
        ${overridden ? '<span class="verdict-stamp">平反</span>' : ""}
        ${data.needs_human_review ? '<span class="dual-review-flag">建议人工复核</span>' : ""}
        <span class="llm-confidence" title="评估模型返回的判断置信度">模型判断置信度 ${confidence === null || confidence === undefined ? "—" : Math.round(Number(confidence) * 100) + "%"}</span>
      </div>
      <p class="llm-check-count">${escapeHtml(checks)} · ${items.length} 项差异</p>
      <p class="llm-summary">${escapeHtml(data.summary || judge.summary || "无总评说明")}</p>
      ${overridden ? `<p class="llm-meta">已人工改判结论；以下维度和差异保留自动对比记录。</p>` : ""}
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

function bindDualDiff(panel) {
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

const platformSlots = {
  primary: {
    slot: "primary",
    sessionKey: "evaluator.platformSession",
    defaultLabel: "智能体 A（漏损工作台）",
    defaultReferer: "/szleakage-workspace/",
    ids: {
      card: "platform-card-primary",
      title: "platform-title-primary",
      referer: "platform-referer-primary",
      badge: "platform-badge-primary",
      loginForm: "platform-login",
      account: "workbench-account",
      password: "workbench-password",
      vcode: "workbench-vcode",
      captcha: "workbench-captcha",
      loginSubmit: "workbench-login-submit",
      captchaRefresh: "workbench-captcha-refresh",
      savedRow: "workbench-saved-row",
      savedHint: "workbench-saved-hint",
      clearSaved: "workbench-clear-saved",
      remember: "workbench-remember",
      status: "platform-status",
      resumeSession: "resume-platform-session",
      newSession: "new-platform-session",
      openWorkbench: "open-workbench-session",
      logout: "workbench-logout",
      sessionHelp: "platform-session-help",
      pendingWrap: "pending-platform-sessions",
      pendingSelect: "pending-platform-session",
      confirmIdle: "confirm-idle",
      error: "platform-error",
    },
  },
  secondary: {
    slot: "secondary",
    sessionKey: "evaluator.platformSession.secondary",
    defaultLabel: "智能体 B（通用工作空间）",
    defaultReferer: "/workspace/",
    ids: {
      card: "platform-card-secondary",
      title: "platform-title-secondary",
      referer: "platform-referer-secondary",
      badge: "platform-badge-secondary",
      loginForm: "platform-login-secondary",
      account: "workbench-account-secondary",
      password: "workbench-password-secondary",
      vcode: "workbench-vcode-secondary",
      captcha: "workbench-captcha-secondary",
      loginSubmit: "workbench-login-submit-secondary",
      captchaRefresh: "workbench-captcha-refresh-secondary",
      savedRow: "workbench-saved-row-secondary",
      savedHint: "workbench-saved-hint-secondary",
      clearSaved: "workbench-clear-saved-secondary",
      remember: "workbench-remember-secondary",
      status: "platform-status-secondary",
      resumeSession: "resume-platform-session-secondary",
      newSession: "new-platform-session-secondary",
      openWorkbench: "open-workbench-session-secondary",
      logout: "workbench-logout-secondary",
      sessionHelp: "platform-session-help-secondary",
      pendingWrap: "pending-platform-sessions-secondary",
      pendingSelect: "pending-platform-session-secondary",
      confirmIdle: "confirm-idle-secondary",
      error: "platform-error-secondary",
      templateRow: "platform-template-row-secondary",
      templateSelect: "platform-template-secondary",
      templateRefresh: "platform-template-refresh-secondary",
      templateNote: "platform-template-note-secondary",
    },
  },
};

const slotUi = {
  primary: {
    busy: false,
    creationRequestId: null,
    challengeId: null,
    captchaLoading: false,
    accountPrefilled: false,
    lastSavedAccount: "",
  },
  secondary: {
    busy: false,
    creationRequestId: null,
    challengeId: null,
    captchaLoading: false,
    accountPrefilled: false,
    lastSavedAccount: "",
    templates: [],
    templatesLoading: false,
    templatesLoadedFor: null,
    selectedTemplateId: "",
    selectedTemplateName: "",
    templateChangedAfterSession: false,
  },
};

let platformState = null;
let platformBusy = false;
let platformStatusSeq = 0;
let currentRunMode = "sql_benchmark";
let currentSingleSlot = "primary";
let referenceSetsCache = [];
let referenceSetsRequest = null;
let agentBNameDirty = false;
let agentANameDirty = false;
let runSubmitting = false;
let currentRunStatus = "";
let caseTableRequestSeq = 0;
const HOME_MODE_STORAGE_KEY = "evaluator.runMode";

function slotEl(slot, key) {
  const id = platformSlots[slot]?.ids?.[key];
  return id ? document.getElementById(id) : null;
}

function backendSupportsSlots(platform = platformState) {
  return Boolean(platform && platform.slots && typeof platform.slots === "object");
}

function getSlotState(slot, platform = platformState) {
  if (!platform) return null;
  if (platform.slots && platform.slots[slot]) return platform.slots[slot];
  if (slot === "primary") {
    return {
      slot: "primary",
      label: platformSlots.primary.defaultLabel,
      referer: platformSlots.primary.defaultReferer,
      supports_template_selection: false,
      connected: Boolean(platform.connected),
      account_name: platform.account_name || null,
      saved_account: platform.saved_account || null,
      selected_session: platform.selected_session || null,
      pending_sessions: Array.isArray(platform.pending_sessions) ? platform.pending_sessions : [],
      blocked: Boolean(platform.blocked),
    };
  }
  return null;
}

function slotPendingSessions(slotData) {
  return Array.isArray(slotData?.pending_sessions) ? slotData.pending_sessions : [];
}

function platformStatusMatchesBackend(platform) {
  return typeof platform.password_login_available === "boolean"
    && (Array.isArray(platform.pending_sessions) || Boolean(platform.slots));
}

function platformSessionLabel(ref) {
  return `测评-${String(ref || "").slice(0, 8)}`;
}

function isSlotReady(slot, platform = platformState) {
  if (!platform) return false;
  if (!platform.enabled) return slot === "primary";
  const data = getSlotState(slot, platform);
  return Boolean(data && data.connected && data.selected_session && !data.blocked);
}

function slotConnected(slot, platform = platformState) {
  if (!platform) return false;
  if (!platform.enabled) return slot === "primary";
  const data = getSlotState(slot, platform);
  return Boolean(data && data.connected && !data.blocked);
}

function slotVisible(slot) {
  if (!backendSupportsSlots()) return slot === "primary";
  if (!platformState?.enabled || !platformState?.slots?.secondary) return slot === "primary";
  if (currentRunMode === "dual_agent") return true;
  if (currentRunMode === "report") return slot === "primary";
  return slot === currentSingleSlot;
}

function activeEvaluationSlot() {
  return currentRunMode === "report" ? "primary" : currentSingleSlot;
}

function autoAgentNameFor(slot) {
  return slot === "secondary" ? defaultAgentBName() : "water-loss-agent";
}

function syncSingleAgentNameInput() {
  const input = document.getElementById("agent-name");
  if (!input || agentANameDirty) return;
  input.value = autoAgentNameFor(activeEvaluationSlot());
}

function canOpenNewRun() {
  if (!platformState || !platformStatusMatchesBackend(platformState)) return false;
  if (!platformState.enabled) return currentRunMode !== "report";
  if (currentRunMode === "dual_agent") return slotConnected("primary") || slotConnected("secondary");
  return slotConnected(activeEvaluationSlot());
}

function canSubmitRun() {
  if (!platformState || !platformStatusMatchesBackend(platformState) || platformState.active
      || platformBusy || slotUi.primary.busy || slotUi.secondary.busy) return false;
  if (!platformState.enabled) return currentRunMode !== "report";
  if (currentRunMode === "dual_agent") return slotConnected("primary") && slotConnected("secondary");
  return slotConnected(activeEvaluationSlot());
}

function updateNewRunButton() {
  const button = document.getElementById("new-run");
  if (!button) return;
  const hint = document.getElementById("new-run-hint");
  const currentBackend = Boolean(platformState && platformStatusMatchesBackend(platformState));
  const busy = platformBusy || slotUi.primary.busy || slotUi.secondary.busy || runSubmitting;
  let enabled = false;
  let message = "";
  if (!platformState) {
    message = "正在检查登录状态";
  } else if (!currentBackend) {
    message = "测评服务版本不一致，请重启服务";
  } else if (platformState.active) {
    message = "测评运行中，完成后再新建";
  } else if (busy) {
    message = "正在准备…";
  } else if (canOpenNewRun()) {
    enabled = true;
  } else if (currentRunMode === "dual_agent") {
    message = "请先登录平台 A 或 B 账号";
  } else if (currentRunMode === "report") {
    message = "请先登录平台 A 账号";
  } else {
    message = currentSingleSlot === "secondary" ? "请先登录平台 B 账号" : "请先登录平台 A 账号";
  }
  button.disabled = !enabled;
  if (hint) {
    hint.textContent = message;
    hint.hidden = !message;
  }
}

function updateModeSwitchUi() {
  document.querySelectorAll("#home-mode-switch [data-home-mode]").forEach(btn => {
    const active = btn.dataset.homeMode === currentRunMode;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  document.querySelectorAll("#run-mode-switch [data-run-mode]").forEach(btn => {
    const active = btn.dataset.runMode === currentRunMode;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
  document.querySelectorAll("[data-home-mode], [data-run-mode], [data-single-slot]").forEach(btn => {
    const mode = btn.dataset.homeMode || btn.dataset.runMode;
    btn.disabled = runSubmitting || (mode === "report" && platformState?.enabled === false)
      || (mode === "dual_agent" && platformState?.enabled && !platformState.slots?.secondary);
  });
  const slotSwitch = document.getElementById("single-slot-switch");
  const hint = document.getElementById("single-slot-hint");
  const isDual = currentRunMode === "dual_agent";
  const secondaryAvailable = Boolean(platformState?.enabled && platformState?.slots?.secondary);
  if (slotSwitch) slotSwitch.hidden = isDual || currentRunMode === "report" || !secondaryAvailable;
  if (hint) {
    hint.hidden = currentRunMode !== "report";
    hint.textContent = currentRunMode === "report" ? "报告评测使用漏损工作台（A）。" : "";
  }
  document.querySelectorAll("#single-slot-switch [data-single-slot]").forEach(btn => {
    const active = btn.dataset.singleSlot === currentSingleSlot;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });
}

async function ensureVisibleCaptchas() {
  if (!platformState?.password_login_available) return;
  const tasks = [];
  for (const slot of ["primary", "secondary"]) {
    if (!slotVisible(slot)) continue;
    const data = getSlotState(slot);
    const ui = slotUi[slot];
    if (data && !data.connected && !ui.challengeId && !ui.captchaLoading) {
      tasks.push(showSlotCaptcha(slot));
    }
  }
  if (tasks.length) await Promise.all(tasks);
}

function persistRunMode(mode) {
  try { localStorage.setItem(HOME_MODE_STORAGE_KEY, mode); } catch (error) {}
}

function restoreRunMode() {
  try {
    const stored = localStorage.getItem(HOME_MODE_STORAGE_KEY);
    if (["sql_benchmark", "dual_agent", "report", "reference_benchmark"].includes(stored)) return stored;
  } catch (error) {}
  return "sql_benchmark";
}

function resumeLatestSession(slot) {
  const latest = getSlotState(slot)?.latest_session;
  if (!latest?.ref) return;
  sessionStorage.setItem(platformSlots[slot].sessionKey, latest.ref);
  slotUi[slot].creationRequestId = null;
  refreshPlatformStatus().catch(error => {
    const errorBox = slotEl(slot, "error");
    if (errorBox) errorBox.textContent = error.message;
  });
}

function defaultAgentBName() {
  const secondary = getSlotState("secondary");
  return slotUi.secondary.selectedTemplateName
    || secondary?.saved_account?.selected_template_name
    || "通用工作空间（B）";
}

function syncSlotSavedPasswordUi(slot) {
  const data = getSlotState(slot);
  const ui = slotUi[slot];
  const accountNode = slotEl(slot, "account");
  const passwordNode = slotEl(slot, "password");
  const savedRow = slotEl(slot, "savedRow");
  const savedHint = slotEl(slot, "savedHint");
  const clearSaved = slotEl(slot, "clearSaved");
  if (!accountNode || !passwordNode) return;

  const saved = data?.saved_account || null;
  const savedAccount = String(saved?.account || "").trim();
  const hasSaved = Boolean(saved?.has_saved_password && savedAccount);

  if (!data?.connected && hasSaved) {
    if (!ui.accountPrefilled || (ui.lastSavedAccount && ui.lastSavedAccount !== savedAccount)) {
      if (!accountNode.value.trim() || accountNode.value.trim() === ui.lastSavedAccount) {
        accountNode.value = savedAccount;
      }
      ui.accountPrefilled = true;
      ui.lastSavedAccount = savedAccount;
    }
  } else if (!hasSaved) {
    ui.lastSavedAccount = "";
  }

  const currentAccount = accountNode.value.trim();
  const canReuseSaved = hasSaved && currentAccount === savedAccount;
  passwordNode.required = !canReuseSaved;
  passwordNode.placeholder = canReuseSaved
    ? "已保留上次密码，留空即直接复用；输入新密码可更新"
    : "请输入密码";

  if (savedRow) savedRow.hidden = !hasSaved;
  if (savedHint) savedHint.hidden = !canReuseSaved;
  if (clearSaved) clearSaved.hidden = !hasSaved;
}

function paintSecondaryTemplateUi() {
  const data = getSlotState("secondary");
  const ui = slotUi.secondary;
  const row = slotEl("secondary", "templateRow");
  const select = slotEl("secondary", "templateSelect");
  const refreshBtn = slotEl("secondary", "templateRefresh");
  const note = slotEl("secondary", "templateNote");
  if (!row || !select) return;

  const show = Boolean(
    platformState?.enabled
    && data
    && data.connected
    && data.supports_template_selection !== false
  );
  row.hidden = !show;
  if (!show) return;

  select.disabled = runSubmitting || platformBusy || ui.busy || ui.templatesLoading || Boolean(platformState?.active);
  if (refreshBtn) refreshBtn.disabled = runSubmitting || platformBusy || ui.busy || ui.templatesLoading || Boolean(platformState?.active);

  if (note) {
    if (ui.templatesLoading) {
      note.textContent = "正在拉取通用工作空间智能体列表…";
      note.hidden = false;
    } else if (ui.templateChangedAfterSession) {
      const label = ui.selectedTemplateName || "默认通用对话（不指定模板）";
      note.textContent = `已切换目标智能体为「${label}」，开始评测时将自动新建测试会话。`;
      note.hidden = false;
    } else {
      const activeTemplate = ui.templates.find(item => item.id === ui.selectedTemplateId);
      const desc = activeTemplate?.description || (activeTemplate?.model_code ? `模型代码：${activeTemplate.model_code}` : "");
      note.textContent = desc;
      note.hidden = !desc;
    }
  }
}

function paintSlotStatus(slot) {
  const platform = platformState;
  const card = slotEl(slot, "card");
  if (!platform || !card) return;
  const data = getSlotState(slot, platform);
  const ui = slotUi[slot];
  if (!data) {
    card.hidden = true;
    return;
  }
  card.hidden = !slotVisible(slot);

  const {enabled, active, password_login_available: passwordLoginAvailable} = platform;
  const currentBackend = platformStatusMatchesBackend(platform);
  const connected = Boolean(data.connected);
  const selected = data.selected_session || null;
  const blocked = Boolean(data.blocked || selected?.blocked);
  const pendingSessions = slotPendingSessions(data);
  const busy = platformBusy || ui.busy || runSubmitting;

  const titleEl = slotEl(slot, "title");
  if (titleEl && data.label) titleEl.textContent = data.label;
  const refererEl = slotEl(slot, "referer");
  if (refererEl && data.referer) refererEl.textContent = data.referer;

  const badgeEl = slotEl(slot, "badge");
  if (badgeEl) {
    badgeEl.className = "platform-badge";
    if (!currentBackend) {
      badgeEl.textContent = "版本不一致";
      badgeEl.classList.add("is-blocked");
    } else if (!enabled) {
      badgeEl.textContent = "普通 HTTP";
    } else if (blocked) {
      badgeEl.textContent = "待确认";
      badgeEl.classList.add("is-blocked");
    } else if (connected && selected) {
      badgeEl.textContent = "会话就绪";
      badgeEl.classList.add("is-ready");
    } else if (connected) {
      badgeEl.textContent = data.latest_session ? "已登录 · 可继续" : "已登录 · 待建会话";
      badgeEl.classList.add("is-connected");
    } else {
      badgeEl.textContent = "未登录";
    }
  }

  let sessionLabel = "开始评测时自动准备测试会话";
  if (selected) {
    const stateLabel = blocked ? "状态待确认" : selected.awaiting_first_question ? "任务已创建，待首问" : "会话就绪";
    sessionLabel = `${platformSessionLabel(selected.ref)} · ${stateLabel}`;
  } else if (connected && data.latest_session) {
    sessionLabel = `可继续上次会话 ${platformSessionLabel(data.latest_session.ref)}`;
  }
  if (active) sessionLabel = "测试会话创建中或测评运行中";
  const current = connected
    ? `智能体账号 ${data.account_name || "已连接"} · ${sessionLabel}`
    : (passwordLoginAvailable ? "请登录被授权的业务平台账号" : "尚未连接业务平台");
  const statusEl = slotEl(slot, "status");
  if (statusEl) {
    statusEl.textContent = !currentBackend
      ? "测评服务版本不一致，请重启服务"
      : (enabled ? current : "真实接口 · 普通 HTTP");
  }

  const resumeSession = slotEl(slot, "resumeSession");
  if (resumeSession) {
    resumeSession.hidden = !enabled || !currentBackend || !connected || Boolean(selected) || !data.latest_session;
    resumeSession.disabled = busy || active;
  }
  const newSession = slotEl(slot, "newSession");
  if (newSession) {
    newSession.hidden = !enabled || !connected;
    newSession.disabled = !currentBackend || busy || active || !connected;
  }
  const openWorkbench = slotEl(slot, "openWorkbench");
  const workbenchUrl = selected?.workbench_url;
  const workbenchSessionReady = Boolean(workbenchUrl && !selected?.awaiting_first_question);
  if (openWorkbench) {
    openWorkbench.hidden = !workbenchSessionReady;
    if (workbenchUrl) openWorkbench.href = workbenchUrl;
  }
  const helpEl = slotEl(slot, "sessionHelp");
  if (helpEl) helpEl.hidden = !workbenchSessionReady;

  const loginForm = slotEl(slot, "loginForm");
  if (loginForm) loginForm.hidden = !currentBackend || !enabled || !passwordLoginAvailable || connected;
  const logoutBtn = slotEl(slot, "logout");
  if (logoutBtn) {
    logoutBtn.hidden = !currentBackend || !enabled || !connected;
    logoutBtn.disabled = busy || Boolean(active);
  }
  const submitBtn = slotEl(slot, "loginSubmit");
  if (submitBtn) submitBtn.disabled = !currentBackend || busy || ui.captchaLoading || !ui.challengeId;
  const refreshCaptchaBtn = slotEl(slot, "captchaRefresh");
  if (refreshCaptchaBtn) refreshCaptchaBtn.disabled = !currentBackend || busy || ui.captchaLoading;

  syncSlotSavedPasswordUi(slot);

  const select = slotEl(slot, "pendingSelect");
  const pendingWrap = slotEl(slot, "pendingWrap");
  const confirmIdleBtn = slotEl(slot, "confirmIdle");
  if (select && pendingWrap && confirmIdleBtn) {
    const oldValue = select.value;
    select.replaceChildren(...pendingSessions.map(session => new Option(
      `${platformSessionLabel(session.ref)}${session.run_id ? ` · ${session.run_id}` : ""}`, session.ref)));
    if (pendingSessions.some(session => session.ref === oldValue)) select.value = oldValue;
    pendingWrap.hidden = !pendingSessions.length;
    confirmIdleBtn.disabled = !currentBackend || busy || Boolean(active);
  }

  if (slot === "secondary") paintSecondaryTemplateUi();
}

function paintPlatformStatus() {
  const platform = platformState;
  if (!platform) return;
  const grid = document.getElementById("platform-grid");
  const hasSecondary = Boolean(getSlotState("secondary", platform));
  if (grid) grid.classList.toggle("single-slot", !hasSecondary || currentRunMode !== "dual_agent");

  paintSlotStatus("primary");
  paintSlotStatus("secondary");

  updateModeSwitchUi();
  updateNewRunButton();
  if (document.getElementById("dialog")?.classList.contains("show")) {
    applyCreateRunUi();
  }
}

async function loadSecondaryTemplates(force = false) {
  const secondary = getSlotState("secondary");
  const ui = slotUi.secondary;
  if (!platformState?.enabled || !slotVisible("secondary") || !secondary?.connected || secondary.supports_template_selection === false) return;
  const accountKey = secondary.account_name || "__connected__";
  if (!force && (ui.templatesLoading || ui.templatesLoadedFor === accountKey)) return;

  const errorBox = slotEl("secondary", "error");
  ui.templatesLoading = true;
  paintSecondaryTemplateUi();
  try {
    const data = await api("/api/platform/templates?slot=secondary");
    if (getSlotState("secondary") !== secondary) return;
    const templates = Array.isArray(data.templates) ? data.templates : [];
    ui.templates = templates;
    ui.templatesLoadedFor = accountKey;

    const select = slotEl("secondary", "templateSelect");
    if (select) {
      const options = [new Option("默认通用对话（不指定模板）", "")];
      templates.forEach(item => {
        const label = item.model_code ? `${item.name} (${item.model_code})` : item.name;
        options.push(new Option(label, item.id));
      });
      if (ui.selectedTemplateId && !templates.some(item => item.id === ui.selectedTemplateId)) {
        options.push(new Option(ui.selectedTemplateName || ui.selectedTemplateId, ui.selectedTemplateId));
      }
      select.replaceChildren(...options);
      select.value = ui.selectedTemplateId;
    }
    if (!agentBNameDirty) {
      const inputB = document.getElementById("agent-b-name");
      if (inputB) inputB.value = defaultAgentBName();
    }
    syncSingleAgentNameInput();
  } catch (error) {
    if (getSlotState("secondary") !== secondary) return;
    if (error.code === "platform_auth_expired") {
      await refreshPlatformStatus().catch(() => {});
      await ensureVisibleCaptchas();
    }
    if (errorBox) errorBox.textContent = `获取智能体列表失败：${error.message}`;
  } finally {
    ui.templatesLoading = false;
    paintSecondaryTemplateUi();
    if (getSlotState("secondary") !== secondary) loadSecondaryTemplates();
  }
}

async function selectSecondaryTemplate() {
  const select = slotEl("secondary", "templateSelect");
  const errorBox = slotEl("secondary", "error");
  if (!select) return;
  const ui = slotUi.secondary;
  const templateId = select.value || "";
  const chosen = ui.templates.find(item => item.id === templateId);
  const templateName = chosen ? chosen.name : "";
  if (errorBox) errorBox.textContent = "";
  ui.busy = true;
  paintSecondaryTemplateUi();
  try {
    await api("/api/platform/template", {
      method: "POST",
      body: JSON.stringify({slot: "secondary", template_id: templateId, template_name: templateName}),
    });
    ui.selectedTemplateId = templateId;
    ui.selectedTemplateName = templateName;
    const hadSession = Boolean(getSlotState("secondary")?.selected_session);
    sessionStorage.removeItem(platformSlots.secondary.sessionKey);
    ui.creationRequestId = null;
    ui.templateChangedAfterSession = hadSession;
    if (!agentBNameDirty) {
      const inputB = document.getElementById("agent-b-name");
      if (inputB) inputB.value = defaultAgentBName();
    }
    syncSingleAgentNameInput();
    await refreshPlatformStatus();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
    select.value = ui.selectedTemplateId || "";
  } finally {
    ui.busy = false;
    paintPlatformStatus();
  }
}

async function refreshPlatformStatus() {
  const seq = ++platformStatusSeq;
  const params = new URLSearchParams();
  const primaryRef = sessionStorage.getItem(platformSlots.primary.sessionKey);
  const secondaryRef = sessionStorage.getItem(platformSlots.secondary.sessionKey);
  if (primaryRef) params.set("session_ref", primaryRef);
  if (secondaryRef) params.set("secondary_session_ref", secondaryRef);
  const query = params.toString() ? `?${params.toString()}` : "";
  const next = await api(`/api/platform/status${query}`);
  if (seq !== platformStatusSeq) return;
  platformState = next;
  if ((!next.enabled && currentRunMode === "report") ||
      (next.enabled && !next.slots?.secondary && currentRunMode === "dual_agent")) {
    currentRunMode = "sql_benchmark";
    document.getElementById("scope").value = "sequential10";
  }
  if (!next.enabled || !next.slots?.secondary) currentSingleSlot = "primary";

  for (const slot of ["primary", "secondary"]) {
    const cfg = platformSlots[slot];
    const ui = slotUi[slot];
    const data = getSlotState(slot, platformState);
    const storedRef = sessionStorage.getItem(cfg.sessionKey);
    if (storedRef && !data?.selected_session) {
      sessionStorage.removeItem(cfg.sessionKey);
      ui.creationRequestId = null;
    }
  }

  const secondary = getSlotState("secondary", platformState);
  if (secondary?.connected) {
    const ui = slotUi.secondary;
    ui.selectedTemplateId = secondary.saved_account?.selected_template_id || "";
    ui.selectedTemplateName = secondary.saved_account?.selected_template_name || "";
    const select = slotEl("secondary", "templateSelect");
    if (select) select.value = ui.selectedTemplateId;
  } else {
    slotUi.secondary.selectedTemplateId = "";
    slotUi.secondary.selectedTemplateName = "";
    slotUi.secondary.templatesLoadedFor = null;
    slotUi.secondary.templates = [];
    slotUi.secondary.templateChangedAfterSession = false;
  }

  paintPlatformStatus();
  syncSingleAgentNameInput();
  if (!agentBNameDirty) document.getElementById("agent-b-name").value = defaultAgentBName();

  if (secondary?.connected && secondary.supports_template_selection !== false) {
    loadSecondaryTemplates(false);
  }
}

async function refreshSlotCaptcha(slot) {
  const ui = slotUi[slot];
  const data = getSlotState(slot);
  if (!slotVisible(slot) || ui.captchaLoading || !platformState?.password_login_available || !data) return;
  const image = slotEl(slot, "captcha");
  const code = slotEl(slot, "vcode");
  if (!image || !code) return;
  ui.captchaLoading = true;
  ui.challengeId = null;
  image.removeAttribute("src");
  code.value = "";
  paintPlatformStatus();
  try {
    const url = backendSupportsSlots()
      ? `/api/platform/auth/captcha?slot=${encodeURIComponent(slot)}`
      : "/api/platform/auth/captcha";
    const challenge = await api(url);
    ui.challengeId = challenge.challenge_id;
    image.src = challenge.image;
  } finally {
    ui.captchaLoading = false;
    paintPlatformStatus();
  }
}

async function showSlotCaptcha(slot) {
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  try {
    await refreshSlotCaptcha(slot);
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  }
}

async function loginSlotAccount(slot, event) {
  event?.preventDefault();
  const ui = slotUi[slot];
  if (!ui.challengeId) {
    await showSlotCaptcha(slot);
    return;
  }
  const accountNode = slotEl(slot, "account");
  const passwordNode = slotEl(slot, "password");
  const codeNode = slotEl(slot, "vcode");
  const rememberNode = slotEl(slot, "remember");
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";

  const data = getSlotState(slot);
  const saved = data?.saved_account || null;
  const account = accountNode.value.trim();
  const rawPassword = passwordNode.value;
  const useSavedPassword = Boolean(saved?.has_saved_password && account === String(saved.account || "").trim() && rawPassword === "");
  const rememberCredentials = rememberNode ? Boolean(rememberNode.checked) : true;
  if (!useSavedPassword && !rawPassword) {
    if (errorBox) errorBox.textContent = "请输入密码";
    passwordNode.focus();
    return;
  }

  const supportsSlots = backendSupportsSlots() || platformState?.saved_account !== undefined;
  const payload = supportsSlots
    ? {
      slot,
      challenge_id: ui.challengeId,
      account,
      password: useSavedPassword ? "" : rawPassword,
      verification_code: codeNode.value.trim(),
      use_saved_password: useSavedPassword,
      remember_credentials: rememberCredentials,
    }
    : {
      challenge_id: ui.challengeId,
      account,
      password: rawPassword,
      verification_code: codeNode.value.trim(),
    };

  ui.busy = true;
  paintPlatformStatus();
  try {
    await api("/api/platform/auth/login", {method: "POST", body: JSON.stringify(payload)});
    sessionStorage.removeItem(platformSlots[slot].sessionKey);
    ui.creationRequestId = null;
    passwordNode.value = "";
    codeNode.value = "";
    ui.challengeId = null;
    if (slot === "secondary") {
      ui.templatesLoadedFor = null;
      ui.templateChangedAfterSession = false;
    }
    await refreshPlatformStatus();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
    ui.challengeId = null;
    await refreshSlotCaptcha(slot).catch(() => {});
    throw error;
  } finally {
    payload.password = "";
    passwordNode.value = "";
    ui.busy = false;
    paintPlatformStatus();
  }
}

async function logoutSlotAccount(slot) {
  const ui = slotUi[slot];
  const body = backendSupportsSlots() ? {slot, clear_saved: false} : {};
  await api("/api/platform/auth/logout", {method: "POST", body: JSON.stringify(body)});
  sessionStorage.removeItem(platformSlots[slot].sessionKey);
  ui.creationRequestId = null;
  ui.challengeId = null;
  ui.accountPrefilled = false;
  if (slot === "secondary") {
    ui.templatesLoadedFor = null;
    ui.templates = [];
    ui.templateChangedAfterSession = false;
  }
  await refreshPlatformStatus();
  const passwordNode = slotEl(slot, "password");
  const codeNode = slotEl(slot, "vcode");
  if (passwordNode) passwordNode.value = "";
  if (codeNode) codeNode.value = "";
}

async function clearSlotSavedCredentials(slot) {
  if (!confirm("确定清除本机保留的该平台账号与密码？清除后下次登录需重新输入密码。")) return;
  const ui = slotUi[slot];
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  ui.busy = true;
  paintPlatformStatus();
  try {
    await api("/api/platform/auth/clear-saved", {method: "POST", body: JSON.stringify({slot})});
    ui.accountPrefilled = false;
    ui.lastSavedAccount = "";
    const passwordNode = slotEl(slot, "password");
    if (passwordNode) passwordNode.value = "";
    await refreshPlatformStatus();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  } finally {
    ui.busy = false;
    paintPlatformStatus();
  }
}

async function platformSlotAction(slot, action) {
  const ui = slotUi[slot];
  if (platformBusy || ui.busy) return;
  platformBusy = true;
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  paintPlatformStatus();
  try {
    await action();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  } finally {
    try { await refreshPlatformStatus(); }
    catch (error) { if (errorBox && !errorBox.textContent) errorBox.textContent = error.message; }
    platformBusy = false;
    const data = getSlotState(slot);
    if (platformState?.password_login_available && data && !data.connected && !ui.challengeId) {
      await refreshSlotCaptcha(slot).catch(() => {});
    }
    paintPlatformStatus();
  }
}

async function createSlotSession(slot) {
  const ui = slotUi[slot];
  const cfg = platformSlots[slot];
  if (!ui.creationRequestId) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    ui.creationRequestId = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }
  const statusEl = slotEl(slot, "status");
  if (statusEl) statusEl.textContent = "正在准备测试会话";
  const body = backendSupportsSlots() ? {request_id: ui.creationRequestId, slot} : {request_id: ui.creationRequestId};
  if (slot === "secondary") {
    body.template_id = slotUi.secondary.selectedTemplateId;
  }
  try {
    const created = await api("/api/platform/sessions", {
      method: "POST",
      body: JSON.stringify(body),
    });
    sessionStorage.setItem(cfg.sessionKey, created.ref);
    ui.creationRequestId = null;
    if (slot === "secondary") ui.templateChangedAfterSession = false;
  } catch (error) {
    // 远端可能已创建任务（uncertain/断连）时保留 request_id，避免重发造成重复任务。
    const keepRequestId = !error.code || error.code === "live_run_active" || error.code === "platform_creation_uncertain";
    if (!keepRequestId) ui.creationRequestId = null;
    throw error;
  }
}

async function confirmSlotIdle(slot) {
  const select = slotEl(slot, "pendingSelect");
  const data = getSlotState(slot);
  if (!select || !data) return;
  const value = select.value;
  const session = slotPendingSessions(data).find(item => item.ref === value);
  if (!session) return;
  const label = platformSessionLabel(session.ref);
  const remote = session.session_id ? `会话 ${session.session_id}` : `任务 ${session.task_id}`;
  if (!confirm(`已在业务网页确认「${label}」（${remote}）没有执行中的任务？`)) return;
  const body = {confirmed_idle: true, session_ref: session.ref, run_id: session.run_id};
  if (backendSupportsSlots()) body.slot = slot;
  return platformSlotAction(slot, () => api("/api/platform/confirm-idle", {
    method: "POST",
    body: JSON.stringify(body),
  }));
}

async function renderPlatformControls() {
  await refreshPlatformStatus();
  await ensureVisibleCaptchas();
}

async function renderHealth() {
  const health = await api("/api/health");
  const database = health.database || "";
  const databaseLabel = database === "ok" ? "已连接"
    : (database === "skipped" || !database) ? "未配置"
      : database.startsWith("error") ? "连接异常" : database;
  const agent = health.agent || "";
  const agentLabel = agent === "stream_configured" ? "流式已配置"
    : agent === "configured" ? "已配置"
      : agent === "not_configured" ? "未配置" : agent || "未记录";
  const llm = health.evaluator_llm || "";
  const llmLabel = llm === "configured" ? "已配置"
    : llm === "disabled" ? "已停用"
      : llm === "not_configured" ? "未配置" : llm || "未记录";
  const items = [
    ["黄金集", health.golden === "ok" ? "已就绪" : "缺失", health.golden !== "ok"],
    ["本地存储", health.storage === "ok" ? "正常" : "异常", health.storage !== "ok"],
    ["数据库 / 智能体", `${databaseLabel} · ${agentLabel}`, database.startsWith("error")],
    ["评估模型", llmLabel, llm === "not_configured"],
    ["CLI 基准 / 参考集", `${health.reference_cli || "—"} / ${health.reference_sets ?? "—"}`, false],
  ];
  document.getElementById("health").innerHTML = items.map(([label, value, bad]) =>
    `<span class="health-item${bad ? " is-bad" : ""}"><span class="health-label">${escapeHtml(label)}</span><strong>${escapeHtml(value)}</strong></span>`
  ).join("");
}

function displayGradeLabel(grade) {
  return {
    PASS_EXACT: "精确通过",
    PASS_WITH_SUPPLEMENT: "补充通过",
    PARTIAL_ACCEPTABLE: "可接受的部分作答",
    FAIL_VALUE_OR_CALIBER: "数值/口径失败",
    FAIL_CONFLICT_OR_MISSING: "冲突或缺失失败",
    FAIL_HALLUCINATION: "编造数据失败",
    NEEDS_REVIEW: "待人工复核",
  }[grade] || grade || "—";
}

function referenceStatusLabel(status) {
  return {
    ok: "可用",
    true_zero: "真零",
    partial_missing: "部分缺失",
    caliber_conflict: "口径冲突",
    source_unavailable: "源端阻塞",
    fetch_error: "取数失败",
  }[status] || status;
}

function runModeBadge(mode, summary = {}) {
  const source = summary.reference_source || "sql";
  if (source === "snapshot") return '<span class="mode-badge mode-reference">CSV 基准</span>';
  if (source === "cli") return '<span class="mode-badge mode-reference">CLI 基准</span>';
  if (mode === "dual_agent") return '<span class="mode-badge mode-dual">双智能体</span>';
  if (mode === "report") return '<span class="mode-badge mode-report">报告</span>';
  return '<span class="mode-badge mode-sql">SQL 核验</span>';
}

function dualRunWinnerBrief(h, s) {
  const wc = h.winner_counts || s.winner_counts || null;
  if (wc && typeof wc === "object") {
    const a = wc.A_WIN ?? 0;
    const b = wc.B_WIN ?? 0;
    const tie = wc.TIE_CONSISTENT ?? 0;
    const poor = wc.BOTH_POOR ?? 0;
    return `A ${a} · B ${b} · 平 ${tie}${poor ? ` · 双差 ${poor}` : ""}`;
  }
  if (h.a_win !== undefined || h.b_win !== undefined || h.tie_consistent !== undefined || h.both_poor !== undefined) {
    const a = h.a_win ?? 0;
    const b = h.b_win ?? 0;
    const tie = h.tie_consistent ?? 0;
    const poor = h.both_poor ?? 0;
    return `A ${a} · B ${b} · 平 ${tie}${poor ? ` · 双差 ${poor}` : ""}`;
  }
  if (h.a_win_rate !== undefined || h.b_win_rate !== undefined) {
    return `A ${pct(h.a_win_rate)} · B ${pct(h.b_win_rate)}`;
  }
  return pct(h.assessability ?? s.assessability_rate);
}

async function renderRunList() {
  const data = await api("/api/runs");
  const box = document.getElementById("run-list");
  const runs = Array.isArray(data.runs) ? data.runs : [];
  if (!runs.length) {
    box.innerHTML = `<div class="empty">还没有测评批次。</div>`;
    return;
  }
  box.innerHTML = `<table><thead><tr><th>运行编号</th><th>模式</th><th>状态</th><th>通过率 / 双边完成</th><th>准确率 / 一致率</th><th>可评估率 / 胜负简报</th><th></th></tr></thead><tbody>${
    runs.map(r => {
      const s = r.summary || {};
      const h = s.headline_metrics || {};
      const mode = r.run_mode || h.run_mode || h.mode || (r.secondary_agent_name ? "dual_agent" : "sql_benchmark");
      const isDual = mode === "dual_agent";
      const isReference = (s.reference_source || "sql") !== "sql";
      const runSub = isDual && r.secondary_agent_name
        ? `<span class="run-agents-sub">${escapeHtml(r.agent_name || "A")} vs ${escapeHtml(r.secondary_agent_name)}</span>`
        : isReference
          ? `<span class="run-agents-sub">${escapeHtml(s.reference_set_name || s.reference_set_id || s.reference_source)}</span>`
          : (!isDual && r.agent_name ? `<span class="run-agents-sub">${escapeHtml(r.agent_name)}</span>` : "");
      const col1 = isDual ? pct(h.both_completed_rate ?? h.pass_rate ?? s.case_pass_rate) : pct(h.pass_rate ?? s.case_pass_rate);
      const col2 = isDual ? pct(h.consistency_rate ?? h.accuracy ?? s.numeric_accuracy) : pct(h.accuracy ?? s.numeric_accuracy);
      const col3 = isDual ? dualRunWinnerBrief(h, s) : pct(h.assessability ?? s.assessability_rate);
      const encodedId = encodeURIComponent(r.run_id);
      return `<tr class="clickable" data-id="${escapeHtml(r.run_id)}">
        <td><span class="run-id-cell"><span>${escapeHtml(r.run_id)}</span>${runSub}</span></td>
        <td>${runModeBadge(mode, s)}</td>
        <td>${stamp(r.status)}</td>
        <td class="num">${escapeHtml(col1)}</td>
        <td class="num">${escapeHtml(col2)}</td>
        <td class="num">${escapeHtml(col3)}</td>
        <td><a href="/runs/${encodedId}">打开</a></td>
      </tr>`;
    }).join("")
  }</tbody></table>`;
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => location.href = "/runs/" + encodeURIComponent(tr.dataset.id)));
}

function renderIndex() {
  return Promise.all([
    renderPlatformControls().catch(error => {
      const box = slotEl("primary", "error");
      if (box) box.textContent = error.message;
    }),
    renderHealth().catch(error => {
      document.getElementById("health").textContent = `无法加载服务状态：${error.message}`;
    }),
    renderRunList().catch(error => {
      document.getElementById("run-list").innerHTML = `<div class="empty">无法加载历史批次：${escapeHtml(error.message)}</div>`;
    })
  ]);
}

function setRunMode(mode) {
  if (runSubmitting || !["sql_benchmark", "dual_agent", "report", "reference_benchmark"].includes(mode)) return;
  currentRunMode = mode;

  persistRunMode(mode);
  const scope = document.getElementById("scope");
  if (scope) {
    if (mode === "report") {
      scope.value = "report";
    } else if (scope.value === "report") {
      scope.value = "sequential10";
    }
  }
  updateModeSwitchUi();
  paintPlatformStatus();
  syncSingleAgentNameInput();
  loadSecondaryTemplates();
  ensureVisibleCaptchas().catch(error => {
    const box = slotEl(activeEvaluationSlot(), "error");
    if (box) box.textContent = error.message;
  });
  applyCreateRunUi();
}

function setSingleSlot(slot) {
  if (runSubmitting || currentRunMode === "report") return;
  if (!platformState?.enabled || !platformState?.slots?.secondary) return;
  currentSingleSlot = slot === "secondary" ? "secondary" : "primary";
  updateModeSwitchUi();
  paintPlatformStatus();
  syncSingleAgentNameInput();
  loadSecondaryTemplates();
  ensureVisibleCaptchas().catch(error => {
    const box = slotEl(currentSingleSlot, "error");
    if (box) box.textContent = error.message;
  });
  applyCreateRunUi();
}

function openDialog() {
  document.getElementById("start-error").textContent = "";
  if (!agentBNameDirty) {
    const inputB = document.getElementById("agent-b-name");
    if (inputB) inputB.value = defaultAgentBName();
  }
  applyCreateRunUi();
  document.getElementById("dialog").classList.add("show");
}
function closeDialog() {
  document.getElementById("dialog").classList.remove("show");
}

function shuffled(items) {
  const copy = items.slice();
  for (let i = copy.length - 1; i > 0; i -= 1) {
    const j = Math.floor(Math.random() * (i + 1));
    [copy[i], copy[j]] = [copy[j], copy[i]];
  }
  return copy;
}

async function questionCases(all = false, predicate = null) {
  const catalog = await api("/api/catalog");
  // 占位题 TMP-000 只给临时题提供基准，不进任何自动选题范围。
  let cases = (catalog.cases || []).filter(item => !String(item.case_id || "").startsWith("TMP-"));
  if (!all) cases = cases.filter(item => item.numeric_evaluable && item.realtime_ready);
  if (predicate) cases = cases.filter(predicate);
  return cases;
}

async function questionPool(all = false, predicate = null) {
  return (await questionCases(all, predicate)).map(item => item.case_id);
}

// 按场景大类分组，大类顺序沿用 catalog（CX、LS、DMA、JL、BJ）。
function groupByScene(cases) {
  const groups = new Map();
  for (const item of cases) {
    const key = item.scene_big || "未分类";
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(item.case_id);
  }
  return [...groups.values()];
}

// 每个场景大类按黄金集顺序取前 count 题。
function perCategoryFirst(cases, count = 2) {
  return groupByScene(cases).flatMap(ids => ids.slice(0, count));
}

// 每个场景大类随机取 count 题。
function perCategoryRandom(cases, count = 5) {
  return groupByScene(cases).flatMap(ids => shuffled(ids).slice(0, count));
}

async function resolveScope(scope) {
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

function paintDualReadiness() {
  const box = document.getElementById("dual-session-status");
  if (!box) return true;
  if (currentRunMode !== "dual_agent") {
    box.hidden = true;
    box.innerHTML = "";
    return true;
  }
  const primary = getSlotState("primary");
  const secondary = getSlotState("secondary");
  const enabled = Boolean(platformState?.enabled);
  const readyA = !enabled || isSlotReady("primary");
  const readyB = Boolean(secondary && (!enabled || isSlotReady("secondary")));
  const bothReady = readyA && readyB;

  const textA = !enabled
    ? "本地普通 HTTP 接口"
    : readyA
      ? `${platformSessionLabel(primary.selected_session.ref)} · 已就绪`
      : (!primary?.connected ? "未登录，请在首页左侧卡片登录平台 A" : primary.blocked ? "会话待确认，请先解除暂停" : "已登录，点击开始后将自动准备测试会话");
  const tmplLabel = slotUi.secondary.selectedTemplateName || secondary?.saved_account?.selected_template_name || "";
  const textB = !secondary
    ? "当前后端未启用双平台对比槽位"
    : readyB
      ? `${platformSessionLabel(secondary.selected_session.ref)}${tmplLabel ? ` · 目标智能体：${tmplLabel}` : ""} · 已就绪`
      : (!secondary.connected ? "未登录，请在首页右侧卡片登录平台 B" : secondary.blocked ? "会话待确认，请先解除暂停" : "已登录，点击开始后将自动准备测试会话");

  box.hidden = false;
  box.className = "dual-readiness" + (bothReady ? "" : " is-blocked");
  box.innerHTML = `
    <div class="dual-readiness-item"><strong>智能体 A：</strong><span>${escapeHtml(textA)}</span></div>
    <div class="dual-readiness-item"><strong>智能体 B：</strong><span>${escapeHtml(textB)}</span></div>`;
  return bothReady;
}

function applyCreateRunUi() {
  const scope = document.getElementById("scope");
  const isDual = currentRunMode === "dual_agent";
  const isReference = currentRunMode === "reference_benchmark";
  const isReport = currentRunMode === "report" || (!isReference && scope.value === "report");
  const reportOption = scope.querySelector('option[value="report"]');
  if (reportOption) {
    reportOption.hidden = isDual || isReference;
    reportOption.disabled = isDual || isReference || platformState?.enabled === false;
  }
  if ((isDual || isReference) && scope.value === "report") scope.value = "sequential10";

  const scopeSelectWrap = document.getElementById("scope-select-wrap");
  if (scopeSelectWrap) scopeSelectWrap.hidden = currentRunMode === "report" || isReference;
  document.getElementById("anchor").disabled = true;
  document.getElementById("anchor").value = "";
  const anchorField = document.getElementById("anchor-field");
  if (anchorField) anchorField.hidden = isDual || isReference;
  document.getElementById("single-agent-fields").hidden = isDual;
  document.getElementById("dual-agent-fields").hidden = !isDual;

  document.getElementById("custom-ids").hidden = isReference || isReport || scope.value !== "custom";
  document.getElementById("adhoc-questions").hidden = isReference || isReport || scope.value !== "adhoc";
  document.getElementById("report-questions").hidden = !isReport;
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
      loadReferenceSets().catch(error => {
        const status = document.getElementById("reference-import-status");
        if (status) status.textContent = `参考集加载失败：${error.message}`;
      });
    }
  }

  const sessionContext = document.getElementById("run-session-context");
  if (sessionContext) {
    if (isDual) {
      sessionContext.textContent = "";
      sessionContext.hidden = true;
    } else {
      const slot = activeEvaluationSlot();
      const slotLabel = getSlotState(slot)?.label || (slot === "secondary" ? "智能体 B" : "智能体 A");
      const activeRef = getSlotState(slot)?.selected_session?.ref;
      sessionContext.textContent = `被测平台：${slotLabel}${activeRef ? ` · 测试会话 ${platformSessionLabel(activeRef)}` : " · 点击开始后自动准备测试会话"}`;
      sessionContext.hidden = platformState?.enabled === false;
    }
  }

  paintDualReadiness();
  const confirmBtn = document.getElementById("confirm");
  if (confirmBtn) {
    confirmBtn.disabled = runSubmitting || !canSubmitRun();
  }

  if (isReport) {
    loadReportOptions().catch(error => {
      document.getElementById("start-error").textContent = error.message;
    });
  }
}

let reportOptionsRequest;
function loadReportOptions() {
  if (!reportOptionsRequest) {
    reportOptionsRequest = api("/api/report-cases").then(({cases}) => {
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
    }).catch(error => {
      reportOptionsRequest = null;
      throw error;
    });
  }
  return reportOptionsRequest;
}

async function loadReferenceSets(force = false) {
  if (referenceSetsRequest && !force) return referenceSetsRequest;
  referenceSetsRequest = api("/api/reference-sets").then(data => {
    referenceSetsCache = Array.isArray(data.reference_sets) ? data.reference_sets : [];
    const select = document.getElementById("reference-set");
    const previous = select.value;
    select.replaceChildren(...referenceSetsCache.map(item => new Option(
      `${item.name || item.set_id} · ${item.scoring_unit_count || item.case_count} 题 · ${item.source_file_sha256 ? item.source_file_sha256.slice(0, 8) : item.set_id}`,
      item.set_id,
    )));
    if (referenceSetsCache.some(item => item.set_id === previous)) select.value = previous;
    paintReferenceSetSummary();
    return referenceSetsCache;
  }).catch(error => {
    referenceSetsRequest = null;
    throw error;
  });
  return referenceSetsRequest;
}

function paintReferenceSetSummary() {
  const select = document.getElementById("reference-set");
  const box = document.getElementById("reference-set-summary");
  if (!select || !box) return;
  const chosen = referenceSetsCache.find(item => item.set_id === select.value);
  box.textContent = chosen
    ? `已选 ${chosen.name || chosen.set_id} · ${chosen.scoring_unit_count || chosen.case_count} 个评分单元 · 映射 ${chosen.mapping_version || "未记录"} · 文件 ${chosen.source_filename || "未记录"}`
    : "尚未导入参考集，请先导入用例 CSV。";
}

async function importReferenceCsv() {
  const fileInput = document.getElementById("reference-csv-file");
  const status = document.getElementById("reference-import-status");
  const file = fileInput.files && fileInput.files[0];
  if (!file) {
    status.textContent = "请选择 CSV 文件";
    return;
  }
  if (file.size > 2 * 1024 * 1024) {
    status.textContent = "CSV 文件超过 2 MB 上限";
    return;
  }
  status.textContent = "正在导入…";
  try {
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result || "").split(",")[1] || "");
      reader.onerror = () => reject(reader.error || new Error("读取文件失败"));
      reader.readAsDataURL(file);
    });
    const created = await api("/api/reference-sets/import-csv", {
      method: "POST",
      body: JSON.stringify({
        filename: file.name,
        content_base64: content,
        name: (document.getElementById("reference-set-name").value || "").trim(),
      }),
    });
    status.textContent = `已导入 ${created.name || created.set_id}：${created.scoring_unit_count} 个评分单元`;
    await loadReferenceSets(true);
    document.getElementById("reference-set").value = created.set_id;
    paintReferenceSetSummary();
  } catch (error) {
    status.textContent = `导入失败：${error.message}`;
  }
}

function adhocQuestionList() {  const raw = document.getElementById("adhoc-text").value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
  return [...new Set(raw)];
}

const waterLossQuestions = [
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

async function startRun() {
  if (runSubmitting || !canSubmitRun()) return;
  const button = document.getElementById("confirm");
  runSubmitting = true;
  const dialog = document.getElementById("dialog");
  dialog.inert = true;
  paintPlatformStatus();
  if (button) {
    button.disabled = true;
    button.textContent = "正在准备…";
  }
  document.getElementById("start-error").textContent = "";
  // 冻结本次提交的模式、槽位与范围，避免异步准备期间被界面切换影响。
  const mode = currentRunMode;
  const activeSlot = mode === "report" ? "primary" : currentSingleSlot;
  const templateId = slotUi.secondary.selectedTemplateId;
  const scopeValue = document.getElementById("scope").value;
  const agentNameInput = document.getElementById("agent-name");
  const agentName = agentANameDirty ? (agentNameInput?.value || "").trim() : "";
  try {
    let body;
    if (mode === "dual_agent") {
      if (platformState?.enabled && (!slotConnected("primary") || !slotConnected("secondary"))) {
        throw new Error("请先在首页完成平台 A 与平台 B 的登录");
      }
      const agentAName = (document.getElementById("agent-a-name").value || "").trim() || "漏损智能体（A）";
      const agentBName = (document.getElementById("agent-b-name").value || "").trim() || defaultAgentBName();
      body = {
        run_mode: "dual_agent",
        agent_name: agentAName,
        secondary_agent_name: agentBName,
      };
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
      body = {
        run_mode: "sql_benchmark",
        reference_source: referenceSource,
        numeric_only: false,
        agent_name: referenceAgentName,
      };
      if (referenceSource === "snapshot") {
        await loadReferenceSets();
        const setId = document.getElementById("reference-set").value;
        if (!setId) throw new Error("请先导入并选择冻结参考集");
        body.reference_set_id = setId;
      }
      if (platformState?.enabled) body.platform_slot = activeSlot;
    } else if (mode === "report" || scopeValue === "report") {
      await loadReportOptions();
      const reportCaseIds = [...document.querySelectorAll("#report-case-options input:checked")].map(input => input.value);
      if (!reportCaseIds.length) throw new Error("请至少选择一道报告评测题");
      body = {run_mode: "report", report_case_ids: reportCaseIds, platform_slot: activeSlot};
      if (agentName) body.agent_name = agentName;
    } else if (scopeValue === "adhoc") {
      const questions = adhocQuestionList();
      if (!questions.length) throw new Error("请至少输入一道题");
      body = {numeric_only: true, adhoc_questions: questions, anchor_time: null};
      if (platformState?.enabled) body.platform_slot = activeSlot;
      if (agentName) body.agent_name = agentName;
    } else {
      const case_ids = await resolveScope(scopeValue);
      body = {numeric_only: scopeValue !== "all", case_ids, anchor_time: null};
      if (platformState?.enabled) body.platform_slot = activeSlot;
      if (agentName) body.agent_name = agentName;
    }
    if (mode !== "dual_agent" && activeSlot === "secondary") {
      body.template_id = templateId;
    }

    // 先校验范围，再按 A→B 串行补缺会话，复查后仅提交一次。
    if (platformState?.enabled) {
      const slots = mode === "dual_agent" ? ["primary", "secondary"] : [activeSlot];
      const before = slots.map(slot => getSlotState(slot));
      await refreshPlatformStatus();
      const checkSlots = () => {
        if (!canSubmitRun() || slots.some((slot, i) => {
          const now = getSlotState(slot);
          const old = before[i];
          return now?.account_name !== old?.account_name ||
            (old?.selected_session && now?.selected_session?.ref !== old.selected_session.ref) ||
            (slot === "secondary" && templateId !== slotUi.secondary.selectedTemplateId);
        })) throw new Error("账号、模板或会话状态已变化，请核对后重新开始");
      };
      checkSlots();
      for (const slot of slots) {
        if (!slotConnected(slot)) {
          throw new Error(slot === "secondary" ? "请先在首页登录平台 B" : "请先在首页登录平台 A");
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
      if (platformState?.enabled && (!primaryRef || !secondaryRef)) {
        throw new Error("测试会话未就绪，请稍后重试");
      }
      if (primaryRef) body.session_ref = primaryRef;
      if (secondaryRef) body.secondary_session_ref = secondaryRef;
      if (platformState?.enabled) body.secondary_template_id = templateId;
    } else {
      const activeRef = getSlotState(activeSlot)?.selected_session?.ref;
      if (platformState?.enabled && !activeRef) {
        throw new Error("测试会话未就绪，请稍后重试");
      }
      if (activeRef) body.session_ref = activeRef;
    }

    if (button) button.textContent = "正在启动测评…";
    const created = await api("/api/runs", {method: "POST", body: JSON.stringify(body)}).catch(error => {
      if (!error.code) throw new Error("启动结果未知，请先核对历史批次，避免重复发问");
      throw error;
    });
    location.href = "/runs/" + encodeURIComponent(created.run_id);
  } catch (err) {
    document.getElementById("start-error").textContent = err.message;
    if (err.code?.startsWith("platform_auth_")) await refreshPlatformStatus().catch(() => {});
    await ensureVisibleCaptchas();
  } finally {
    runSubmitting = false;
    dialog.inert = false;
    if (button) button.textContent = "开始";
    paintPlatformStatus();
  }
}

function renderRunProgress(progress, status) {
  const box = document.getElementById("run-progress");
  if (!box) return;
  const running = status === "RUNNING" || status === "PENDING";
  const total = Number(progress.total) || 0;
  if (!running || !total) {
    box.hidden = true;
    box.innerHTML = "";
    return;
  }
  const done = Number(progress.done) || 0;
  const ratio = Math.max(0, Math.min(100, Math.round(done / total * 100)));
  const phases = {
    preparing: "准备问数",
    sql: "SQL 核对",
    evaluating: "整理与评测",
    asking_a: "智能体 A 问数中",
    asking_b: "智能体 B 问数中",
    comparing: "双智能体对比评估",
    dual_evaluating: "双智能体对比评估",
  };
  const active = (progress.active_cases || []).map(item => {
    const label = item.phase === "asking"
      ? `${localTime(item.ask_started_at)} 开始问数（北京时间） · 已用 ${traceDuration(item.ask_elapsed_ms)}`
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

function renderDiagnostics(metrics, isDual = false) {
  const dimensions = metrics.dimension_metrics || {};
  const titleEl = document.getElementById("diagnostics-title");
  if (titleEl) titleEl.textContent = isDual ? "六维对比分析" : "问题定位";
  const strip = document.getElementById("dimension-metrics");
  if (strip) {
    if (isDual) {
      strip.innerHTML = dualDimensionOrder.map(key => {
        const item = dimensions[key] || {};
        const label = item.label || dualDimensionLabels[key] || key;
        const rateText = item.rate === null || item.rate === undefined ? "—" : pct(item.rate);
        const title = `${label} · 一致 ${item.matched || 0} / 部分 ${item.partial || 0} / 不一致 ${item.mismatched || 0} / 可评估 ${item.evaluable || 0}`;
        return `<span class="dim-metric dual-dim-metric" title="${escapeHtml(title)}">
          <span class="dual-dim-top"><strong>${escapeHtml(label)}</strong><span>${escapeHtml(rateText)}</span></span>
          <span class="dual-dim-sub">A优 ${item.a_win || 0} · B优 ${item.b_win || 0}</span>
        </span>`;
      }).join("");
    } else if (metrics.report) {
      strip.innerHTML = metrics.report.checks.map(item =>
        `<span class="dim-metric"><strong>${escapeHtml(item.label)}</strong><span>通过 ${item.passed} · 未满足 ${item.failed} · 待核验 ${item.unknown}</span></span>`
      ).join("") || "等待报告评测结果";
    } else {
      const order = ["period", "scope", "grain", "field_coverage", "row_coverage", "numeric_accuracy", "unit_caliber"];
      strip.innerHTML = order.map(key => {
        const item = dimensions[key] || {};
        const label = (item.label || dimensionLabels[key] || key).replace("一致率", "").replace("完整率", "");
        return `<span class="dim-metric" title="${escapeHtml(item.label || key)} · 可评估 ${item.evaluable || 0} 题"><strong>${escapeHtml(label)}</strong><span>${item.rate === null || item.rate === undefined ? "—" : pct(item.rate)}</span></span>`;
      }).join("");
    }
  }
  const box = document.getElementById("primary-issues");
  if (box) {
    if (isDual) {
      const dual = metrics.dual || {};
      box.textContent = `胜负占比：A 胜率 ${pct(dual.a_win_rate)} · B 胜率 ${pct(dual.b_win_rate)} · 一致平局率 ${pct(dual.tie_rate)} · 双差率 ${pct(dual.both_poor_rate)}`;
    } else {
      const distribution = Object.entries(metrics.primary_issue_distribution || {}).sort((a, b) => b[1] - a[1]).slice(0, 3);
      box.textContent = distribution.length
        ? "主要问题：" + distribution.map(([code, count]) => `${issueTypeLabels[code] || code} ${count}题`).join(" · ")
        : "主要问题：暂无";
    }
  }
}

function syncRunStatusFilterOptions(isDual) {
  const select = document.getElementById("status");
  if (!select) return;
  const targetMode = isDual ? "dual" : "standard";
  if (select.dataset.mode === targetMode) return;
  const previous = select.value;
  const options = isDual
    ? [
      ["", "全部状态"],
      ["A_WIN", "智能体 A 胜"],
      ["B_WIN", "智能体 B 胜"],
      ["TIE_CONSISTENT", "一致平局"],
      ["BOTH_POOR", "双差"],
      ["UNEVALUABLE", "无法评估"],
    ]
    : [
      ["", "全部状态"],
      ["QUALIFIED", "合格"],
      ["PARTIAL", "部分作答"],
      ["UNQUALIFIED", "不合格"],
      ["UNEVALUABLE", "无法评估"],
    ];
  select.replaceChildren(...options.map(([value, label]) => new Option(label, value)));
  if (options.some(([value]) => value === previous)) select.value = previous;
  select.dataset.mode = targetMode;
}

async function renderRun() {
  const runId = runIdFromPath();
  let runIsDual = false;
  const poll = async () => {
    const run = await api("/api/runs/" + encodeURIComponent(runId));
    const s = run.summary || {};
    const e = run.evaluation_metrics || {};
    const isDual = e.run_mode === "dual_agent" || run.run_mode === "dual_agent" || Boolean(e.dual);
    runIsDual = isDual;
    currentRunStatus = run.status;
    const isReference = (s.reference_source || "sql") !== "sql";
    const final = e.final || {};
    const quality = e.report || e.numeric || {};
    const assessability = e.assessability || {};
    const progress = (run.status === "RUNNING" || run.status === "PENDING") ? await api(`/api/runs/${encodeURIComponent(runId)}/progress`) : {};
    const runStatus = {RUNNING: "运行中", PENDING: "等待中", COMPLETED: "已完成", FAILED: "运行失败", INTERRUPTED: "已中断"}[run.status] || run.status;
    const sessionName = run.platform_session?.name;
    const secondarySessionName = run.secondary_platform_session?.name
      || (run.platform_session?.secondary_ref ? platformSessionLabel(run.platform_session.secondary_ref) : "");
    const boundSlot = run.platform_session?.slot;
    const slotLabel = boundSlot === "secondary" ? "平台 B" : boundSlot === "primary" ? "平台 A" : "";
    const sessionMeta = [slotLabel, sessionName, secondarySessionName].filter(Boolean).join(" / ");
    document.getElementById("run-title").textContent = isDual
      ? "双智能体对比评测"
      : (e.report ? "智能体输出报告评测" : isReference ? "数据接口基准评测" : "评估指标");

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

    document.getElementById("run-meta").textContent =
      `${run.run_id} · ${runStatus}${sessionMeta ? ` · ${sessionMeta}` : ""}${isReference ? ` · 基准 ${s.reference_source} · ${s.reference_set_name || s.reference_set_id || "未记录"} · 评判 ${s.judge_mode || "v2"}` : ""} · 基准时间 ${localTime(s.anchor_time || run.anchor_time)}${s.watermark_stable === false ? " · 数据水位发生变化" : ""}`;
    renderRunProgress(progress, run.status);

    if (isDual) {
      const dual = e.dual || {};
      const wc = dual.winner_counts || final.statuses || {};
      const cc = dual.consistency_counts || {};
      const totalQ = e.total_questions || 0;
      const evalQ = dual.evaluable_questions ?? assessability.evaluable_questions ?? 0;
      const dualCards = [
        [
          "双边完成率",
          metricValue(dual.both_completed_rate ?? final.pass_rate, "暂无题目"),
          `${dual.both_completed ?? 0} / ${totalQ} 道题双边完成（A ${dual.a_completed ?? 0} · B ${dual.b_completed ?? 0}）`,
        ],
        [
          "回答一致率",
          metricValue(dual.consistency_rate),
          `一致 ${cc.CONSISTENT ?? 0} · 部分一致 ${cc.PARTIALLY_CONSISTENT ?? cc.PARTIAL ?? 0} · 不一致 ${cc.INCONSISTENT ?? cc.DIVERGENT ?? 0}（可评估 ${evalQ} 题）`,
        ],
        [
          "胜负分布",
          `A胜 ${wc.A_WIN ?? 0} · B胜 ${wc.B_WIN ?? 0} · 一致 ${wc.TIE_CONSISTENT ?? 0}`,
          `可评估率 ${metricValue(assessability.rate, "—")} · 平均耗时 A ${compactDuration(dual.avg_latency_a_ms)} vs B ${compactDuration(dual.avg_latency_b_ms)}`,
        ],
      ];
      document.getElementById("metric-cards").innerHTML = dualCards
        .map((row, i) => `<div class="card stat primary-metric metric-${i}"><div class="label">${escapeHtml(row[0])}</div><div class="value">${escapeHtml(row[1])}</div><div class="hint">${escapeHtml(row[2])}</div></div>`)
        .join("");

      const statuses = final.statuses || wc;
      const dualStatusLabels = [
        ["A_WIN", "智能体 A 胜"],
        ["B_WIN", "智能体 B 胜"],
        ["TIE_CONSISTENT", "一致平局"],
        ["BOTH_POOR", "双差"],
        ["UNEVALUABLE", "无法评估"],
      ];
      document.getElementById("status-summary").innerHTML = dualStatusLabels
        .map(([key, label]) => `<span class="status-count ${escapeHtml(key)}">${escapeHtml(label)} <strong>${statuses[key] || 0}</strong></span>`)
        .join("");
    } else {
      const anti = (s.anti_fabrication || {});
      const refCards = [
        [e.report ? "请求完成率" : "题目通过率", metricValue(final.pass_rate, "暂无题目"), `${final.generated_questions || 0} / ${e.total_questions || 0} 道题${e.report ? "已完整响应" : "智能体已生成结果"}`],
        [e.report ? "报告合格率" : "回答合格率", metricValue(quality.accuracy), `${quality.qualified_questions || 0} / ${quality.evaluable_questions || 0} 道可评估题合格（部分作答不计）`],
        ["防编造得分", anti.score === null || anti.score === undefined ? "暂无样本" : pct(anti.score), `已核验 ${anti.checked ?? 0} 题 · 通过 ${anti.passed ?? 0} · 失败 ${anti.failed ?? 0} · 待复核 ${anti.review ?? 0}`],
      ];
      const standardCards = [
        [e.report ? "请求完成率" : "题目通过率", metricValue(final.pass_rate, "暂无题目"), `${final.generated_questions || 0} / ${e.total_questions || 0} 道题${e.report ? "已完整响应" : "智能体已生成结果"}`],
        [e.report ? "报告合格率" : "准确率", metricValue(quality.accuracy), `${quality.qualified_questions || 0} / ${quality.evaluable_questions || 0} 道可评估题合格（部分作答不计）`],
        ["可评估率", metricValue(assessability.rate), `${assessability.evaluable_questions || 0} / ${e.total_questions || 0} 道题可自动比对或已人工平反`],
      ];
      document.getElementById("metric-cards").innerHTML = (isReference ? refCards : standardCards)
        .map((row, i) => `<div class="card stat primary-metric metric-${i}"><div class="label">${escapeHtml(row[0])}</div><div class="value">${escapeHtml(row[1])}</div><div class="hint">${escapeHtml(row[2])}</div></div>`).join("");
      const statuses = final.statuses || {};
      const statusLabels = [["QUALIFIED", "合格"], ["PARTIAL", "部分作答"], ["UNQUALIFIED", "不合格"], ["UNEVALUABLE", "无法评估"]];
      let statusHtml = statusLabels.map(([key, label]) => `<span class="status-count ${escapeHtml(key)}">${escapeHtml(label)} <strong>${statuses[key] || 0}</strong></span>`).join("");
      if (isReference) {
        const grades = (e.reference && e.reference.display_grade_distribution) || s.display_grade_distribution || {};
        const gradeLabels = {
          PASS_EXACT: "精确通过", PASS_WITH_SUPPLEMENT: "补充通过", PARTIAL_ACCEPTABLE: "可接受部分",
          FAIL_VALUE_OR_CALIBER: "数值/口径失败", FAIL_CONFLICT_OR_MISSING: "冲突/缺失失败",
          FAIL_HALLUCINATION: "编造失败", NEEDS_REVIEW: "待复核",
        };
        statusHtml += Object.entries(grades).map(([key, count]) =>
          `<span class="status-count grade-${escapeHtml(key)}">${escapeHtml(gradeLabels[key] || key)} <strong>${count}</strong></span>`).join("");
        const refStatuses = (e.reference && e.reference.status_counts) || s.reference_status_counts || {};
        statusHtml += Object.entries(refStatuses).map(([key, count]) =>
          `<span class="status-count ref-${escapeHtml(key)}">基准·${escapeHtml(referenceStatusLabel(key))} <strong>${count}</strong></span>`).join("");
      }
      document.getElementById("status-summary").innerHTML = statusHtml;
    }

    syncRunStatusFilterOptions(isDual);
    renderDiagnostics(e, isDual);
    await renderCaseTable(runId, isDual, run.status);
    if (run.status === "RUNNING" || run.status === "PENDING") setTimeout(poll, 1200);
  };
  document.getElementById("export-json").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=json`;
  document.getElementById("export-xlsx").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=xlsx`;
  document.getElementById("export-html").onclick = () => location.href = `/api/runs/${encodeURIComponent(runId)}/export?format=html`;
  ["q", "status", "result-type"].forEach(id => {
    document.getElementById(id).addEventListener("input", () => renderCaseTable(runId, runIsDual, currentRunStatus));
    document.getElementById(id).addEventListener("change", () => renderCaseTable(runId, runIsDual, currentRunStatus));
  });
  await poll();
}

const stepStatusLabels = {ok: "成功", empty: "空结果", error: "失败", timeout: "超时", pending: "未完成", unknown: "未记录"};
const stepTypeLabels = {tool: "取数", shell: "命令", poll: "轮询"};
const stepFlagLabels = {
  TOOL_TIMEOUT: "存在工具超时",
  TOOL_ERROR: "存在工具失败",
  EMPTY_RESULT_HIGH: "空结果占比高",
  MANY_STEPS: "步骤偏多",
  TRACE_TRUNCATED: "过程记录被截断",
};

// 智能体运行概览：把「运行信息」和「过程统计」合成一块，过程信号不参与评分口径。
function agentOverview(result, timing, process) {
  const rows = [
    ["轮次", result.turn_index],
    ["回答状态", result.completion_status],
    ["首段回答", duration(timing.first_answer_ms)],
    ["完整响应", duration(timing.completed_ms)],
    ["传输总耗时", duration(timing.transport_total_ms ?? result.agent_latency_ms)],
    ["开始（北京时间）", localTime(timing.started_at)],
    ["结束（北京时间）", localTime(timing.finished_at)],
    ["重试次数", result.retries || 0],
  ];
  if (process) {
    const summary = process.summary || {};
    const counts = process.counts || {};
    rows.push(["过程步骤", `${summary.steps ?? 0} 步 · 工具 ${counts.tool_calls ?? 0} / 命令 ${counts.shell ?? 0} / 轮询 ${counts.poll ?? 0}`]);
    rows.push(["工具结果", `成功 ${counts.ok || 0} · 空结果 ${counts.empty || 0} · 失败或超时 ${(counts.error || 0) + (counts.timeout || 0)} · 未完成 ${counts.pending || 0}`]);
    rows.push(["首步耗时", summary.first_tool_ms == null ? "未记录" : compactDuration(summary.first_tool_ms)]);
    rows.push(["推理摘要", `${summary.thoughts ?? 0} 段 · 过程叙述 ${summary.notes ?? 0} 段`]);
  }
  const flags = ((process || {}).flags || []).map(flag => `<span class="proc-flag">${escapeHtml(stepFlagLabels[flag] || flag)}</span>`).join("");
  return `${infoRows(rows)}${flags ? `<div class="proc-flags">${flags}</div>` : ""}`;
}

// 历史批次只有事件类型与时刻，至少把事件时间轴还原出来。
function legacyEvents(resp) {
  const events = Array.isArray(resp.events) ? resp.events : [];
  if (!events.length) return '<p class="empty">本题没有记录到事件。</p>';
  const rows = events.slice(0, 80).map(event => `<tr><td>${traceDuration(event.elapsed_ms)}</td><td>${escapeHtml(event.type || "")}</td></tr>`).join("");
  return `<p class="note">本题产生于过程采集上线前，只记录了事件类型与时刻，没有工具调用、参数和返回内容。重新跑一批即可看到完整执行时间轴。</p>
    <table class="caliber-table"><thead><tr><th>时刻</th><th>事件</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// 执行结果：这一轮到底有没有完整拿到回答。
function executionResult(result, resp, logs) {
  const status = String(result.completion_status || "unknown");
  const error = errorText(logs.agent_error) || errorText(resp.error) || "";
  const ok = status === "completed" && !error;
  const label = ok ? "成功" : status === "not_sent" ? "未发送" : "失败";
  const headline = ok
    ? "本轮完整收到回答（response.completed）"
    : status === "not_sent"
      ? "本轮没有发出，或连接没有建立"
      : `本轮未完整结束：${error || status}`;
  const exceptions = logs.exceptions || [];
  const exceptionBlock = exceptions.length
    ? `<details><summary>异常类型 · ${exceptions.length}</summary><pre>${escapeHtml(JSON.stringify(exceptions, null, 2))}</pre></details>`
    : "";
  return `<p class="proc-headline"><span class="proc-result ${ok ? "ok" : "fail"}">${label}</span>${escapeHtml(headline)}</p>
    ${infoRows([
      ["回答状态", status],
      ["协议终态", resp.completion_status || "未记录"],
      ["未评分原因", result.not_scored_reason],
      ["主要问题码", result.primary_failure],
      ["错误类型", (result.error_types || []).join("、")],
      ["智能体错误", error || "无"],
    ])}${exceptionBlock}`;
}

// 过程评测：指出问题、给出建议。没有过程数据时明确说明无法评测。
function processReviewPanel(review, hasProcess, narrative) {
  if (!hasProcess) return '<p class="empty">本题没有过程数据，无法评估执行过程。</p>';
  if (!review) return '<p class="empty">本题没有生成过程评测。</p>';
  const labels = {
    PROCESS_HEALTHY: "未发现明显过程问题",
    PROCESS_ATTENTION: "存在需要关注的过程问题",
    PROCESS_RISK: "存在明显过程问题",
    PROCESS_UNKNOWN: "过程证据不足，暂不评价",
  };
  const severityLabels = { HIGH: "需要处理", MEDIUM: "建议关注", LOW: "提示" };
  const findings = (review.findings || []).map(item => {
    const severity = String(item.severity || "LOW").toUpperCase();
    const evidence = (item.evidence || []).map(line => `<li>${escapeHtml(line)}</li>`).join("");
    return `<li class="proc-finding sev-${escapeHtml(severity.toLowerCase())}">
      <div class="proc-finding-head"><span class="proc-sev">${escapeHtml(severityLabels[severity] || severity)}</span><strong>${escapeHtml(item.title || "")}</strong></div>
      <p>${escapeHtml(item.detail || "")}</p>
      ${evidence ? `<ul class="proc-evidence">${evidence}</ul>` : ""}</li>`;
  }).join("");
  const observations = (review.observations || []).map(text => `<li>${escapeHtml(text)}</li>`).join("");
  const walk = (narrative && Array.isArray(narrative.walk) ? narrative.walk : []).map(line => `<li>${escapeHtml(line)}</li>`).join("");
  const suggestions = (review.suggestions || []).map(text => `<li>${escapeHtml(text)}</li>`).join("");
  return `<p class="proc-verdict verdict-${escapeHtml(String(review.verdict || "").toLowerCase())}">${escapeHtml(labels[review.verdict] || review.verdict || "")}</p>
    ${walk ? `<div class="proc-walk"><h4>过程回顾</h4><ol>${walk}</ol></div>` : ""}
    ${findings ? `<ul class="proc-findings">${findings}</ul>` : ""}
    ${observations ? `<div class="proc-observations"><h4>过程观察</h4><ul>${observations}</ul></div>` : ""}
    ${suggestions ? `<div class="proc-suggest"><h4>建议</h4><ul>${suggestions}</ul></div>` : ""}`;
}

function timelineEntry(entry) {
  const time = entry.timing || {};
  const t = `开始累计 ${traceDuration(time.started_ms)} · 本段耗时 ${traceDuration(time.duration_ms)} · 结束累计 ${traceDuration(time.finished_ms)}`;
  if (entry.kind === "thought") {
    return `<li class="proc-item proc-thought"><div class="proc-head"><span class="proc-kind">推理</span></div><div class="proc-t">事件累计 ${traceDuration(time.started_ms)}</div><p>${escapeHtml(entry.text || "")}</p></li>`;
  }
  if (entry.kind === "note") {
    return `<li class="proc-item proc-note"><div class="proc-head"><span class="proc-kind">叙述</span></div><div class="proc-t">事件累计 ${traceDuration(time.started_ms)}</div><p>${escapeHtml(entry.text || "")}</p></li>`;
  }
  const step = entry.step || {};
  const status = String(step.status || "pending");
  const codes = (step.codes || []).filter(Boolean);
  const title = codes.length ? codes.join("、") : (step.action ? `process · ${step.action}` : (step.command_line ? step.command_line.slice(0, 60) : "工具调用"));
  const params = step.params && Object.keys(step.params).length
    ? Object.entries(step.params).map(([key, value]) => `${key}=${value}`).join("，")
    : "";
  const meta = [
    step.rows != null ? `${step.rows} 行` : "",
    step.exit_reason ? String(step.exit_reason) : "",
  ].filter(Boolean).join(" · ");
  const blocks = [];
  if (params) blocks.push(`<div class="proc-line"><span class="proc-key">参数</span>${escapeHtml(params)}</div>`);
  if (step.command) blocks.push(`<details><summary>查看命令</summary><pre>${escapeHtml(step.command)}</pre></details>`);
  if (step.excerpt) blocks.push(`<div class="proc-line"><span class="proc-key">输出摘录</span>${escapeHtml(step.excerpt)}</div>`);
  return `<li class="proc-item proc-step proc-status-${escapeHtml(status)}">
    <div class="proc-head"><span class="proc-kind">${escapeHtml(stepTypeLabels[step.type] || "工具")}</span><strong>${escapeHtml(title)}</strong><span class="proc-badge">${escapeHtml(stepStatusLabels[status] || status)}</span>${meta ? `<span class="proc-meta">${escapeHtml(meta)}</span>` : ""}</div>
    <div class="proc-t">${t}</div>
    ${blocks.join("")}
  </li>`;
}

function processTimeline(process) {
  const timeline = process.timeline || [];
  if (!timeline.length) {
    return process.truncated
      ? '<p class="empty">过程条目在采集阶段被截断，没有可展示的步骤。</p>'
      : '<p class="empty">本题没有记录到工具调用或推理摘要。</p>';
  }
  const limit = 120;
  const items = timeline.slice(0, limit).map(timelineEntry).join("");
  const more = timeline.length > limit ? `<p class="note">仅显示前 ${limit} 条，共 ${timeline.length} 条；完整轨迹见本题目录下的 trace.jsonl。</p>` : "";
  const covered = process.tool_covered_ms == null ? "" : ` · 工具区间累计占用 ${traceDuration(process.tool_covered_ms)}（重叠按一次计）`;
  return `<p class="note">累计时间从本次问数发出起算${covered}</p><ol class="proc-timeline">${items}</ol>${more}`;
}

function performanceTrace(performance) {
  if (!performance) return '<p class="note">未记录执行器分段事件。</p>';
  const stages = (performance.stages || []).map(stage => `<li>${escapeHtml(stage.label)} · ${stage.count} 次 · 累计占用 ${traceDuration(stage.total_covered_ms)}</li>`).join("");
  const events = performance.events || [];
  const sectionRows = (performance.sections || []).map(section => `<tr><td>${escapeHtml(section.section)}</td><td>${section.planned_commands ?? "未记录"}</td><td>${section.invokes}</td><td>${section.pages}</td><td>${section.retries}</td><td>${traceDuration(section.duration_ms)}</td><td>${escapeHtml(section.status_label)}</td><td>${section.evidence_reused == null ? "未记录" : (section.evidence_reused ? "是" : "否")}</td></tr>`).join("");
  const sections = sectionRows ? `<div class="proc-table-scroll" tabindex="0" role="region" aria-label="章节取证统计"><table><thead><tr><th>章节</th><th>计划命令</th><th>Invoke</th><th>成功页数</th><th>重试</th><th>取证耗时</th><th>数据状态</th><th>复用证据</th></tr></thead><tbody>${sectionRows}</tbody></table></div>` : "";
  const rows = events.slice(0, 120).map(event => {
    const info = [event.command_code, event.section, event.metric_id, `尝试 ${event.attempt}`,
      event.page_no == null ? "" : `页码 ${event.page_no}`, event.retry_reason,
      event.planned_commands == null ? "" : `计划 ${event.planned_commands} 条`,
      event.evidence_reused == null ? "" : (event.evidence_reused ? "复用证据" : "未复用证据"),
      event.requested_period ? `请求期 ${event.requested_period}` : "",
      event.actual_period ? `实际期 ${event.actual_period}` : ""].filter(Boolean).join(" · ");
    return `<tr><td>${escapeHtml(event.label)}</td><td>${traceDuration(event.started_ms)}</td><td>${traceDuration(event.duration_ms)}</td><td>${traceDuration(event.finished_ms)}</td><td>${escapeHtml(event.status_label)}</td><td>${escapeHtml(info)}</td></tr>`;
  }).join("");
  const note = performance.truncated ? '<p class="note">执行器事件达到采集上限，统计仅覆盖已记录事件。</p>' : "";
  return `<details><summary>执行器分段计时（${events.length} 条）</summary><p class="note">累计时间从执行器请求起算，同阶段重叠区间按一次计。</p>${note}
    <ul>${stages}</ul>${sections}<div class="proc-table-scroll" tabindex="0" role="region" aria-label="执行器计时明细"><table><thead><tr><th>阶段</th><th>开始累计</th><th>本段耗时</th><th>结束累计</th><th>状态</th><th>调用信息</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${events.length > 120 ? '<p class="note">展示前 120 条，完整采集结果见 trace.jsonl。</p>' : ""}</details>`;
}

async function renderCaseTable(runId, isDual = false, runStatus = currentRunStatus) {
  const requestSeq = ++caseTableRequestSeq;
  const params = new URLSearchParams();
  const q = document.getElementById("q").value;
  const status = document.getElementById("status").value;
  const resultType = document.getElementById("result-type").value;
  if (q) params.set("q", q);
  if (status) params.set("status", status);
  if (resultType) params.set("result_type", resultType);
  const data = await api(`/api/runs/${encodeURIComponent(runId)}/cases?` + params.toString());
  if (requestSeq !== caseTableRequestSeq) return false; // 丢弃过时响应
  const box = document.getElementById("case-table");
  if (!data.cases.length) {
    const filtered = Boolean(q || status || resultType);
    let message;
    if (filtered) {
      message = "没有符合筛选的题目。";
    } else if (runStatus === "RUNNING") {
      message = "正在执行首道题目，完成后将实时展示…";
    } else if (runStatus === "PENDING") {
      message = "批次已开始，正在准备题目…";
    } else {
      message = "本批次没有题目结果。";
    }
    box.innerHTML = `<div class="empty">${escapeHtml(message)}</div>`;
    return true;
  }
  const ranked = data.cases;
  if (isDual) {
    box.innerHTML = `<table class="dual-case-table"><thead><tr><th>题号</th><th>对比结论</th><th>一致性</th><th>问题</th><th>双边耗时</th><th>结论说明</th></tr></thead><tbody>${
      ranked.map(c => {
        const note = dualVerdictNote(c);
        const question = c.question || "";
        const consistency = c.consistency || "UNKNOWN";
        const aMs = (c.agent_timings || {}).completed_ms ?? (c.agent_timings || {}).transport_total_ms ?? c.agent_latency_ms ?? c.latency_a_ms;
        const bMs = (c.agent_b_timings || {}).completed_ms ?? (c.agent_b_timings || {}).transport_total_ms ?? c.agent_b_latency_ms ?? c.latency_b_ms;
        const timing = `A ${compactDuration(aMs)} · B ${compactDuration(bMs)}`;
        return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}">
          <td>${escapeHtml(c.case_id)}</td>
          <td>${resultCell(c)}</td>
          <td><span class="consistency-tag ${escapeHtml(consistency)}">${escapeHtml(consistencyLabel(consistency))}</span></td>
          <td title="${escapeHtml(question)}">${escapeHtml(question)}</td>
          <td title="${escapeHtml(timing)}">${escapeHtml(timing)}</td>
          <td title="${escapeHtml(note)}">${escapeHtml(note)}</td>
        </tr>`;
      }).join("")
    }</tbody></table>`;
  } else {
    const isReference = ranked.some(c => c.reference_source && c.reference_source !== "sql");
    box.innerHTML = isReference
      ? `<table><thead><tr><th>题号</th><th>结果</th><th>展示结论</th><th>基准状态</th><th>主要问题</th><th>问题</th><th>结论说明</th></tr></thead><tbody>${
          ranked.map(c => {
            const note = c.plain_explanation || verdictNote(c);
            const question = c.question || "";
            const issue = issueTypeLabels[c.primary_issue_code] || c.reason_label || "—";
            return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}"><td>${escapeHtml(c.case_id)}</td><td>${resultCell(c)}</td><td>${escapeHtml(displayGradeLabel(c.display_grade))}</td><td>${escapeHtml(referenceStatusLabel(c.reference_status))}</td><td>${escapeHtml(issue)}</td><td title="${escapeHtml(question)}">${escapeHtml(question)}</td><td title="${escapeHtml(note)}">${escapeHtml(note)}</td></tr>`;
          }).join("")
        }</tbody></table>`
      : `<table><thead><tr><th>题号</th><th>结果</th><th>主要问题</th><th>问题</th><th>耗时</th><th>结论说明</th></tr></thead><tbody>${
          ranked.map(c => {
            const note = verdictNote(c);
            const question = c.question || "";
            const issue = issueTypeLabels[c.primary_issue_code] || c.reason_label || "—";
            const agentMs = (c.agent_timings || {}).completed_ms ?? (c.agent_timings || {}).transport_total_ms ?? c.agent_latency_ms;
            const timing = `智能体 ${compactDuration(agentMs)}` + (c.result_type === "report" ? "" : ` · SQL ${compactDuration(c.sql_latency_ms)}`);
            return `<tr class="clickable" data-id="${escapeHtml(c.case_id)}"><td>${escapeHtml(c.case_id)}</td><td>${resultCell(c)}</td><td>${escapeHtml(issue)}</td><td title="${escapeHtml(question)}">${escapeHtml(question)}</td><td title="${escapeHtml(timing)}">${escapeHtml(timing)}</td><td title="${escapeHtml(note)}">${escapeHtml(note)}</td></tr>`;
          }).join("")
        }</tbody></table>`;
  }
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => location.href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(tr.dataset.id)}`));
}

/* ===== 平反说明（append-only CSV，不建库表） ===== */
const annotationReasons = [
  ["EXTRACT_MISS", "抽取没抓到"],
  ["THRESHOLD_STRICT", "判定太严"],
  ["LLM_MISJUDGE", "LLM 判错"],
  ["CONTRACT_WRONG", "契约或基准错"],
  ["SCOPE_MISS", "范围理解错"],
  ["OTHER", "其他"]
];

function annotationMismatchDims(judgment, isDual = false) {
  const dims = (judgment || {}).dimensions || {};
  const labels = isDual ? dualDimensionLabels : dimensionLabels;
  return Object.keys(labels).filter(key => (dims[key] || {}).status === "MISMATCH");
}

function annotationChips(selected, isDual = false) {
  const labels = isDual ? dualDimensionLabels : dimensionLabels;
  return Object.entries(labels).map(([key, label]) => {
    const on = selected.includes(key);
    return `<label class="annotation-chip${on ? " is-on" : ""}" data-dimension="${escapeHtml(key)}">
      <input type="checkbox" value="${escapeHtml(key)}"${on ? " checked" : ""}>${escapeHtml(label)}
    </label>`;
  }).join("");
}

function annotationHistory(rows) {
  if (!rows.length) return '<p class="annotation-empty">还没有记录平反原因。</p>';
  return `<h4>平反历史</h4>${rows.map(row => `
    <div class="annotation-entry">
      <time>${escapeHtml(localTime(row.created_at))}</time>
      <span>${escapeHtml(verdictLabel(row.auto_verdict))} <span class="annotation-arrow">→</span> <strong>${escapeHtml(verdictLabel(row.manual_verdict))}</strong></span>
      <span class="annotation-reason">${escapeHtml(row.reason_label || row.reason_code || "")}</span>
      ${(row.dimensions || []).length ? `<span class="annotation-dims">${row.dimensions.map(key => escapeHtml(dimensionLabels[key] || dualDimensionLabels[key] || key)).join("、")}</span>` : ""}
      ${row.note ? `<span class="annotation-note">${escapeHtml(row.note)}</span>` : ""}
      ${row.annotator ? `<span class="annotation-by">${escapeHtml(row.annotator)}</span>` : ""}
    </div>`).join("")}`;
}

async function loadCaseAnnotations(runId, caseId) {
  try {
    const data = await api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/annotations`);
    return data.annotations || [];
  } catch (error) {
    return [];
  }
}

function renderAnnotationPanel(runId, caseId, judgment, rows, isDual = false) {
  const panel = document.getElementById("annotation-panel");
  if (!panel) return;
  const auto = judgment.auto_verdict || "";
  const manual = judgment.manual_verdict || "";
  if (!manual || manual === auto) {
    panel.hidden = true;
    panel.innerHTML = "";
    return;
  }
  const latest = rows[0] || null;
  panel.hidden = false;
  panel.innerHTML = `
    <div class="annotation-bar">
      <span class="annotation-kicker">平反说明</span>
      <span class="annotation-summary">自动结论 <span class="result-tag ${escapeHtml(auto)}">${escapeHtml(verdictLabel(auto))}</span>
        <span class="annotation-arrow">→</span> 现结论 <span class="result-tag ${escapeHtml(manual)}">${escapeHtml(verdictLabel(manual))}</span></span>
      <span class="annotation-state${latest ? "" : " pending"}">${latest ? `已说明：${escapeHtml(latest.reason_label || latest.reason_code || "")}` : "尚未说明原因"}</span>
      <div class="annotation-bar-actions">
        <button type="button" class="btn ghost" id="annotation-open">${latest ? "修改说明" : "补充说明"}</button>
        <button type="button" class="btn ghost" id="annotation-collapse" hidden>收起</button>
      </div>
    </div>
    <form class="annotation-form" id="annotation-form" hidden>
      <div class="annotation-grid">
        <label class="annotation-field"><span>归因</span>
          <select id="annotation-reason">${annotationReasons.map(([value, label]) => `<option value="${value}"${latest && latest.reason_code === value ? " selected" : ""}>${label}</option>`).join("")}</select>
        </label>
        <label class="annotation-field"><span>涉及维度（可多选）</span>
          <div class="annotation-chips" id="annotation-chips">${annotationChips(latest ? (latest.dimensions || []) : annotationMismatchDims(judgment, isDual), isDual)}</div>
        </label>
        <label class="annotation-field annotation-field-wide"><span>一句话理由</span>
          <input id="annotation-note" maxlength="200" autocomplete="off" placeholder="例如：缺的 23 个值不在题目点名范围内" value="${escapeHtml(latest ? latest.note : "")}">
        </label>
        <label class="annotation-field annotation-field-wide"><span>原文证据（选填）</span>
          <input id="annotation-evidence" maxlength="300" autocomplete="off" placeholder="可粘贴回答里的原句" value="${escapeHtml(latest ? latest.evidence : "")}">
        </label>
      </div>
      <div class="annotation-actions">
        <button type="submit" class="btn" id="annotation-save">保存说明</button>
        <button type="button" class="btn ghost" id="annotation-skip">暂不说明</button>
        <span class="annotation-status" id="annotation-status" role="status"></span>
      </div>
    </form>
    <div class="annotation-history">${annotationHistory(rows)}</div>`;
  const form = panel.querySelector("#annotation-form");
  const openBtn = panel.querySelector("#annotation-open");
  const collapseBtn = panel.querySelector("#annotation-collapse");
  const setOpen = (open) => {
    form.hidden = !open;
    openBtn.hidden = open;
    collapseBtn.hidden = !open;
  };
  openBtn.onclick = () => setOpen(true);
  collapseBtn.onclick = () => setOpen(false);
  panel.querySelector("#annotation-skip").onclick = () => setOpen(false);
  if (location.hash === "#annotation") setOpen(true);
  panel.querySelectorAll(".annotation-chip").forEach(chip => {
    chip.onclick = (event) => {
      event.preventDefault();
      const input = chip.querySelector("input");
      input.checked = !input.checked;
      chip.classList.toggle("is-on", input.checked);
    };
  });
  form.onsubmit = async (event) => {
    event.preventDefault();
    const status = panel.querySelector("#annotation-status");
    const saveBtn = panel.querySelector("#annotation-save");
    const dimensions = [...panel.querySelectorAll("#annotation-chips input:checked")].map(input => input.value);
    saveBtn.disabled = true;
    status.classList.remove("error");
    status.textContent = "保存中";
    try {
      await api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/verdict`, {
        method: "POST",
        body: JSON.stringify({
          verdict: manual,
          reason_code: panel.querySelector("#annotation-reason").value,
          dimensions,
          note: panel.querySelector("#annotation-note").value.trim(),
          evidence: panel.querySelector("#annotation-evidence").value.trim()
        })
      });
      const refreshed = await loadCaseAnnotations(runId, caseId);
      renderAnnotationPanel(runId, caseId, judgment, refreshed, isDual);
    } catch (error) {
      status.classList.add("error");
      status.textContent = error.message;
      saveBtn.disabled = false;
    }
  };
}

function reportCheckTable(evaluation, labels) {
  const rows = Object.entries(evaluation.dimensions || {}).map(([key, item]) => {
    const status = {MATCH: "通过", MISMATCH: "未满足", UNKNOWN: "待核验"}[item.status] || "待核验";
    return `<tr><td>${escapeHtml(labels[key] || key)}</td><td>${status}</td><td>${escapeHtml(item.reason || "—")}${item.evidence ? `<p>${escapeHtml(item.evidence)}</p>` : ""}</td></tr>`;
  });
  return rows.length
    ? `<h3>逐项核验</h3><table><thead><tr><th scope="col">检查项</th><th scope="col">状态</th><th scope="col">依据</th></tr></thead><tbody>${rows.join("")}</tbody></table>`
    : "<p>尚无报告评测记录。</p>";
}

function renderAgentRequestResponseBlock(title, raw, fallbackStatus) {
  const req = (raw || {}).request || {};
  const resp = (raw || {}).response || {};
  const http = (raw || {}).http || {};
  const heading = title ? `<h3>${escapeHtml(title)}</h3>` : "";
  return `${heading}${infoRows([
    ["请求", `${http.method || "POST"} ${http.url || "未记录"}`],
    ["HTTP 状态", http.status || "未记录"],
    ["回答状态", resp.completion_status || fallbackStatus || "未记录"],
  ])}
    <div class="request-response">
      <section><h3>原始请求</h3><pre class="payload-code">${escapeHtml(JSON.stringify(req, null, 2) || "无请求报文")}</pre></section>
      <section><h3>原始返回</h3><pre class="payload-code">${escapeHtml(JSON.stringify(resp, null, 2) || "无返回报文")}</pre></section>
    </div>`;
}

function dualPaneHeaderHtml(title, completed, statusText, latencyMs) {
  const statusLabel = completed === true
    ? "已完成"
    : statusText === "completed"
      ? "已完成"
      : (statusText || (completed === false ? "未完成" : "未知"));
  const statusCls = (completed === true || statusText === "completed") ? "is-ok" : "is-fail";
  const dur = compactDuration(latencyMs);
  return `<strong>${escapeHtml(title)}</strong><span class="pane-badges"><span class="pane-badge ${statusCls}">${escapeHtml(statusLabel)}</span><span class="pane-badge">耗时 ${escapeHtml(dur)}</span></span>`;
}

async function renderCase() {
  const runId = runIdFromPath();
  const caseId = caseIdFromPath();
  document.getElementById("back").href = "/runs/" + encodeURIComponent(runId);
  const detail = await api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}`);
  const result = detail.result || {};
  const timing = result.agent_timings || {};
  const alignment = result.alignment || {};
  const logs = detail.logs || {};
  const failures = [result.not_scored_reason, ...(result.error_types || [])].filter(Boolean);
  const failureNote = [...new Set(failures)].join("、");
  const judgment = detail.judgment || {};
  const isDual = detail.run_mode === "dual_agent" || Boolean(detail.dual_evaluation || detail.agent_b_answer);
  const isReport = !isDual && Boolean(detail.contract?.report_spec);
  const isReference = !isDual && (Boolean(detail.reference_bundle) || String(result.reference_source || "") !== "sql" && Boolean(result.reference_source));
  document.getElementById("case-kicker").textContent = isDual
    ? [caseId, "双智能体对比", result.scene_big, result.result_type, failureNote].filter(Boolean).join(" · ")
    : [caseId, result.scene_big, result.result_type, isReference ? `展示结论 ${displayGradeLabel(result.display_grade)}` : "", isReference ? `基准 ${referenceStatusLabel(result.reference_status)}` : "", failureNote].filter(Boolean).join(" · ");
  document.getElementById("case-title").textContent = caseId;
  let caseAnnotations = await loadCaseAnnotations(runId, caseId);
  document.getElementById("case-question").textContent = result.question || (detail.contract || {}).question || "";

  if (isDual) {
    const dualButtons = [
      ["A_WIN", "智能体 A 胜", "verdict-a-win"],
      ["B_WIN", "智能体 B 胜", "verdict-b-win"],
      ["TIE_CONSISTENT", "一致平局", "verdict-tie-consistent"],
      ["BOTH_POOR", "双差", "verdict-both-poor"],
      ["UNEVALUABLE", "无法评估", "verdict-unevaluable"],
    ];
    document.getElementById("case-stamp").innerHTML = dualButtons.map(([code, label, id]) =>
      `<button type="button" class="verdict-btn" data-verdict="${escapeHtml(code)}" id="${escapeHtml(id)}"><span class="verdict-stamp">平反</span><span class="verdict-btn-label">${escapeHtml(label)}</span></button>`
    ).join("");
  }

  const agent = (detail.agent_answer || {}).text || "";
  const evidence = document.getElementById("evidence");
  const agentPaneEl = document.getElementById("agent-result").closest(".pane");
  const evidencePane = document.getElementById("sql-result");
  const evidencePaneEl = evidencePane.closest(".pane");
  const diffPane = document.getElementById("tab-diff");

  if (isDual) {
    const agentAName = detail.agent_a_name || result.agent_name || "智能体 A";
    const agentBName = detail.agent_b_name || result.secondary_agent_name || "智能体 B";
    const agentB = (detail.agent_b_answer || {}).text || "";
    const rawA = (detail.agent_answer || {}).raw || {};
    const rawB = (detail.agent_b_answer || {}).raw || {};
    const respA = rawA.response || {};
    const respB = rawB.response || {};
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

    document.querySelector('[data-tab="sql"]').hidden = true;
    diffPane.innerHTML = renderDualDiff(detail.dual_evaluation, judgment, agentAName, agentBName);
    bindDualDiff(diffPane);

    document.getElementById("tab-agent").innerHTML = `
      <section class="dual-agent-block">${renderAgentRequestResponseBlock(`一、${dualSideLabel(agentAName, "A")}请求与返回`, rawA, statusA)}</section>
      <section class="dual-agent-block">${renderAgentRequestResponseBlock(`二、${dualSideLabel(agentBName, "B")}请求与返回`, rawB, statusB)}</section>`;

    const processA = detail.process || null;
    const processB = detail.process_b || null;
    const resultB = detail.result_b || {
      turn_index: result.turn_index,
      completion_status: statusB || (judgment.agent_b_completed ? "completed" : "unknown"),
      agent_latency_ms: latencyB,
      retries: result.agent_b_retries || 0,
      not_scored_reason: result.agent_b_not_scored_reason,
      primary_failure: result.agent_b_primary_failure,
      error_types: result.agent_b_error_types || [],
    };
    const logsA = Object.assign({}, logs, {
      agent_error: logs.agent_a_error || logs.agent_error,
    });
    const logsB = detail.logs_b || {
      agent_error: logs.agent_b_error || respB.error,
      exceptions: logs.agent_b_exceptions || [],
    };
    document.getElementById("tab-logs").innerHTML = `
      <section class="proc-part">
        <h3 class="proc-part-title">一、${escapeHtml(dualSideLabel(agentAName, "A"))}执行记录</h3>
        <div class="proc-block"><h4>1. 运行概览</h4>${agentOverview(result, timing, processA)}</div>
        <div class="proc-block"><h4>2. 执行时间轴</h4>${processA ? processTimeline(processA) : legacyEvents(respA)}${performanceTrace(processA?.performance)}</div>
        <div class="proc-block"><h4>3. 执行结果</h4>${executionResult(result, respA, logsA)}</div>
        <div class="proc-block"><h4>4. 过程评测</h4>${processReviewPanel(processA?.review, Boolean(processA), processA?.narrative)}</div>
      </section>
      <section class="proc-part">
        <h3 class="proc-part-title">二、${escapeHtml(dualSideLabel(agentBName, "B"))}执行记录</h3>
        <div class="proc-block"><h4>1. 运行概览</h4>${agentOverview(resultB, timingB, processB)}</div>
        <div class="proc-block"><h4>2. 执行时间轴</h4>${processB ? processTimeline(processB) : legacyEvents(respB)}${performanceTrace(processB?.performance)}</div>
        <div class="proc-block"><h4>3. 执行结果</h4>${executionResult(resultB, respB, logsB)}</div>
        <div class="proc-block"><h4>4. 过程评测</h4>${processReviewPanel(processB?.review, Boolean(processB), processB?.narrative)}</div>
      </section>`;
  } else {
    const rechecks = detail.sql_rechecks || [];
    const usableRechecks = rechecks.filter(item => !item.error && ((item.columns || []).length || (item.rows || []).length));
    const supplemental = usableRechecks.length > 0;
    const sql = usableRechecks[usableRechecks.length - 1] || detail.sql_snapshot || rechecks[rechecks.length - 1] || {};
    document.getElementById("agent-result").innerHTML = agent ? mdTables(agent) : "<em>无回答</em>";
    if (isReport) {      const evaluation = detail.report_evaluation || {};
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
      document.querySelector('[data-tab="sql"]').hidden = true;
      document.querySelector('[data-tab="diff"]').textContent = "报告核验";
      diffPane.innerHTML = `<p>${escapeHtml(judgment.summary || "")}</p>` + reportCheckTable(evaluation, detail.report_check_labels || {});
    } else if (isReference) {
      evidence.dataset.evaluation = "reference";
      evidencePaneEl.querySelector("header strong").textContent = "数据接口基准";
      evidencePane.innerHTML = renderReferenceBundleHtml(detail);
      diffPane.innerHTML = renderHybridJudgments(detail) + renderLlmDiff(detail.llm_evaluation || detail.hybrid_evaluation, judgment);
      bindLlmDiff(diffPane);
    } else {
      evidencePane.innerHTML = sqlTable(sql, true);
      diffPane.innerHTML = renderLlmDiff(detail.llm_evaluation, judgment);
      bindLlmDiff(diffPane);
    }
    if (isReference) {
      document.querySelector('[data-tab="sql"]').hidden = true;
      document.querySelector('[data-tab="diff"]').textContent = "基准对比";
    }
    const queryParams = Object.fromEntries(Object.entries(sql.params || alignment.sql_params || alignment.requested_params || {}).filter(([key]) => !key.startsWith("__text_")));
    const sqlNotice = supplemental ? `事后补查参考结果 · ${localTime(sql.finished_at)}（北京时间） · 不修改原评分` : alignment.query_purpose === "requested_context_reference" ? "按原请求期间查询，尚未与回答期间对齐，不参与评分" : "";
    const raw = (detail.agent_answer || {}).raw || {};
    const resp = raw.response || {};
    document.getElementById("tab-agent").innerHTML = renderAgentRequestResponseBlock("", raw, result.completion_status);
    if (!isReport && !isReference) {
      document.getElementById("tab-sql").innerHTML = `<h3>查询摘要</h3>
        <div class="query-summary">${[["来源", supplemental ? "事后补查" : "原批次查询"], ["状态", sql.error ? "查询失败" : sql.columns ? "查询完成" : "未执行"], ["耗时", sql.columns ? duration(sql.latency_ms) : "未记录"], ["结果", `${(sql.rows || []).length} 行${sql.truncated ? "（已截断）" : ""}`]].map(([key, value]) => `<span>${escapeHtml(key)}：${escapeHtml(value)}</span>`).join("")}</div>
        ${sqlNotice ? `<p>${escapeHtml(sqlNotice)}</p>` : ""}${renderSqlPanel(sql, detail.contract || {})}`;
      const parameterInputs = Object.entries(queryParams).map(([key, value]) => `<label><span>${escapeHtml(key)}</span><input class="sql-param-input" data-param-key="${escapeHtml(key)}" data-param-type="${typeof value}" value="${escapeHtml(value)}" autocomplete="off"></label>`).join("");
      const original = detail.sql_snapshot;
      const sameBindings = original?.params && sql.params &&
        Object.keys(original.params).length === Object.keys(sql.params).length &&
        Object.entries(sql.params).every(([key, value]) => original.params[key] === value);
      const recheckSql = sql.executed_sql || (sameBindings && original.executed_sql) ||
        sql.sql_template || (detail.contract || {}).sql_template || "";
      document.getElementById("tab-sql").insertAdjacentHTML("beforeend", `
        <section class="sql-recheck-section"><h3>只读补查</h3><p class="kicker">可修改绑定参数；SQL 模板保持只读。补查结果不覆盖原快照和评分。</p>
        <div class="sql-param-editor">${parameterInputs || "<span class='kicker'>当前 SQL 无绑定参数</span>"}</div>
        <textarea id="sql-recheck-query" class="sql-query-textbox" rows="9" readonly aria-label="完整 SQL 查询" spellcheck="false">${escapeHtml(recheckSql || "暂无可查询 SQL")}</textarea>
        <button id="sql-recheck-submit" class="btn" ${recheckSql ? "" : "disabled"}>查询 SQL</button><p id="sql-recheck-status" role="status"></p>
        </section><h3>补查记录 · ${rechecks.length}</h3>
        ${rechecks.slice().reverse().map(s => `<details class="recheck-record"><summary>${escapeHtml(localTime(s.finished_at))}（北京时间） · ${s.error ? "失败" : `${s.row_count} 行`} · ${duration(s.latency_ms)}</summary><p>${escapeHtml(s.note)}</p>${infoRows(Object.entries(s.params || {}))}${sqlTable(s)}</details>`).join("")}`);
      document.getElementById("sql-recheck-submit").onclick = async () => {
        const button = document.getElementById("sql-recheck-submit");
        const status = document.getElementById("sql-recheck-status");
        button.disabled = true;
        try {
          const params = {};
          document.querySelectorAll("#tab-sql .sql-param-input").forEach(input => {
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
          const snapshot = await api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/sql-recheck`, {method: "POST", body: JSON.stringify({params})});
          status.textContent = snapshot.error ? `查询失败：${snapshot.error}` : `已补查 ${snapshot.row_count} 行，耗时 ${snapshot.latency_ms} ms`;
          if (snapshot.executed_sql) document.getElementById("sql-recheck-query").value = snapshot.executed_sql;
          status.insertAdjacentHTML("afterend", `<div><pre>${escapeHtml(JSON.stringify(snapshot.params))}</pre>${sqlTable(snapshot)}</div>`);
        } catch (error) { status.textContent = error.message; }
        finally { button.disabled = false; }
      };
    }
    const process = detail.process || null;
    const review = process ? process.review : null;
    document.getElementById("tab-logs").innerHTML = `
      <section class="proc-part">
        <h3 class="proc-part-title">一、智能体执行</h3>
        <div class="proc-block"><h4>1. 智能体运行概览</h4>${agentOverview(result, timing, process)}</div>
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
      </section>`}`;
  }

  document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  }));
  if (detail.prev_case_id) document.getElementById("prev").href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(detail.prev_case_id)}`;
  else document.getElementById("prev").style.opacity = "0.4";
  if (detail.next_case_id) document.getElementById("next").href = `/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(detail.next_case_id)}`;
  else document.getElementById("next").style.opacity = "0.4";
  const paintVerdict = (current) => {
    const selected = current.final_verdict || current.auto_verdict || "UNEVALUABLE";
    const overridden = Boolean(current.manual_verdict) && current.manual_verdict !== current.auto_verdict;
    document.querySelectorAll(".verdict-btn").forEach(btn => {
      const on = btn.dataset.verdict === selected;
      btn.classList.toggle("is-on", on);
      btn.classList.toggle("is-overridden", on && overridden);
    });
  };
  paintVerdict(judgment);
  renderAnnotationPanel(runId, caseId, judgment, caseAnnotations, isDual);
  const saveVerdict = async (verdict) => {
    const chosen = verdict === judgment.auto_verdict ? null : verdict;
    const payload = await api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/verdict`, {
      method: "POST",
      body: JSON.stringify({ verdict: chosen }),
    });
    Object.assign(judgment, payload.judgment || {});
    paintVerdict(judgment);
    caseAnnotations = await loadCaseAnnotations(runId, caseId);
    renderAnnotationPanel(runId, caseId, judgment, caseAnnotations, isDual);
  };
  document.querySelectorAll(".verdict-btn").forEach(btn => {
    btn.onclick = () => saveVerdict(btn.dataset.verdict);
  });
}

function bindPlatformSlotEvents(slot) {
  const loginForm = slotEl(slot, "loginForm");
  if (loginForm) {
    loginForm.onsubmit = event => {
      loginSlotAccount(slot, event).catch(() => {});
    };
  }
  const accountInput = slotEl(slot, "account");
  if (accountInput) {
    accountInput.addEventListener("input", () => syncSlotSavedPasswordUi(slot));
  }
  const passwordInput = slotEl(slot, "password");
  if (passwordInput) {
    passwordInput.addEventListener("input", () => syncSlotSavedPasswordUi(slot));
  }
  const captchaImg = slotEl(slot, "captcha");
  if (captchaImg) captchaImg.onclick = () => showSlotCaptcha(slot);
  const captchaRefresh = slotEl(slot, "captchaRefresh");
  if (captchaRefresh) captchaRefresh.onclick = () => showSlotCaptcha(slot);
  const clearSavedBtn = slotEl(slot, "clearSaved");
  if (clearSavedBtn) clearSavedBtn.onclick = () => clearSlotSavedCredentials(slot);
  const logoutBtn = slotEl(slot, "logout");
  if (logoutBtn) logoutBtn.onclick = () => platformSlotAction(slot, () => logoutSlotAccount(slot));
  const newSessionBtn = slotEl(slot, "newSession");
  if (newSessionBtn) newSessionBtn.onclick = () => platformSlotAction(slot, () => createSlotSession(slot));
  const resumeSessionBtn = slotEl(slot, "resumeSession");
  if (resumeSessionBtn) resumeSessionBtn.onclick = () => resumeLatestSession(slot);
  const confirmIdleBtn = slotEl(slot, "confirmIdle");
  if (confirmIdleBtn) confirmIdleBtn.onclick = () => confirmSlotIdle(slot);
}

document.addEventListener("DOMContentLoaded", () => {
  const page = document.querySelector("main")?.dataset.page;
  if (page === "index") {
    currentRunMode = restoreRunMode();
    const scopeSelect = document.getElementById("scope");
    scopeSelect.value = currentRunMode === "report" ? "report" : "sequential10";
    scopeSelect.onchange = () => {
      if (currentRunMode === "sql_benchmark" && scopeSelect.value === "report") {
        setRunMode("report");
        return;
      }
      applyCreateRunUi();
    };
    document.querySelectorAll("#run-mode-switch [data-run-mode]").forEach(btn => {
      btn.onclick = () => setRunMode(btn.dataset.runMode);
    });
    document.querySelectorAll("#home-mode-switch [data-home-mode]").forEach(btn => {
      btn.onclick = () => setRunMode(btn.dataset.homeMode);
    });
    document.querySelectorAll("#single-slot-switch [data-single-slot]").forEach(btn => {
      btn.onclick = () => setSingleSlot(btn.dataset.singleSlot);
    });
    const agentBInput = document.getElementById("agent-b-name");
    if (agentBInput) {
      agentBInput.addEventListener("input", () => {
        agentBNameDirty = Boolean(agentBInput.value.trim());
      });
    }
    const agentAInput = document.getElementById("agent-name");
    if (agentAInput) {
      agentAInput.addEventListener("input", () => {
        agentANameDirty = true;
      });
    }
    updateModeSwitchUi();
    syncSingleAgentNameInput();
    applyCreateRunUi();
    document.getElementById("load-water-loss-questions").onclick = () => {
      const input = document.getElementById("adhoc-text");
      input.value = [...new Set([...adhocQuestionList(), ...waterLossQuestions])].join("\n");
    };
    const referenceSource = document.getElementById("reference-source");
    if (referenceSource) referenceSource.onchange = () => {
      document.getElementById("reference-import-status").textContent = "";
      applyCreateRunUi();
    };
    const referenceSet = document.getElementById("reference-set");
    if (referenceSet) referenceSet.onchange = paintReferenceSetSummary;
    const referenceRefresh = document.getElementById("reference-set-refresh");
    if (referenceRefresh) referenceRefresh.onclick = () => loadReferenceSets(true).catch(error => {
      document.getElementById("reference-import-status").textContent = `参考集加载失败：${error.message}`;
    });
    const referenceImport = document.getElementById("reference-import");
    if (referenceImport) referenceImport.onclick = importReferenceCsv;
    bindPlatformSlotEvents("primary");
    bindPlatformSlotEvents("secondary");
    const templateSelect = slotEl("secondary", "templateSelect");
    if (templateSelect) templateSelect.onchange = () => selectSecondaryTemplate();
    const templateRefresh = slotEl("secondary", "templateRefresh");
    if (templateRefresh) templateRefresh.onclick = () => loadSecondaryTemplates(true);

    document.getElementById("new-run").onclick = openDialog;
    document.getElementById("cancel").onclick = closeDialog;
    document.getElementById("confirm").onclick = startRun;
    renderIndex();
    window.addEventListener("pageshow", event => {
      if (event.persisted) {
        platformBusy = false;
        slotUi.primary.busy = false;
        slotUi.secondary.busy = false;
        renderIndex();
      }
    });
  }
  if (page === "run") renderRun().catch(err => {
    document.getElementById("case-table").innerHTML = `<div class="empty">${escapeHtml(err.message)}</div>`;
  });
  if (page === "case") renderCase().catch(err => {
    document.getElementById("tab-diff").innerHTML = `<div class="empty">${escapeHtml(err.message)}</div>`;
  });
});
