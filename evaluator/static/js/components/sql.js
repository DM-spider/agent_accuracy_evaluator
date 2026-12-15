// SQL 快照、SQL 模板面板与程序复核（逐行比对）渲染。
import { escapeHtml, errorText, formatSqlValue, infoRows, duration } from "../api.js";

export function sqlTable(snapshot, resultsOnly = false) {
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

export function renderSqlPanel(sql, contract) {
  const template = sql.sql_template || (contract && contract.sql_template) || "";
  return `<div class="sql-layout"><section><h3>SQL 模板</h3><pre class="sql-code">${escapeHtml(template || "无")}</pre>
    </section>
    <section><h3>绑定参数</h3><pre>${escapeHtml(JSON.stringify(sql.params || {}, null, 2))}</pre></section></div>
    ${sql.error ? `<h3>查询错误</h3><pre>${escapeHtml(errorText(sql.error))}</pre>` : ""}`;
}

// 程序按契约容差做的逐行比对。不可比时说明原因，由 LLM 语义判分兜底。
export function reconciliationRows(recon) {
  if (!recon) return '<p class="empty">本条结果产生于程序复核上线前，重跑后可看到</p>';
  if (!recon.available) {
    const reason = { no_table: "回答里没有可解析的表格", no_sql_rows: "基准没有返回数据", no_measure_columns: "表头对不上契约指标", no_row_key: "契约缺少行键" }[recon.reason] || recon.reason;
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

export function querySummaryHtml(sql, supplemental) {
  return `<div class="query-summary">${[["来源", supplemental ? "事后补查" : "原批次查询"], ["状态", sql.error ? "查询失败" : sql.columns ? "查询完成" : "未执行"], ["耗时", sql.columns ? duration(sql.latency_ms) : "未记录"], ["结果", `${(sql.rows || []).length} 行${sql.truncated ? "（已截断）" : ""}`]].map(([key, value]) => `<span>${escapeHtml(key)}：${escapeHtml(value)}</span>`).join("")}</div>`;
}
