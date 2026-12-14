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
const dimensionStatusLabels = {MATCH: "一致", PARTIAL: "部分", MISMATCH: "不一致", UNKNOWN: "未知", NA: "不适用"};
const issueTypeLabels = {
  PERIOD_MISMATCH: "期间不一致", SCOPE_MISMATCH: "范围不一致", GRAIN_MISMATCH: "粒度不一致",
  MISSING_FIELD: "漏指标", MISSING_ROW: "漏行", WRONG_VALUE: "错值", UNIT_MISMATCH: "单位不一致",
  CALIBER_MISMATCH: "口径不一致", CONTRADICTORY_TEXT: "回答自相矛盾", INSUFFICIENT_EVIDENCE: "证据不足",
  LLM_CALL_FAILED: "评估调用失败", LLM_RESPONSE_INVALID: "评估返回非法", LLM_INPUT_TOO_LARGE: "证据超出上限",
  REPORT_REQUIREMENTS_FAILED: "报告要求未满足", REPORT_EVIDENCE_INSUFFICIENT: "报告证据不足",
  REPORT_SOURCE_UNAVAILABLE: "前置专项结果不可用", REPORT_REQUEST_FAILED: "报告请求未完成",
  NO_LLM_EVALUATION: "尚无评估"
};

function stamp(status) {
  const labels = {
    RUNNING: "运行中", PENDING: "等待中", COMPLETED: "已完成",
    FAILED: "运行失败", INTERRUPTED: "已中断"
  };
  return `<span class="stamp ${status || ""}">${labels[status] || status || "—"}</span>`;
}

function verdictLabel(status) {
  return {QUALIFIED: "合格", PARTIAL: "部分作答", UNQUALIFIED: "不合格", UNEVALUABLE: "无法评估"}[status] || status || "无法评估";
}

function verdictNote(c) {
  if (c.reason_label) return c.summary || c.reason_label;
  if (c.final_verdict === "UNEVALUABLE" || c.auto_verdict === "UNEVALUABLE") return "无法自动比对";
  if (c.final_verdict === "PARTIAL" || c.auto_verdict === "PARTIAL") return "部分正确";
  if (c.final_verdict === "QUALIFIED" || c.auto_verdict === "QUALIFIED") return "与 SQL 基准一致";
  return "与 SQL 不一致";
}

function resultCell(c) {
  const verdict = c.final_verdict || "UNEVALUABLE";
  const overridden = Boolean(c.manual_verdict) && c.manual_verdict !== c.auto_verdict;
  const mark = overridden ? '<span class="verdict-stamp" aria-label="已平反">平反</span>' : "";
  return `<span class="result-cell">${mark}<span class="result-tag ${verdict}">${verdictLabel(verdict)}</span></span>`;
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
    return `<button type="button" class="llm-dim-cell status-${escapeHtml(status)}" data-diff-dimension="${key}" data-status="${escapeHtml(status)}" data-reason="${escapeHtml(dimension.reason || "未记录核验说明")}" aria-pressed="false"><span class="llm-dim-name">${escapeHtml(label)}</span><span class="llm-dim-status ${escapeHtml(status)}">${escapeHtml(dimensionStatusLabels[status] || status)}</span>${count ? `<span class="llm-dim-badge">${count} 项差异</span>` : ""}</button>`;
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
    <p class="llm-dim-note" data-dim-note hidden></p>
    <section class="llm-detail-section"><div class="llm-detail-heading"><h3 class="llm-section-title">差异明细 <span data-diff-count>${items.length} 项</span></h3><button type="button" class="btn ghost" data-diff-reset>查看全部</button><label>排序 <select data-diff-sort><option value="original">原始顺序</option><option value="ratio">差异率从高到低</option></select></label></div>
    <p class="llm-detail-note" data-diff-note>差值 = 标准化回答值 − 标准化基准值；差异率 = 差值 / 基准值绝对值。未完成标准化或基准为零时，相关结果显示“—”。</p>
    ${differences.length
      ? `<div class="llm-table-scroll" tabindex="0" role="region" aria-label="差异明细，可横向滚动"><table class="llm-differences"><thead><tr><th>问题类型</th><th>数据位置</th><th>指标 / 字段</th><th>回答值</th><th>基准值（SQL）</th><th>标准化差值</th><th>差异率</th><th>说明 / 证据</th></tr></thead><tbody>${differences}</tbody></table></div>`
      : ""}
    <p class="llm-empty" data-diff-empty ${items.length ? "hidden" : ""}>${verdict === "QUALIFIED" ? "本次评估未发现差异。" : "未记录差异明细，请结合总体结论与维度说明判断。"}</p></section>
    <p class="llm-meta">${escapeHtml(meta || "评估元信息未记录")}</p>`;
}

function bindLlmDiff(panel) {
  const rows = [...panel.querySelectorAll(".llm-differences tbody tr")];
  const cells = [...panel.querySelectorAll("[data-diff-dimension]")];
  const diffNote = panel.querySelector("[data-diff-note]");
  const dimNote = panel.querySelector("[data-dim-note]");
  const tableWrap = panel.querySelector(".llm-table-scroll");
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
      dimNote.className = "llm-dim-note" + (activeCell ? ` status-${status}` : "");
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

const platformSessionKey = "evaluator.platformSession";
let platformState = null;
let platformBusy = false;
let creationRequestId = null;
let loginChallengeId = null;
let captchaLoading = false;

function platformPendingSessions(platform) {
  return Array.isArray(platform.pending_sessions) ? platform.pending_sessions : [];
}

function platformStatusMatchesBackend(platform) {
  return typeof platform.password_login_available === "boolean"
    && Array.isArray(platform.pending_sessions);
}

function platformSessionLabel(ref) {
  return `测评-${ref.slice(0, 8)}`;
}

function paintPlatformStatus() {
  const platform = platformState;
  if (!platform) return;
  const {
    enabled, active, blocked, connected, password_login_available: passwordLoginAvailable,
    selected_session: selected
  } = platform;
  const currentBackend = platformStatusMatchesBackend(platform);
  const pendingSessions = platformPendingSessions(platform);
  let sessionLabel = "请先新建测试会话";
  if (selected) {
    const stateLabel = blocked ? "状态待确认" : selected.awaiting_first_question ? "任务已创建，待首问" : "会话就绪";
    sessionLabel = `${platformSessionLabel(selected.ref)} · ${stateLabel}`;
  }
  if (active) sessionLabel = "测试会话创建中或测评运行中";
  const current = connected ? `智能体账号 ${platform.account_name} · ${sessionLabel}` :
    passwordLoginAvailable ? "请登录被授权的业务平台账号" : "尚未连接业务平台";
  document.getElementById("platform-status").textContent = !currentBackend
    ? "测评服务版本不一致，请重启服务"
    : enabled ? current : "真实接口 · 普通 HTTP";

  const newSession = document.getElementById("new-platform-session");
  newSession.hidden = !enabled || !connected;
  newSession.disabled = !currentBackend || platformBusy || active || !connected;
  const openWorkbench = document.getElementById("open-workbench-session");
  const workbenchUrl = selected?.workbench_url;
  const workbenchSessionReady = Boolean(workbenchUrl && !selected?.awaiting_first_question);
  openWorkbench.hidden = !workbenchSessionReady;
  if (workbenchUrl) openWorkbench.href = workbenchUrl;
  document.getElementById("platform-session-help").hidden = !workbenchSessionReady;
  document.getElementById("new-run").disabled = !currentBackend || platformBusy || active || (enabled && (!connected || !selected || blocked));
  const login = document.getElementById("platform-login");
  login.hidden = !currentBackend || !enabled || !passwordLoginAvailable || connected;
  document.getElementById("workbench-logout").hidden = !currentBackend || !enabled || !connected;
  document.getElementById("workbench-login-submit").disabled = !currentBackend || platformBusy || captchaLoading || !loginChallengeId;
  document.getElementById("workbench-captcha-refresh").disabled = !currentBackend || platformBusy || captchaLoading;

  const select = document.getElementById("pending-platform-session");
  const oldValue = select.value;
  select.replaceChildren(...pendingSessions.map(session => new Option(
    `${platformSessionLabel(session.ref)}${session.run_id ? ` · ${session.run_id}` : ""}`, session.ref)));
  if (pendingSessions.some(session => session.ref === oldValue)) select.value = oldValue;
  document.getElementById("pending-platform-sessions").hidden = !pendingSessions.length;
  document.getElementById("confirm-idle").disabled = !currentBackend || platformBusy || active;
}

async function refreshPlatformStatus() {
  const ref = sessionStorage.getItem(platformSessionKey);
  const query = ref ? `?${new URLSearchParams({session_ref: ref})}` : "";
  platformState = await api(`/api/platform/status${query}`);
  if (ref && platformState.connected && !platformState.selected_session) {
    sessionStorage.removeItem(platformSessionKey);
    creationRequestId = null;
  }
  paintPlatformStatus();
}

async function refreshPlatformCaptcha() {
  if (captchaLoading || !platformState?.password_login_available) return;
  const image = document.getElementById("workbench-captcha");
  const code = document.getElementById("workbench-vcode");
  captchaLoading = true;
  loginChallengeId = null;
  image.removeAttribute("src");
  code.value = "";
  paintPlatformStatus();
  try {
    const challenge = await api("/api/platform/auth/captcha");
    loginChallengeId = challenge.challenge_id;
    image.src = challenge.image;
  } finally {
    captchaLoading = false;
    paintPlatformStatus();
  }
}

async function showPlatformCaptcha() {
  const errorBox = document.getElementById("platform-error");
  errorBox.textContent = "";
  try {
    await refreshPlatformCaptcha();
  } catch (error) {
    errorBox.textContent = error.message;
  }
}

async function loginWorkbenchAccount(event) {
  event?.preventDefault();
  if (!loginChallengeId) {
    await refreshPlatformCaptcha();
    return;
  }
  const accountNode = document.getElementById("workbench-account");
  const passwordNode = document.getElementById("workbench-password");
  const codeNode = document.getElementById("workbench-vcode");
  const errorBox = document.getElementById("platform-error");
  errorBox.textContent = "";
  const payload = {
    challenge_id: loginChallengeId,
    account: accountNode.value,
    password: passwordNode.value,
    verification_code: codeNode.value,
  };
  platformBusy = true;
  paintPlatformStatus();
  try {
    await api("/api/platform/auth/login", {method: "POST", body: JSON.stringify(payload)});
    sessionStorage.removeItem(platformSessionKey);
    creationRequestId = null;
    passwordNode.value = "";
    codeNode.value = "";
    loginChallengeId = null;
    await refreshPlatformStatus();
  } catch (error) {
    errorBox.textContent = error.message;
    loginChallengeId = null;
    await refreshPlatformCaptcha().catch(() => {});
    throw error;
  } finally {
    payload.password = "";
    passwordNode.value = "";
    platformBusy = false;
    paintPlatformStatus();
  }
}

async function logoutWorkbenchAccount() {
  await api("/api/platform/auth/logout", {method: "POST", body: "{}"});
  sessionStorage.removeItem(platformSessionKey);
  creationRequestId = null;
  await refreshPlatformStatus();
  document.getElementById("workbench-password").value = "";
  document.getElementById("workbench-vcode").value = "";
}

async function platformAction(action) {
  if (platformBusy) return;
  platformBusy = true;
  const errorBox = document.getElementById("platform-error");
  errorBox.textContent = "";
  paintPlatformStatus();
  try {
    await action();
  } catch (error) {
    errorBox.textContent = error.message;
  } finally {
    try { await refreshPlatformStatus(); }
    catch (error) { if (!errorBox.textContent) errorBox.textContent = error.message; }
    platformBusy = false;
    if (platformState?.password_login_available && !platformState.connected && !loginChallengeId) {
      await refreshPlatformCaptcha().catch(() => {});
    }
    paintPlatformStatus();
  }
}

async function createPlatformSession() {
  if (!creationRequestId) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    creationRequestId = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }
  document.getElementById("platform-status").textContent = "正在准备测试会话";
  try {
    const created = await api("/api/platform/sessions", {
      method: "POST",
      body: JSON.stringify({request_id: creationRequestId}),
    });
    sessionStorage.setItem(platformSessionKey, created.ref);
    creationRequestId = null;
  } catch (error) {
    // Reuse the ID if the local connection dropped before returning an outcome.
    if (error.code && error.code !== "live_run_active") creationRequestId = null;
    throw error;
  }
}

async function renderPlatformControls() {
  await refreshPlatformStatus();
  if (platformState?.password_login_available && !platformState.connected && !loginChallengeId) {
    await showPlatformCaptcha();
  }
}

async function renderHealth() {
  const health = await api("/api/health");
  document.getElementById("health").innerHTML = `
    <div class="grid metrics">
      <div><div class="label">黄金集</div><strong>${health.golden}</strong></div>
      <div><div class="label">本地存储</div><strong>${health.storage}</strong></div>
      <div><div class="label">数据库 / 智能体</div><strong>${health.database}</strong> / ${health.agent}</div>
      <div><div class="label">评估 LLM</div><strong>${health.evaluator_llm || "—"}</strong></div>
    </div>`;
}

async function renderRunList() {
  const data = await api("/api/runs");
  const box = document.getElementById("run-list");
  const runs = Array.isArray(data.runs) ? data.runs : [];
  if (!runs.length) {
    box.innerHTML = `<div class="empty">还没有测评批次。</div>`;
    return;
  }
  box.innerHTML = `<table><thead><tr><th>运行编号</th><th>状态</th><th>通过率</th><th>准确率</th><th>可评估率</th><th></th></tr></thead><tbody>${
    runs.map(r => {
      const s = r.summary || {};
      const h = s.headline_metrics || {};
      return `<tr class="clickable" data-id="${r.run_id}"><td>${r.run_id}</td><td>${stamp(r.status)}</td><td class="num">${pct(h.pass_rate ?? s.case_pass_rate)}</td><td class="num">${pct(h.accuracy ?? s.numeric_accuracy)}</td><td class="num">${pct(h.assessability ?? s.assessability_rate)}</td><td><a href="/runs/${r.run_id}">打开</a></td></tr>`;
    }).join("")
  }</tbody></table>`;
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => location.href = "/runs/" + tr.dataset.id));
}

function renderIndex() {
  return Promise.all([
    renderPlatformControls().catch(error => {
      document.getElementById("platform-error").textContent = error.message;
    }),
    renderHealth().catch(error => {
      document.getElementById("health").textContent = `无法加载服务状态：${error.message}`;
    }),
    renderRunList().catch(error => {
      document.getElementById("run-list").innerHTML = `<div class="empty">无法加载历史批次：${escapeHtml(error.message)}</div>`;
    })
  ]);
}

function openDialog() {
  const sessionContext = document.getElementById("run-session-context");
  const ref = platformState?.selected_session?.ref;
  sessionContext.textContent = ref ? `测试会话 ${platformSessionLabel(ref)}` : "";
  sessionContext.hidden = !ref;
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
    return caseIds;
  }
  if (scope === "verified") return questionPool(false, item => item.business_verified);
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

function applyCreateRunUi() {
  const scope = document.getElementById("scope");
  document.getElementById("anchor").disabled = true;
  document.getElementById("anchor").value = "";
  document.getElementById("custom-ids").hidden = scope.value !== "custom";
  document.getElementById("adhoc-questions").hidden = scope.value !== "adhoc";
  document.getElementById("report-questions").hidden = scope.value !== "report";
  if (scope.value === "report") loadReportOptions().catch(error => {
    document.getElementById("start-error").textContent = error.message;
  });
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

function adhocQuestionList() {
  const raw = document.getElementById("adhoc-text").value.split(/\r?\n/).map(item => item.trim()).filter(Boolean);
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
  const button = document.getElementById("confirm");
  button.disabled = true;
  document.getElementById("start-error").textContent = "";
  const sessionRef = platformState?.selected_session?.ref;
  try {
  const scope = document.getElementById("scope").value;
  const agentName = document.getElementById("agent-name").value || "water-loss-agent";
  let body;
  if (scope === "report") {
    await loadReportOptions();
    const reportCaseIds = [...document.querySelectorAll("#report-case-options input:checked")].map(input => input.value);
    if (!reportCaseIds.length) throw new Error("请至少选择一道报告评测题");
    body = {report_case_ids: reportCaseIds, agent_name: agentName};
  } else if (scope === "adhoc") {
    const questions = adhocQuestionList();
    if (!questions.length) throw new Error("请至少输入一道题");
    body = { numeric_only: true, adhoc_questions: questions, anchor_time: null, agent_name: agentName };
  } else {
    const case_ids = await resolveScope(scope);
    body = {
      numeric_only: scope !== "all",
      case_ids,
      anchor_time: document.getElementById("anchor").value || null,
      agent_name: agentName,
    };
  }
  if (sessionRef) body.session_ref = sessionRef;
  const created = await api("/api/runs", { method: "POST", body: JSON.stringify(body) });
  location.href = "/runs/" + created.run_id;
  } catch (err) {
    document.getElementById("start-error").textContent = err.message;
    if (err.code?.startsWith("platform_auth_")) await refreshPlatformStatus().catch(() => {});
  } finally { button.disabled = false; }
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
  const phases = {preparing: "准备问数", sql: "SQL 核对", evaluating: "整理与评测"};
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
    ${active.length ? `<ul class="progress-cases">${active.join("")}</ul>` : `<p class="progress-cases">${pending}</p>`}`;
}

function renderDiagnostics(metrics) {
  const dimensions = metrics.dimension_metrics || {};
  const order = ["period", "scope", "grain", "field_coverage", "row_coverage", "numeric_accuracy", "unit_caliber"];
  const strip = document.getElementById("dimension-metrics");
  if (strip) {
    strip.innerHTML = metrics.report ? metrics.report.checks.map(item =>
      `<span class="dim-metric"><strong>${escapeHtml(item.label)}</strong><span>通过 ${item.passed} · 未满足 ${item.failed} · 待核验 ${item.unknown}</span></span>`
    ).join("") || "等待报告评测结果" : order.map(key => {
      const item = dimensions[key] || {};
      const label = (item.label || dimensionLabels[key] || key).replace("一致率", "").replace("完整率", "");
      return `<span class="dim-metric" title="${escapeHtml(item.label || key)} · 可评估 ${item.evaluable || 0} 题"><strong>${escapeHtml(label)}</strong><span>${item.rate === null || item.rate === undefined ? "—" : pct(item.rate)}</span></span>`;
    }).join("");
  }
  const box = document.getElementById("primary-issues");
  if (box) {
    const distribution = Object.entries(metrics.primary_issue_distribution || {}).sort((a, b) => b[1] - a[1]).slice(0, 3);
    box.textContent = distribution.length
      ? "主要问题：" + distribution.map(([code, count]) => `${issueTypeLabels[code] || code} ${count}题`).join(" · ")
      : "主要问题：暂无";
  }
}

async function renderRun() {
  const runId = runIdFromPath();
  const poll = async () => {
    const run = await api("/api/runs/" + runId);
    const s = run.summary || {};
    const e = run.evaluation_metrics || {};
    const final = e.final || {};
    const quality = e.report || e.numeric || {};
    const assessability = e.assessability || {};
    const progress = (run.status === "RUNNING" || run.status === "PENDING") ? await api(`/api/runs/${runId}/progress`) : {};
    const runStatus = {RUNNING: "运行中", PENDING: "等待中", COMPLETED: "已完成", FAILED: "运行失败", INTERRUPTED: "已中断"}[run.status] || run.status;
    const sessionName = run.platform_session?.name;
    document.getElementById("run-title").textContent = e.report ? "智能体输出报告评测" : "评估指标";
    document.getElementById("run-meta").textContent =
      `${run.run_id} · ${runStatus}${sessionName ? ` · ${sessionName}` : ""} · 基准时间 ${localTime(s.anchor_time || run.anchor_time)}${s.watermark_stable === false ? " · 数据水位发生变化" : ""}`;
    renderRunProgress(progress, run.status);
    document.getElementById("metric-cards").innerHTML = [
      [e.report ? "请求完成率" : "题目通过率", metricValue(final.pass_rate, "暂无题目"), `${final.generated_questions || 0} / ${e.total_questions || 0} 道题${e.report ? "已完整响应" : "智能体已生成结果"}`],
      [e.report ? "报告合格率" : "准确率", metricValue(quality.accuracy), `${quality.qualified_questions || 0} / ${quality.evaluable_questions || 0} 道可评估题合格（部分作答不计）`],
      ["可评估率", metricValue(assessability.rate), `${assessability.evaluable_questions || 0} / ${e.total_questions || 0} 道题可自动比对或已人工平反`],
    ].map((row, i) => `<div class="card stat primary-metric metric-${i}"><div class="label">${row[0]}</div><div class="value">${row[1]}</div><div class="hint">${row[2]}</div></div>`).join("");
    const statuses = final.statuses || {};
    const statusLabels = [["QUALIFIED", "合格"], ["PARTIAL", "部分作答"], ["UNQUALIFIED", "不合格"], ["UNEVALUABLE", "无法评估"]];
    document.getElementById("status-summary").innerHTML = statusLabels.map(([key, label]) => `<span class="status-count ${key}">${label} <strong>${statuses[key] || 0}</strong></span>`).join("");
    renderDiagnostics(e);
    await renderCaseTable(runId);
    if (run.status === "RUNNING" || run.status === "PENDING") setTimeout(poll, 1200);
  };
  document.getElementById("export-json").onclick = () => location.href = `/api/runs/${runId}/export?format=json`;
  document.getElementById("export-xlsx").onclick = () => location.href = `/api/runs/${runId}/export?format=xlsx`;
  document.getElementById("export-html").onclick = () => location.href = `/api/runs/${runId}/export?format=html`;
  ["q", "status", "result-type"].forEach(id => {
    document.getElementById(id).addEventListener("input", () => renderCaseTable(runId));
    document.getElementById(id).addEventListener("change", () => renderCaseTable(runId));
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

async function renderCaseTable(runId) {
  const params = new URLSearchParams();
  const q = document.getElementById("q").value;
  const status = document.getElementById("status").value;
  const resultType = document.getElementById("result-type").value;
  if (q) params.set("q", q);
  if (status) params.set("status", status);
  if (resultType) params.set("result_type", resultType);
  const data = await api(`/api/runs/${runId}/cases?` + params.toString());
  const box = document.getElementById("case-table");
  if (!data.cases.length) {
    box.innerHTML = `<div class="empty">${status === "RUNNING" ? "正在执行…" : "没有符合筛选的题目。"}</div>`;
    return;
  }
  const ranked = data.cases;
  box.innerHTML = `<table><thead><tr><th>题号</th><th>结果</th><th>主要问题</th><th>问题</th><th>耗时</th><th>结论说明</th></tr></thead><tbody>${
    ranked.map(c => {
      const note = verdictNote(c);
      const question = c.question || "";
      const issue = issueTypeLabels[c.primary_issue_code] || c.reason_label || "—";
      const agentMs = (c.agent_timings || {}).completed_ms ?? (c.agent_timings || {}).transport_total_ms ?? c.agent_latency_ms;
      const timing = `智能体 ${compactDuration(agentMs)}` + (c.result_type === "report" ? "" : ` · SQL ${compactDuration(c.sql_latency_ms)}`);
      return `<tr class="clickable" data-id="${c.case_id}"><td>${escapeHtml(c.case_id)}</td><td>${resultCell(c)}</td><td>${escapeHtml(issue)}</td><td title="${escapeHtml(question)}">${escapeHtml(question)}</td><td title="${escapeHtml(timing)}">${escapeHtml(timing)}</td><td title="${escapeHtml(note)}">${escapeHtml(note)}</td></tr>`;
    }).join("")
  }</tbody></table>`;
  box.querySelectorAll("tr.clickable").forEach(tr => tr.addEventListener("click", () => location.href = `/runs/${runId}/cases/${tr.dataset.id}`));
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

function annotationMismatchDims(judgment) {
  const dims = (judgment || {}).dimensions || {};
  return Object.keys(dimensionLabels).filter(key => (dims[key] || {}).status === "MISMATCH");
}

function annotationChips(selected) {
  return Object.entries(dimensionLabels).map(([key, label]) => {
    const on = selected.includes(key);
    return `<label class="annotation-chip${on ? " is-on" : ""}" data-dimension="${key}">
      <input type="checkbox" value="${key}"${on ? " checked" : ""}>${label}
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
      ${(row.dimensions || []).length ? `<span class="annotation-dims">${row.dimensions.map(key => escapeHtml(dimensionLabels[key] || key)).join("、")}</span>` : ""}
      ${row.note ? `<span class="annotation-note">${escapeHtml(row.note)}</span>` : ""}
      ${row.annotator ? `<span class="annotation-by">${escapeHtml(row.annotator)}</span>` : ""}
    </div>`).join("")}`;
}

async function loadCaseAnnotations(runId, caseId) {
  try {
    const data = await api(`/api/runs/${runId}/cases/${caseId}/annotations`);
    return data.annotations || [];
  } catch (error) {
    return [];
  }
}

function renderAnnotationPanel(runId, caseId, judgment, rows) {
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
          <div class="annotation-chips" id="annotation-chips">${annotationChips(latest ? (latest.dimensions || []) : annotationMismatchDims(judgment))}</div>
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
      await api(`/api/runs/${runId}/cases/${caseId}/verdict`, {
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
      renderAnnotationPanel(runId, caseId, judgment, refreshed);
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

async function renderCase() {
  const runId = runIdFromPath();
  const caseId = caseIdFromPath();
  document.getElementById("back").href = "/runs/" + runId;
  const detail = await api(`/api/runs/${runId}/cases/${caseId}`);
  const result = detail.result || {};
  const timing = result.agent_timings || {};
  const alignment = result.alignment || {};
  const logs = detail.logs || {};
  const failures = [result.not_scored_reason, ...(result.error_types || [])].filter(Boolean);
  const failureNote = [...new Set(failures)].join("、");
  document.getElementById("case-kicker").textContent = `${caseId} · ${result.scene_big || ""} · ${result.result_type || ""}${failureNote ? ` · ${failureNote}` : ""}`;
  document.getElementById("case-title").textContent = caseId;
  const judgment = detail.judgment || {};
  const isReport = Boolean(detail.contract?.report_spec);
  let caseAnnotations = await loadCaseAnnotations(runId, caseId);
  document.getElementById("case-question").textContent = result.question || (detail.contract || {}).question || "";
  const agent = (detail.agent_answer || {}).text || "";
  const rechecks = detail.sql_rechecks || [];
  const usableRechecks = rechecks.filter(item => !item.error && ((item.columns || []).length || (item.rows || []).length));
  const supplemental = usableRechecks.length > 0;
  const sql = usableRechecks[usableRechecks.length - 1] || detail.sql_snapshot || rechecks[rechecks.length - 1] || {};
  document.getElementById("agent-result").innerHTML = agent ? mdTables(agent) : "<em>无回答</em>";
  const evidencePane = document.getElementById("sql-result");
  const diffPane = document.getElementById("tab-diff");
  if (isReport) {
    const evaluation = detail.report_evaluation || {};
    const evidence = document.getElementById("evidence");
    evidence.dataset.evaluation = "report";
    if (!agent && evaluation.artifacts?.length) {
      evidence.dataset.fileOnly = "";
      document.getElementById("agent-result").closest(".pane").hidden = true;
    }
    evidencePane.closest(".pane").querySelector("header strong").textContent = "报告证据";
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
  } else {
    evidencePane.innerHTML = sqlTable(sql, true);
    diffPane.innerHTML = renderLlmDiff(detail.llm_evaluation, judgment);
    bindLlmDiff(diffPane);
  }
  const queryParams = Object.fromEntries(Object.entries(sql.params || alignment.sql_params || alignment.requested_params || {}).filter(([key]) => !key.startsWith("__text_")));
  const sqlNotice = supplemental ? `事后补查参考结果 · ${localTime(sql.finished_at)}（北京时间） · 不修改原评分` : alignment.query_purpose === "requested_context_reference" ? "按原请求期间查询，尚未与回答期间对齐，不参与评分" : "";
  const raw = (detail.agent_answer || {}).raw || {};
  const req = raw.request || {};
  const resp = raw.response || {};
  const http = raw.http || {};
  document.getElementById("tab-agent").innerHTML = `${infoRows([["请求", `${http.method || "POST"} ${http.url || "未记录"}`], ["HTTP 状态", http.status || "未记录"], ["回答状态", resp.completion_status || result.completion_status]])}
    <div class="request-response">
      <section><h3>原始请求</h3><pre class="payload-code">${escapeHtml(JSON.stringify(req, null, 2) || "无请求报文")}</pre></section>
      <section><h3>原始返回</h3><pre class="payload-code">${escapeHtml(JSON.stringify(resp, null, 2) || "无返回报文")}</pre></section>
    </div>`;
  if (!isReport) {
    document.getElementById("tab-sql").innerHTML = `<h3>查询摘要</h3>
      <div class="query-summary">${[["来源", supplemental ? "事后补查" : "原批次查询"], ["状态", sql.error ? "查询失败" : sql.columns ? "查询完成" : "未执行"], ["耗时", sql.columns ? duration(sql.latency_ms) : "未记录"], ["结果", `${(sql.rows || []).length} 行${sql.truncated ? "（已截断）" : ""}`]].map(([key, value]) => `<span>${escapeHtml(key)}：${escapeHtml(value)}</span>`).join("")}</div>
      ${sqlNotice ? `<p>${escapeHtml(sqlNotice)}</p>` : ""}${renderSqlPanel(sql, detail.contract || {})}`;
    const parameterInputs = Object.entries(queryParams).map(([key, value]) => `<label><span>${escapeHtml(key)}</span><input class="sql-param-input" data-param-key="${escapeHtml(key)}" data-param-type="${typeof value}" value="${escapeHtml(value)}" autocomplete="off"></label>`).join("");
    const recheckSql = sql.executed_sql || sql.sql_template || (detail.contract || {}).sql_template || "";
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
        const snapshot = await api(`/api/runs/${runId}/cases/${caseId}/sql-recheck`, {method: "POST", body: JSON.stringify({params})});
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
    ${isReport ? "" : `<section class="proc-part">
      <h3 class="proc-part-title">二、SQL 查询与核验</h3>
      <div class="log-columns">
        <section><h3>SQL 查询</h3>${infoRows([["查询状态", sql.error ? "失败" : sql.columns ? "完成" : "未执行"], ["查询耗时", sql.columns ? duration(sql.latency_ms) : "未记录"], ["结果行数", (sql.rows || []).length], ["补查次数", rechecks.length], ["查询错误", errorText(sql.error)]])}
        ${(alignment.sql_attempts || []).length ? `<details><summary>时间回退记录</summary><pre>${escapeHtml(JSON.stringify(alignment.sql_attempts, null, 2))}</pre></details>` : ""}
        </section>
        <section><h3>程序复核</h3>${reconciliationRows(alignment.reconciliation)}</section>
      </div>
    </section>`}`;
  document.querySelectorAll(".tabs button").forEach(btn => btn.addEventListener("click", () => {
    document.querySelectorAll(".tabs button").forEach(b => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById("tab-" + btn.dataset.tab).classList.add("active");
  }));
  if (detail.prev_case_id) document.getElementById("prev").href = `/runs/${runId}/cases/${detail.prev_case_id}`;
  else document.getElementById("prev").style.opacity = "0.4";
  if (detail.next_case_id) document.getElementById("next").href = `/runs/${runId}/cases/${detail.next_case_id}`;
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
  renderAnnotationPanel(runId, caseId, judgment, caseAnnotations);
  const saveVerdict = async (verdict) => {
    const chosen = verdict === judgment.auto_verdict ? null : verdict;
    const payload = await api(`/api/runs/${runId}/cases/${caseId}/verdict`, {
      method: "POST",
      body: JSON.stringify({ verdict: chosen }),
    });
    Object.assign(judgment, payload.judgment || {});
    paintVerdict(judgment);
    caseAnnotations = await loadCaseAnnotations(runId, caseId);
    renderAnnotationPanel(runId, caseId, judgment, caseAnnotations);
  };
  document.querySelectorAll(".verdict-btn").forEach(btn => {
    btn.onclick = () => saveVerdict(btn.dataset.verdict);
  });
}

document.addEventListener("DOMContentLoaded", () => {
  const page = document.querySelector("main")?.dataset.page;
  if (page === "index") {
    document.getElementById("scope").value = "sequential10";
    document.getElementById("scope").onchange = applyCreateRunUi;
    applyCreateRunUi();
    document.getElementById("load-water-loss-questions").onclick = () => {
      const input = document.getElementById("adhoc-text");
      input.value = [...new Set([...adhocQuestionList(), ...waterLossQuestions])].join("\n");
    };
    document.getElementById("platform-login").onsubmit = event => {
      loginWorkbenchAccount(event).catch(() => {});
    };
    document.getElementById("workbench-captcha").onclick = showPlatformCaptcha;
    document.getElementById("workbench-captcha-refresh").onclick = showPlatformCaptcha;
    document.getElementById("workbench-logout").onclick = () => platformAction(logoutWorkbenchAccount);
    document.getElementById("new-platform-session").onclick = () => platformAction(createPlatformSession);
    document.getElementById("confirm-idle").onclick = () => {
      const value = document.getElementById("pending-platform-session").value;
      const session = platformState.pending_sessions.find(item => item.ref === value);
      if (!session) return;
      const label = platformSessionLabel(session.ref);
      const remote = session.session_id ? `会话 ${session.session_id}` : `任务 ${session.task_id}`;
      if (!confirm(`已在业务网页确认「${label}」（${remote}）没有执行中的任务？`)) return;
      return platformAction(() => api("/api/platform/confirm-idle", {method: "POST",
        body: JSON.stringify({confirmed_idle: true, session_ref: session.ref, run_id: session.run_id})}));
    };
    document.getElementById("new-run").onclick = openDialog;
    document.getElementById("cancel").onclick = closeDialog;
    document.getElementById("confirm").onclick = startRun;
    renderIndex();
    window.addEventListener("pageshow", event => {
      if (event.persisted) {
        platformBusy = false;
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
