// 后端接口封装与通用格式化工具（零构建原生 ES Module）。

export async function api(path, options) {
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

/* ===== 格式化 ===== */

export function escapeHtml(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

export function inlineMarkdown(value) {
  return escapeHtml(value).replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
}

export function pct(v) {
  if (v === null || v === undefined) return "—";
  return (Number(v) * 100).toFixed(1) + "%";
}

export function duration(v) {
  return v === null || v === undefined ? "未记录" : (Number(v) / 1000).toFixed(2) + " 秒";
}

export function compactDuration(ms) {
  const value = Number(ms);
  if (!Number.isFinite(value) || value <= 0) return "—";
  return (value / 1000).toFixed(value >= 10000 ? 1 : 2) + "秒";
}

export function traceDuration(ms) {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return "未记录";
  if (ms === 0) return "0秒";
  const tenths = Math.round(ms / 100);
  if (tenths < 600) return compactDuration(ms);
  return `${Math.floor(tenths / 600)}分${((tenths % 600) / 10).toFixed(1)}秒`;
}

export function metricValue(value, empty = "暂无题目") {
  return value === null || value === undefined ? empty : pct(value);
}

export function localTime(value) {
  if (!value) return "未记录";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString("zh-CN", { timeZone: "Asia/Shanghai", hour12: false });
}

// psycopg/pg8000 的错误是字典（M 是消息），直接 escapeHtml 只会得到 [object Object]。
export function errorText(value) {
  if (!value || typeof value !== "object") return value;
  return value.M || value.message || JSON.stringify(value);
}

export function formatSqlValue(value) {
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

export function comparisonNumber(value) {
  if (value === null || value === undefined || value === "") return null;
  const text = String(value).trim();
  if (!/^[+-]?(?:\d+|\d{1,3}(?:,\d{3})+)(?:\.\d+)?(?:[eE][+-]?\d+)?$/.test(text)) return null;
  const number = Number(text.replace(/,/g, ""));
  return Number.isFinite(number) ? number : null;
}

export function comparisonValue(value) {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "object") {
    if (Array.isArray(value)) return value.map(item => comparisonValue(item)).join(" / ");
    if ("column" in value && "sample" in value) {
      return value.sample ? `${value.column}（示例：${value.sample}）` : String(value.column);
    }
    try { return JSON.stringify(value); } catch { return String(value); }
  }
  const number = comparisonNumber(value);
  return number === null ? String(value) : number.toLocaleString("zh-CN", { maximumFractionDigits: 12 });
}

export function infoRows(entries) {
  return `<dl class="info-rows">${entries.map(([key, value]) => `<div><dt>${escapeHtml(key)}</dt><dd>${escapeHtml(value ?? "未记录")}</dd></div>`).join("")}</dl>`;
}

export function pathRunId() {
  const m = location.pathname.match(/\/runs\/([^/]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

export function pathCaseId() {
  const m = location.pathname.match(/\/cases\/([^/]+)/);
  return m ? decodeURIComponent(m[1]) : "";
}

/* ===== 接口 ===== */

export const getHealth = () => api("/api/health");
export const getCatalog = () => api("/api/catalog");
export const getRuns = () => api("/api/runs");
export const getRun = id => api(`/api/runs/${encodeURIComponent(id)}`);
export const getProgress = id => api(`/api/runs/${encodeURIComponent(id)}/progress`);
export const getRunCases = (id, params) => api(`/api/runs/${encodeURIComponent(id)}/cases?` + params.toString());
export const getCase = (runId, caseId) => api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}`);
export const getCaseAnnotations = (runId, caseId) => api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/annotations`);
export const getReportCases = () => api("/api/report-cases");
export const getReferenceSets = () => api("/api/reference-sets");
export const importReferenceCsv = payload => api("/api/reference-sets/import-csv", { method: "POST", body: JSON.stringify(payload) });
export const postVerdict = (runId, caseId, body) => api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/verdict`, { method: "POST", body: JSON.stringify(body) });
export const postSqlRecheck = (runId, caseId, params) => api(`/api/runs/${encodeURIComponent(runId)}/cases/${encodeURIComponent(caseId)}/sql-recheck`, { method: "POST", body: JSON.stringify({ params }) });
export const postRun = body => api("/api/runs", { method: "POST", body: JSON.stringify(body) });

export const getPlatformStatus = (query = "") => api(`/api/platform/status${query}`);
export const getCaptcha = slot => api(`/api/platform/auth/captcha?slot=${encodeURIComponent(slot)}`);
export const postLogin = payload => api("/api/platform/auth/login", { method: "POST", body: JSON.stringify(payload) });
export const postLogout = body => api("/api/platform/auth/logout", { method: "POST", body: JSON.stringify(body) });
export const postClearSaved = body => api("/api/platform/auth/clear-saved", { method: "POST", body: JSON.stringify(body) });
export const getTemplates = () => api("/api/platform/templates?slot=secondary");
export const postTemplate = body => api("/api/platform/template", { method: "POST", body: JSON.stringify(body) });
export const postPlatformSession = body => api("/api/platform/sessions", { method: "POST", body: JSON.stringify(body) });
export const postConfirmIdle = body => api("/api/platform/confirm-idle", { method: "POST", body: JSON.stringify(body) });
