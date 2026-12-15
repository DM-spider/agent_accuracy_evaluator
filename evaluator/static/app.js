// 入口：按页面加载对应 ES Module 页面模块（零构建，原生 module script）。
// 术语字典在 js/copy.js，接口与格式化在 js/api.js，组件在 js/components/，页面在 js/pages/。
import { initIndex } from "./js/pages/index.js";
import { initRun } from "./js/pages/run.js";
import { initCase } from "./js/pages/case.js";
import { escapeHtml } from "./js/api.js";

function boot() {
  const page = document.querySelector("main")?.dataset.page;
  if (page === "index") {
    initIndex().catch(err => {
      const box = document.getElementById("run-list");
      if (box) box.innerHTML = `<div class="empty">无法加载页面：${escapeHtml(err.message)}</div>`;
    });
  } else if (page === "run") {
    initRun();
  } else if (page === "case") {
    initCase().catch(err => {
      const box = document.getElementById("tab-diff");
      if (box) box.innerHTML = `<div class="empty">${escapeHtml(err.message)}</div>`;
    });
  }
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", boot);
else boot();
