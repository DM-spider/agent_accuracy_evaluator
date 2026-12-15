// 平台连接抽屉：从顶栏状态胶囊滑出，容纳登录、验证码、保存密码、模板、会话续接/新建/解除暂停。
import { escapeHtml } from "../api.js";
import { PLATFORM_BADGE } from "../copy.js";
import state from "../state.js";
import {
  platformSlots, slotEl, getSlotState, slotPendingSessions, platformStatusMatchesBackend,
  platformSessionLabel, backendSupportsSlots, platformListeners, notifyPlatformChange,
  refreshPlatformStatus, ensureVisibleCaptchas, loginSlotAccount, logoutSlotAccount,
  clearSlotSavedCredentials, platformSlotAction, createSlotSession, confirmSlotIdle,
  resumeLatestSession, loadSecondaryTemplates, selectSecondaryTemplate, showSlotCaptcha,
  slotConnected, secondaryAvailable,
} from "../platform.js";

const cardCache = new Map();
const WB = "workbench-";

// 生成某个槽位的连接卡片 HTML（与旧 index.html 平台卡片一致，保留原有 id 以便复用逻辑）。
function slotCardHtml(slot, hidden = false) {
  const cfg = platformSlots[slot];
  const suffix = slot === "secondary" ? "-secondary" : "";
  const label = slot === "secondary" ? "智能体 B（通用工作空间）" : "智能体 A（漏损工作台）";
  const referer = cfg.defaultReferer;
  const title = slot === "secondary" ? "登录智能体 B 平台账号" : "登录智能体 A 平台账号";
  const note = slot === "secondary"
    ? "双智能体对比专用，与平台 A 独立登录与建会话"
    : "密码仅存于本机受保护文件，不写入测评数据";
  const templateRow = slot === "secondary" ? `
          <div class="platform-template-row" id="platform-template-row-secondary" hidden>
            <label for="platform-template-secondary">目标智能体</label>
            <div class="platform-template-controls">
              <select id="platform-template-secondary">
                <option value="">默认通用对话（不指定模板）</option>
              </select>
              <button class="btn ghost" id="platform-template-refresh-secondary" type="button">刷新列表</button>
            </div>
            <p class="platform-note" id="platform-template-note-secondary" hidden></p>
          </div>` : "";
  const sessionHelp = slot === "secondary"
    ? "测试会话直接创建在通用工作空间的任务区，首题发出后生成具体会话。浏览器里的工作台账号需与这里一致；自动测评进行中请保持该会话页面关闭。"
    : "测试会话直接创建在业务工作台的任务区，不创建项目空间。首题发出后生成具体会话。浏览器里的工作台账号需与这里一致；工作台任务列表需要手动刷新后查看。自动测评进行中请保持该会话页面关闭，否则会抢占同一会话的消息流。";
  return `
    <section class="platform-card platform-card-${slot === "secondary" ? "b" : "a"}" id="platform-card-${slot === "secondary" ? "secondary" : "primary"}"${hidden ? " hidden" : ""}>
      <div class="platform-card-head">
        <div class="platform-card-title">
          <strong id="platform-title-${slot === "secondary" ? "secondary" : "primary"}">${escapeHtml(label)}</strong>
          <span class="platform-referer" id="platform-referer-${slot === "secondary" ? "secondary" : "primary"}">${escapeHtml(referer)}</span>
        </div>
        <span class="platform-badge" id="platform-badge-${slot === "secondary" ? "secondary" : "primary"}">${PLATFORM_BADGE.checking}</span>
      </div>
      <form class="platform-login" id="platform-login${suffix}" autocomplete="off" hidden>
        <div class="platform-login-head">
          <strong>${escapeHtml(title)}</strong>
          <span>${escapeHtml(note)}</span>
        </div>
        <div class="platform-saved-row" id="${WB}saved-row${suffix}" hidden>
          <span class="saved-badge" id="${WB}saved-hint${suffix}" hidden>已保留密码 · 输入验证码即可登录</span>
          <button class="btn-link" id="${WB}clear-saved${suffix}" type="button" hidden>清除已存密码</button>
        </div>
        <label>
          账号
          <input id="${WB}account${suffix}" name="username${slot === "secondary" ? "_secondary" : ""}" autocomplete="off" required>
        </label>
        <label>
          密码
          <input id="${WB}password${suffix}" name="password${slot === "secondary" ? "_secondary" : ""}" type="password" autocomplete="off" placeholder="请输入密码" required>
        </label>
        <label class="platform-captcha-label">
          验证码
          <span class="captcha-field">
            <input id="${WB}vcode${suffix}" name="verification_code${slot === "secondary" ? "_secondary" : ""}" inputmode="numeric" maxlength="12" autocomplete="off" required>
            <img id="${WB}captcha${suffix}" alt="" aria-hidden="true" title="点击刷新验证码">
          </span>
        </label>
        <div class="platform-login-footer">
          <label class="remember-check">
            <input id="${WB}remember${suffix}" type="checkbox">
            <span>保留账号密码（仅存本机）</span>
          </label>
          <div class="platform-login-actions">
            <button class="btn" id="${WB}login-submit${suffix}" type="submit">登录并连接</button>
            <button class="btn ghost" id="${WB}captcha-refresh${suffix}" type="button">刷新验证码</button>
          </div>
        </div>
      </form>
      ${templateRow}
      <div class="nav platform-status-row">
        <span id="platform-status${suffix}" role="status" aria-atomic="true">正在检查真实接口</span>
        <button class="btn ghost" id="resume-platform-session${suffix}" type="button" hidden>继续上次会话</button>
        <button class="btn ghost" id="new-platform-session${suffix}" type="button" hidden>新建测试会话</button>
        <a class="btn ghost" id="open-${WB}session${suffix}" target="_blank" rel="noopener" hidden>在工作台打开（需同账号）</a>
        <button class="btn ghost" id="${WB}logout${suffix}" type="button" hidden>切换账号</button>
      </div>
      <p class="platform-note" id="platform-session-help${suffix}" hidden>${escapeHtml(sessionHelp)}</p>
      <div class="nav" id="pending-platform-sessions${suffix}" hidden>
        <label for="pending-platform-session${suffix}">待确认会话</label>
        <select id="pending-platform-session${suffix}"></select>
        <button class="btn ghost" id="confirm-idle${suffix}" type="button">解除暂停</button>
      </div>
      <p id="platform-error${suffix}" class="platform-error" role="alert"></p>
    </section>`;
}

export function buildConnectorDrawer(drawer, overlay) {
  // 渲染抽屉内容（只渲染一次，之后依赖 paint 更新）
  drawer.innerHTML = `
    <div class="drawer-head">
      <h2>平台连接</h2>
      <button type="button" class="btn ghost" id="connector-close" aria-label="关闭平台连接抽屉">关闭</button>
    </div>
    <div class="drawer-body" id="connector-body">
      <div class="connector-mode-switch" id="connector-slot-switch" role="radiogroup" aria-label="被测平台">
        <button type="button" class="mode-seg is-active" data-single-slot="primary" role="radio" aria-checked="true">智能体 A</button>
        <button type="button" class="mode-seg" data-single-slot="secondary" role="radio" aria-checked="false">智能体 B</button>
      </div>
      <p class="platform-note" id="single-slot-hint" hidden></p>
      <div class="platform-grid single-slot" id="platform-grid">
        ${slotCardHtml("primary")}
        ${slotCardHtml("secondary", true)}
      </div>
      <div class="connector-health" id="connector-health"></div>
    </div>`;
  // 绑定事件
  drawer.querySelector("#connector-close").onclick = () => closeConnectorDrawer();
  overlay.onclick = () => closeConnectorDrawer();
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && state.platform.drawerOpen) closeConnectorDrawer();
  });
  bindSlotEvents("primary");
  bindSlotEvents("secondary");
  drawer.querySelectorAll("#connector-slot-switch [data-single-slot]").forEach(btn => {
    btn.onclick = () => setConnectorSlot(btn.dataset.singleSlot);
  });
  const templateSelect = slotEl("secondary", "templateSelect");
  if (templateSelect) templateSelect.onchange = () => selectSecondaryTemplate({ slotVisible });
  const templateRefresh = slotEl("secondary", "templateRefresh");
  if (templateRefresh) templateRefresh.onclick = () => loadSecondaryTemplates(true, { slotVisible });
}

export function openConnectorDrawer() {
  const drawer = document.getElementById("connector-drawer");
  const overlay = document.getElementById("connector-overlay");
  if (!drawer) return;
  state.platform.drawerOpen = true;
  drawer.classList.add("open");
  drawer.setAttribute("aria-hidden", "false");
  overlay.hidden = false;
  paintConnector();
  ensureVisibleCaptchas({ slotVisible }).catch(() => {});
}

export function closeConnectorDrawer() {
  const drawer = document.getElementById("connector-drawer");
  const overlay = document.getElementById("connector-overlay");
  if (!drawer) return;
  state.platform.drawerOpen = false;
  drawer.classList.remove("open");
  drawer.setAttribute("aria-hidden", "true");
  overlay.hidden = true;
}

export function setConnectorSlot(slot) {
  if (!secondaryAvailable()) return;
  state.platform.currentSlot = slot === "secondary" ? "secondary" : "primary";
  notifyPlatformChange();
  ensureVisibleCaptchas({ slotVisible }).catch(() => {});
}

// 抽屉里平台卡片是否可见：始终展示当前被测槽位（dual 同时展示 A/B）
export function slotVisible(slot) {
  // 登录表单只在连接抽屉打开时展示，验证码也随之按需拉取，避免首页加载即拉验证码。
  if (!state.platform.drawerOpen) return false;
  if (!backendSupportsSlots()) return slot === "primary";
  if (!state.platform.raw?.enabled || !state.platform.raw?.slots?.secondary) return slot === "primary";
  if (state.wizard.mode === "dual_agent") return true;
  if (state.wizard.mode === "report") return slot === "primary";
  return slot === state.platform.currentSlot;
}

/* ===== 平台卡片绘制 ===== */

export function paintConnector() {
  const platform = state.platform.raw;
  if (!platform) return;
  const grid = document.getElementById("platform-grid");
  const hasSecondary = Boolean(getSlotState("secondary", platform));
  if (grid) grid.classList.toggle("single-slot", !hasSecondary || state.wizard.mode !== "dual_agent");

  // 连接抽屉内的双平台切换：单账号模式下 A/B 切换
  const slotSwitch = document.getElementById("connector-slot-switch");
  const singleHint = document.getElementById("single-slot-hint");
  const isDual = state.wizard.mode === "dual_agent";
  const secondary = secondaryAvailable();
  if (slotSwitch) slotSwitch.hidden = isDual || !secondary || !platform.enabled;
  if (singleHint) {
    singleHint.hidden = state.wizard.mode !== "report";
    singleHint.textContent = state.wizard.mode === "report" ? "报告评测使用漏损工作台（A）。" : "";
  }
  document.querySelectorAll("#connector-slot-switch [data-single-slot]").forEach(btn => {
    const active = btn.dataset.singleSlot === state.platform.currentSlot;
    btn.classList.toggle("is-active", active);
    btn.setAttribute("aria-checked", String(active));
  });

  paintSlotStatus("primary");
  paintSlotStatus("secondary");
}

function syncSlotSavedPasswordUi(slot) {
  const data = getSlotState(slot);
  const ui = state.platform.slots[slot];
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
  const ui = state.platform.slots.secondary;
  const row = slotEl("secondary", "templateRow");
  const select = slotEl("secondary", "templateSelect");
  const refreshBtn = slotEl("secondary", "templateRefresh");
  const note = slotEl("secondary", "templateNote");
  if (!row || !select) return;

  const show = Boolean(state.platform.raw?.enabled && data && data.connected && data.supports_template_selection !== false);
  row.hidden = !show;
  if (!show) return;

  const busy = state.wizard.submitting || state.platform.busy || ui.busy || ui.templatesLoading || Boolean(state.platform.raw?.active);
  select.disabled = busy;
  if (refreshBtn) refreshBtn.disabled = busy;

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
  const platform = state.platform.raw;
  const card = slotEl(slot, "card");
  if (!platform || !card) return;
  const data = getSlotState(slot, platform);
  const ui = state.platform.slots[slot];
  if (!data) { card.hidden = true; return; }
  card.hidden = !slotVisible(slot);

  const { enabled, active, password_login_available: passwordLoginAvailable } = platform;
  const currentBackend = platformStatusMatchesBackend(platform);
  const connected = Boolean(data.connected);
  const selected = data.selected_session || null;
  const blocked = Boolean(data.blocked || selected?.blocked);
  const pendingSessions = slotPendingSessions(data);
  const busy = state.platform.busy || ui.busy || state.wizard.submitting;

  const titleEl = slotEl(slot, "title");
  if (titleEl && data.label) titleEl.textContent = data.label;
  const refererEl = slotEl(slot, "referer");
  if (refererEl && data.referer) refererEl.textContent = data.referer;

  const badgeEl = slotEl(slot, "badge");
  if (badgeEl) {
    badgeEl.className = "platform-badge";
    if (!currentBackend) {
      badgeEl.textContent = PLATFORM_BADGE.versionMismatch;
      badgeEl.classList.add("is-blocked");
    } else if (!enabled) {
      badgeEl.textContent = PLATFORM_BADGE.disabled;
    } else if (blocked) {
      badgeEl.textContent = PLATFORM_BADGE.blocked;
      badgeEl.classList.add("is-blocked");
    } else if (connected && selected) {
      badgeEl.textContent = PLATFORM_BADGE.sessionReady;
      badgeEl.classList.add("is-ready");
    } else if (connected) {
      badgeEl.textContent = data.latest_session ? PLATFORM_BADGE.loggedInResume : PLATFORM_BADGE.loggedInPending;
      badgeEl.classList.add("is-connected");
    } else {
      badgeEl.textContent = PLATFORM_BADGE.loggedOut;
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
      : (enabled ? current : "真实接口 · 常规接口");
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

export function bindSlotEvents(slot) {
  const loginForm = slotEl(slot, "loginForm");
  if (loginForm) {
    loginForm.onsubmit = event => { loginSlotAccount(slot, event, { slotVisible }).catch(() => {}); };
  }
  const accountInput = slotEl(slot, "account");
  if (accountInput) accountInput.addEventListener("input", () => syncSlotSavedPasswordUi(slot));
  const passwordInput = slotEl(slot, "password");
  if (passwordInput) passwordInput.addEventListener("input", () => syncSlotSavedPasswordUi(slot));
  const captchaImg = slotEl(slot, "captcha");
  if (captchaImg) captchaImg.onclick = () => showSlotCaptcha(slot, { slotVisible });
  const captchaRefresh = slotEl(slot, "captchaRefresh");
  if (captchaRefresh) captchaRefresh.onclick = () => showSlotCaptcha(slot, { slotVisible });
  const clearSavedBtn = slotEl(slot, "clearSaved");
  if (clearSavedBtn) clearSavedBtn.onclick = () => clearSlotSavedCredentials(slot);
  const logoutBtn = slotEl(slot, "logout");
  if (logoutBtn) logoutBtn.onclick = () => platformSlotAction(slot, () => logoutSlotAccount(slot), { slotVisible });
  const newSessionBtn = slotEl(slot, "newSession");
  if (newSessionBtn) newSessionBtn.onclick = () => platformSlotAction(slot, () => createSlotSession(slot), { slotVisible });
  const resumeSessionBtn = slotEl(slot, "resumeSession");
  if (resumeSessionBtn) resumeSessionBtn.onclick = () => resumeLatestSession(slot);
  const confirmIdleBtn = slotEl(slot, "confirmIdle");
  if (confirmIdleBtn) confirmIdleBtn.onclick = () => confirmSlotIdle(slot);
}

/* ===== 顶栏连接状态胶囊 ===== */

export function paintPlatformCapsules() {
  const box = document.getElementById("platform-capsules");
  if (!box) return;
  const platform = state.platform.raw;
  const slots = [
    ["primary", "智能体 A"],
    ["secondary", "智能体 B"],
  ];
  const raw = platform?.slots;
  box.innerHTML = slots.map(([slot, name]) => {
    const data = getSlotState(slot, platform);
    if (slot === "secondary" && !data) return "";
    let stateClass = "is-checking";
    let text = PLATFORM_BADGE.checking;
    if (platform) {
      if (!platformStatusMatchesBackend(platform)) { stateClass = "is-bad"; text = PLATFORM_BADGE.versionMismatch; }
      else if (!platform.enabled) { stateClass = "is-idle"; text = PLATFORM_BADGE.disabled; }
      else if (data?.connected && data?.selected_session) { stateClass = "is-ok"; text = "会话就绪"; }
      else if (data?.connected) { stateClass = "is-ok"; text = "已登录"; }
      else { stateClass = "is-idle"; text = PLATFORM_BADGE.loggedOut; }
    }
    return `<button type="button" class="capsule ${stateClass}" data-connector-slot="${slot}" title="点击查看平台连接与登录">
      <span class="capsule-dot"></span><span>${escapeHtml(name)} · ${escapeHtml(text)}</span></button>`;
  }).join("");
  box.querySelectorAll("[data-connector-slot]").forEach(btn => {
    btn.onclick = () => openConnectorDrawer();
  });
}

export { platformListeners, refreshPlatformStatus };
