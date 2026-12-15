// 轻量 Toast 提示组件：统一操作成功、复制成功、导入完成、接口报错反馈。

let container = null;

function ensureContainer() {
  if (container && document.body.contains(container)) return container;
  container = document.createElement("div");
  container.className = "toast-stack";
  container.setAttribute("aria-live", "polite");
  container.setAttribute("aria-atomic", "false");
  document.body.appendChild(container);
  return container;
}

/**
 * @param {string} message 提示文本
 * @param {{type?: 'info'|'success'|'error'|'warning', duration?: number}} options
 */
export function toast(message, options = {}) {
  if (!message) return;
  const type = options.type || "info";
  const duration = options.duration ?? (type === "error" ? 5000 : 2800);
  const stack = ensureContainer();
  const item = document.createElement("div");
  item.className = `toast toast-${type}`;
  item.setAttribute("role", type === "error" ? "alert" : "status");
  item.textContent = String(message);
  stack.appendChild(item);
  const remove = () => {
    item.classList.add("toast-leave");
    setTimeout(() => item.remove(), 180);
  };
  const timer = setTimeout(remove, duration);
  item.addEventListener("click", () => { clearTimeout(timer); remove(); });
  return item;
}

export function toastSuccess(message) { return toast(message, { type: "success" }); }
export function toastError(message) { return toast(message, { type: "error" }); }
