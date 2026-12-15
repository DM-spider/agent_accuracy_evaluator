// 平台连接状态机：槽位（A/B）、登录、验证码、模板、测试会话。
// 只负责数据与 API 交互，界面渲染由 components/connector.js 与 pages/index.js 负责。
import {
  getPlatformStatus, getCaptcha, postLogin, postLogout, postClearSaved,
  getTemplates, postTemplate, postPlatformSession, postConfirmIdle,
} from "./api.js";
import state from "./state.js";

const WB = "workbench-";

export const platformSlots = {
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
      account: `${WB}account`,
      password: `${WB}password`,
      vcode: `${WB}vcode`,
      captcha: `${WB}captcha`,
      loginSubmit: `${WB}login-submit`,
      captchaRefresh: `${WB}captcha-refresh`,
      savedRow: `${WB}saved-row`,
      savedHint: `${WB}saved-hint`,
      clearSaved: `${WB}clear-saved`,
      remember: `${WB}remember`,
      status: "platform-status",
      resumeSession: "resume-platform-session",
      newSession: "new-platform-session",
      openWorkbench: `open-${WB}session`,
      logout: `${WB}logout`,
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
      account: `${WB}account-secondary`,
      password: `${WB}password-secondary`,
      vcode: `${WB}vcode-secondary`,
      captcha: `${WB}captcha-secondary`,
      loginSubmit: `${WB}login-submit-secondary`,
      captchaRefresh: `${WB}captcha-refresh-secondary`,
      savedRow: `${WB}saved-row-secondary`,
      savedHint: `${WB}saved-hint-secondary`,
      clearSaved: `${WB}clear-saved-secondary`,
      remember: `${WB}remember-secondary`,
      status: "platform-status-secondary",
      resumeSession: "resume-platform-session-secondary",
      newSession: "new-platform-session-secondary",
      openWorkbench: `open-${WB}session-secondary`,
      logout: `${WB}logout-secondary`,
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

export const platformListeners = new Set();
export function onPlatformChange(fn) { platformListeners.add(fn); return () => platformListeners.delete(fn); }
export function notifyPlatformChange() { for (const fn of [...platformListeners]) { try { fn(); } catch (e) { console.error(e); } } }

export function slotEl(slot, key) {
  const id = platformSlots[slot]?.ids?.[key];
  return id ? document.getElementById(id) : null;
}

export function backendSupportsSlots(platform = state.platform.raw) {
  return Boolean(platform && platform.slots && typeof platform.slots === "object");
}

export function getSlotState(slot, platform = state.platform.raw) {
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

export function slotPendingSessions(slotData) {
  return Array.isArray(slotData?.pending_sessions) ? slotData.pending_sessions : [];
}

export function platformStatusMatchesBackend(platform) {
  return typeof platform?.password_login_available === "boolean"
    && (Array.isArray(platform?.pending_sessions) || Boolean(platform?.slots));
}

export function platformSessionLabel(ref) {
  return `测评-${String(ref || "").slice(0, 8)}`;
}

export function isSlotReady(slot, platform = state.platform.raw) {
  if (!platform) return false;
  if (!platform.enabled) return slot === "primary";
  const data = getSlotState(slot, platform);
  return Boolean(data && data.connected && data.selected_session && !data.blocked);
}

export function slotConnected(slot, platform = state.platform.raw) {
  if (!platform) return false;
  if (!platform.enabled) return slot === "primary";
  const data = getSlotState(slot, platform);
  return Boolean(data && data.connected && !data.blocked);
}

export function secondaryAvailable() {
  return Boolean(state.platform.raw?.enabled && state.platform.raw?.slots?.secondary);
}

export function activeEvaluationSlot() {
  return state.wizard.mode === "report" ? "primary" : state.platform.currentSlot;
}

export function defaultAgentBName() {
  const secondary = getSlotState("secondary");
  return state.platform.slots.secondary.selectedTemplateName
    || secondary?.saved_account?.selected_template_name
    || "通用工作空间（B）";
}

export function autoAgentNameFor(slot) {
  return slot === "secondary" ? defaultAgentBName() : "water-loss-agent";
}

/* ===== 刷新状态 ===== */

export async function refreshPlatformStatus() {
  const seq = ++state.platform.statusSeq;
  const params = new URLSearchParams();
  const primaryRef = sessionStorage.getItem(platformSlots.primary.sessionKey);
  const secondaryRef = sessionStorage.getItem(platformSlots.secondary.sessionKey);
  if (primaryRef) params.set("session_ref", primaryRef);
  if (secondaryRef) params.set("secondary_session_ref", secondaryRef);
  const query = params.toString() ? `?${params.toString()}` : "";
  const next = await getPlatformStatus(query);
  if (seq !== state.platform.statusSeq) return null;
  state.platform.raw = next;

  // 当前模式的持久偏好落在不可用的后端能力上时回退
  if ((!next.enabled && state.wizard.mode === "report") ||
      (next.enabled && !next.slots?.secondary && state.wizard.mode === "dual_agent")) {
    state.wizard.mode = "sql_benchmark";
    const scope = document.getElementById("scope");
    if (scope) scope.value = "sequential10";
  }
  if (!next.enabled || !next.slots?.secondary) state.platform.currentSlot = "primary";

  for (const slot of ["primary", "secondary"]) {
    const cfg = platformSlots[slot];
    const ui = state.platform.slots[slot];
    const data = getSlotState(slot, state.platform.raw);
    const storedRef = sessionStorage.getItem(cfg.sessionKey);
    if (storedRef && !data?.selected_session) {
      sessionStorage.removeItem(cfg.sessionKey);
      ui.creationRequestId = null;
    }
  }

  const secondary = getSlotState("secondary", state.platform.raw);
  if (secondary?.connected) {
    const ui = state.platform.slots.secondary;
    ui.selectedTemplateId = secondary.saved_account?.selected_template_id || "";
    ui.selectedTemplateName = secondary.saved_account?.selected_template_name || "";
    const select = slotEl("secondary", "templateSelect");
    if (select) select.value = ui.selectedTemplateId;
  } else {
    const ui = state.platform.slots.secondary;
    ui.selectedTemplateId = "";
    ui.selectedTemplateName = "";
    ui.templatesLoadedFor = null;
    ui.templates = [];
    ui.templateChangedAfterSession = false;
  }

  notifyPlatformChange();
  if (secondary?.connected && secondary.supports_template_selection !== false) {
    loadSecondaryTemplates(false);
  }
  return next;
}

/* ===== 模板（智能体 B 的通用工作空间） ===== */

export async function loadSecondaryTemplates(force = false, { slotVisible = () => true } = {}) {
  const secondary = getSlotState("secondary");
  const ui = state.platform.slots.secondary;
  if (!state.platform.raw?.enabled || !slotVisible("secondary") || !secondary?.connected || secondary.supports_template_selection === false) return;
  const accountKey = secondary.account_name || "__connected__";
  if (!force && (ui.templatesLoading || ui.templatesLoadedFor === accountKey)) return;

  const errorBox = slotEl("secondary", "error");
  ui.templatesLoading = true;
  notifyPlatformChange();
  try {
    const data = await getTemplates();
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
    if (!state.wizard.agentBNameDirty) {
      const inputB = document.getElementById("agent-b-name");
      if (inputB) inputB.value = defaultAgentBName();
    }
    notifyPlatformChange();
  } catch (error) {
    if (getSlotState("secondary") !== secondary) return;
    if (error.code === "platform_auth_expired") {
      await refreshPlatformStatus().catch(() => {});
      await ensureVisibleCaptchas({ slotVisible });
    }
    if (errorBox) errorBox.textContent = `获取智能体列表失败：${error.message}`;
  } finally {
    ui.templatesLoading = false;
    notifyPlatformChange();
    if (getSlotState("secondary") !== secondary) loadSecondaryTemplates(false, { slotVisible });
  }
}

export async function selectSecondaryTemplate({ slotVisible } = {}) {
  const select = slotEl("secondary", "templateSelect");
  const errorBox = slotEl("secondary", "error");
  if (!select) return;
  const ui = state.platform.slots.secondary;
  const templateId = select.value || "";
  const chosen = ui.templates.find(item => item.id === templateId);
  const templateName = chosen ? chosen.name : "";
  if (errorBox) errorBox.textContent = "";
  ui.busy = true;
  notifyPlatformChange();
  try {
    await postTemplate({ slot: "secondary", template_id: templateId, template_name: templateName });
    ui.selectedTemplateId = templateId;
    ui.selectedTemplateName = templateName;
    const hadSession = Boolean(getSlotState("secondary")?.selected_session);
    sessionStorage.removeItem(platformSlots.secondary.sessionKey);
    ui.creationRequestId = null;
    ui.templateChangedAfterSession = hadSession;
    if (!state.wizard.agentBNameDirty) {
      const inputB = document.getElementById("agent-b-name");
      if (inputB) inputB.value = defaultAgentBName();
    }
    await refreshPlatformStatus();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
    select.value = ui.selectedTemplateId || "";
  } finally {
    ui.busy = false;
    notifyPlatformChange();
  }
}

/* ===== 验证码 / 登录 / 登出 / 保存密码 ===== */

export async function refreshSlotCaptcha(slot, { slotVisible = () => true } = {}) {
  const ui = state.platform.slots[slot];
  const data = getSlotState(slot);
  if (!slotVisible(slot) || ui.captchaLoading || !state.platform.raw?.password_login_available || !data) return;
  const image = slotEl(slot, "captcha");
  const code = slotEl(slot, "vcode");
  if (!image || !code) return;
  ui.captchaLoading = true;
  ui.challengeId = null;
  image.removeAttribute("src");
  code.value = "";
  notifyPlatformChange();
  try {
    const challenge = await getCaptcha(slot);
    ui.challengeId = challenge.challenge_id;
    image.src = challenge.image;
  } finally {
    ui.captchaLoading = false;
    notifyPlatformChange();
  }
}

export async function showSlotCaptcha(slot, opts = {}) {
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  try {
    await refreshSlotCaptcha(slot, opts);
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  }
}

export async function ensureVisibleCaptchas({ slotVisible = () => true } = {}) {
  if (!state.platform.raw?.password_login_available) return;
  const tasks = [];
  for (const slot of ["primary", "secondary"]) {
    if (!slotVisible(slot)) continue;
    const data = getSlotState(slot);
    const ui = state.platform.slots[slot];
    if (data && !data.connected && !ui.challengeId && !ui.captchaLoading) {
      tasks.push(showSlotCaptcha(slot, { slotVisible }));
    }
  }
  if (tasks.length) await Promise.all(tasks);
}

export async function loginSlotAccount(slot, event, opts = {}) {
  event?.preventDefault();
  const ui = state.platform.slots[slot];
  if (!ui.challengeId) {
    await showSlotCaptcha(slot, opts);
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

  const supportsSlots = backendSupportsSlots() || state.platform.raw?.saved_account !== undefined;
  const payload = supportsSlots
    ? {
      slot, challenge_id: ui.challengeId, account,
      password: useSavedPassword ? "" : rawPassword,
      verification_code: codeNode.value.trim(),
      use_saved_password: useSavedPassword,
      remember_credentials: rememberCredentials,
    }
    : { challenge_id: ui.challengeId, account, password: rawPassword, verification_code: codeNode.value.trim() };

  ui.busy = true;
  notifyPlatformChange();
  try {
    await postLogin(payload);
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
    await refreshSlotCaptcha(slot, opts).catch(() => {});
    throw error;
  } finally {
    payload.password = "";
    passwordNode.value = "";
    ui.busy = false;
    notifyPlatformChange();
  }
}

export async function logoutSlotAccount(slot) {
  const ui = state.platform.slots[slot];
  const body = backendSupportsSlots() ? { slot, clear_saved: false } : {};
  await postLogout(body);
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

export async function clearSlotSavedCredentials(slot, { confirmFn = window.confirm } = {}) {
  if (!confirmFn("确定清除本机保留的该平台账号与密码？清除后下次登录需重新输入密码。")) return;
  const ui = state.platform.slots[slot];
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  ui.busy = true;
  notifyPlatformChange();
  try {
    await postClearSaved({ slot });
    ui.accountPrefilled = false;
    ui.lastSavedAccount = "";
    const passwordNode = slotEl(slot, "password");
    if (passwordNode) passwordNode.value = "";
    await refreshPlatformStatus();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  } finally {
    ui.busy = false;
    notifyPlatformChange();
  }
}

/* ===== 测试会话 ===== */

export async function createSlotSession(slot) {
  const ui = state.platform.slots[slot];
  const cfg = platformSlots[slot];
  if (!ui.creationRequestId) {
    const bytes = crypto.getRandomValues(new Uint8Array(16));
    ui.creationRequestId = Array.from(bytes, byte => byte.toString(16).padStart(2, "0")).join("");
  }
  const body = backendSupportsSlots() ? { request_id: ui.creationRequestId, slot } : { request_id: ui.creationRequestId };
  if (slot === "secondary") body.template_id = state.platform.slots.secondary.selectedTemplateId;
  try {
    const created = await postPlatformSession(body);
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

export async function platformSlotAction(slot, action, opts = {}) {
  const ui = state.platform.slots[slot];
  if (state.platform.busy || ui.busy) return;
  state.platform.busy = true;
  const errorBox = slotEl(slot, "error");
  if (errorBox) errorBox.textContent = "";
  notifyPlatformChange();
  try {
    await action();
  } catch (error) {
    if (errorBox) errorBox.textContent = error.message;
  } finally {
    try { await refreshPlatformStatus(); }
    catch (error) { if (errorBox && !errorBox.textContent) errorBox.textContent = error.message; }
    state.platform.busy = false;
    const data = getSlotState(slot);
    if (state.platform.raw?.password_login_available && data && !data.connected && !ui.challengeId) {
      await refreshSlotCaptcha(slot, opts).catch(() => {});
    }
    notifyPlatformChange();
  }
}

export async function confirmSlotIdle(slot, { confirmFn = window.confirm } = {}) {
  const select = slotEl(slot, "pendingSelect");
  const data = getSlotState(slot);
  if (!select || !data) return;
  const value = select.value;
  const session = slotPendingSessions(data).find(item => item.ref === value);
  if (!session) return;
  const label = platformSessionLabel(session.ref);
  const remote = session.session_id ? `会话 ${session.session_id}` : `任务 ${session.task_id}`;
  if (!confirmFn(`已在业务网页确认「${label}」（${remote}）没有执行中的任务？`)) return;
  const body = { confirmed_idle: true, session_ref: session.ref, run_id: session.run_id };
  if (backendSupportsSlots()) body.slot = slot;
  return platformSlotAction(slot, () => postConfirmIdle(body));
}

export function resumeLatestSession(slot) {
  const latest = getSlotState(slot)?.latest_session;
  if (!latest?.ref) return;
  sessionStorage.setItem(platformSlots[slot].sessionKey, latest.ref);
  state.platform.slots[slot].creationRequestId = null;
  refreshPlatformStatus().catch(error => {
    const errorBox = slotEl(slot, "error");
    if (errorBox) errorBox.textContent = error.message;
  });
}
