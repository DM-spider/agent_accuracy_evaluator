// 人工复核说明面板（append-only CSV，不建库表）。
import { escapeHtml, localTime, getCaseAnnotations, postVerdict } from "../api.js";
import { verdictLabel, REVIEW_COPY } from "../copy.js";
import { dimensionLabels, dualDimensionLabels } from "./diff.js";

export const annotationReasons = [
  ["EXTRACT_MISS", "抽取没抓到"],
  ["THRESHOLD_STRICT", "判定太严"],
  ["LLM_MISJUDGE", "LLM 判错"],
  ["CONTRACT_WRONG", "契约或基准错"],
  ["SCOPE_MISS", "范围理解错"],
  ["OTHER", "其他"],
];

export function annotationMismatchDims(judgment, isDual = false) {
  const dims = (judgment || {}).dimensions || {};
  const labels = isDual ? dualDimensionLabels : dimensionLabels;
  return Object.keys(labels).filter(key => (dims[key] || {}).status === "MISMATCH");
}

export function annotationChips(selected, isDual = false) {
  const labels = isDual ? dualDimensionLabels : dimensionLabels;
  return Object.entries(labels).map(([key, label]) => {
    const on = selected.includes(key);
    return `<label class="annotation-chip${on ? " is-on" : ""}" data-dimension="${escapeHtml(key)}">
      <input type="checkbox" value="${escapeHtml(key)}"${on ? " checked" : ""}>${escapeHtml(label)}
    </label>`;
  }).join("");
}

export function annotationHistory(rows) {
  if (!rows.length) return `<p class="annotation-empty">${REVIEW_COPY.emptyHistory}</p>`;
  return `<h4>${REVIEW_COPY.history}</h4>${rows.map(row => `
    <div class="annotation-entry">
      <time>${escapeHtml(localTime(row.created_at))}</time>
      <span>${escapeHtml(verdictLabel(row.auto_verdict))} <span class="annotation-arrow">→</span> <strong>${escapeHtml(verdictLabel(row.manual_verdict))}</strong></span>
      <span class="annotation-reason">${escapeHtml(row.reason_label || row.reason_code || "")}</span>
      ${(row.dimensions || []).length ? `<span class="annotation-dims">${row.dimensions.map(key => escapeHtml(dimensionLabels[key] || dualDimensionLabels[key] || key)).join("、")}</span>` : ""}
      ${row.note ? `<span class="annotation-note">${escapeHtml(row.note)}</span>` : ""}
      ${row.annotator ? `<span class="annotation-by">${escapeHtml(row.annotator)}</span>` : ""}
    </div>`).join("")}`;
}

export async function loadCaseAnnotations(runId, caseId) {
  try {
    const data = await getCaseAnnotations(runId, caseId);
    return data.annotations || [];
  } catch (error) {
    return [];
  }
}

export function renderAnnotationPanel(runId, caseId, judgment, rows, isDual = false) {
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
      <span class="annotation-kicker">${REVIEW_COPY.reason}</span>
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
      await postVerdict(runId, caseId, {
        verdict: manual,
        reason_code: panel.querySelector("#annotation-reason").value,
        dimensions,
        note: panel.querySelector("#annotation-note").value.trim(),
        evidence: panel.querySelector("#annotation-evidence").value.trim(),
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
