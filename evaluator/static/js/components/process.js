// 智能体执行过程：运行概览、执行时间轴、执行结果、过程评测、执行器分段计时。
import { escapeHtml, errorText, infoRows, duration, compactDuration, traceDuration, localTime } from "../api.js";

export const stepStatusLabels = { ok: "成功", empty: "空结果", error: "失败", timeout: "超时", pending: "未完成", unknown: "未记录" };
export const stepTypeLabels = { tool: "取数", shell: "命令", poll: "轮询" };
export const stepFlagLabels = {
  TOOL_TIMEOUT: "存在工具超时",
  TOOL_ERROR: "存在工具失败",
  EMPTY_RESULT_HIGH: "空结果占比高",
  MANY_STEPS: "步骤偏多",
  TRACE_TRUNCATED: "过程记录被截断",
};

// 智能体运行概览：把「运行信息」和「过程统计」合成一块，过程信号不参与评分口径。
export function agentOverview(result, timing, process) {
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
export function legacyEvents(resp) {
  const events = Array.isArray(resp.events) ? resp.events : [];
  if (!events.length) return '<p class="empty">本题没有记录到事件。</p>';
  const rows = events.slice(0, 80).map(event => `<tr><td>${traceDuration(event.elapsed_ms)}</td><td>${escapeHtml(event.type || "")}</td></tr>`).join("");
  return `<p class="note">本题产生于过程采集上线前，只记录了事件类型与时刻，没有工具调用、参数和返回内容。重新跑一批即可看到完整执行时间轴。</p>
    <table class="caliber-table"><thead><tr><th>时刻</th><th>事件</th></tr></thead><tbody>${rows}</tbody></table>`;
}

// 执行结果：这一轮到底有没有完整拿到回答。
export function executionResult(result, resp, logs) {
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
export function processReviewPanel(review, hasProcess, narrative) {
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

export function timelineEntry(entry) {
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

export function processTimeline(process) {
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

export function performanceTrace(performance) {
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

export function agentRequestResponseBlock(title, raw, fallbackStatus) {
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
