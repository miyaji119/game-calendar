"use strict";

// Per-document identity: separate tabs count independently; BFCache resumes it.
(() => {
  const newPage = () => [...crypto.getRandomValues(new Uint8Array(16))].map((n) => n.toString(16).padStart(2, "0")).join("");
  let page = newPage();
  const note = document.getElementById("lifecycle-note");
  let settings, timer, active = true, pending = false, controller;

  function message(text) {
    if (!note) return;
    note.hidden = false;
    if (note.textContent !== text) note.textContent = text;
  }
  function payload(action) {
    return JSON.stringify({ token: settings.token, page, action, hidden: document.hidden });
  }
  async function heartbeat() {
    if (!active || pending) return;
    pending = true;
    const current = page;
    const requestController = new AbortController();
    controller = requestController;
    const timeout = setTimeout(() => requestController.abort(), 5000);
    try {
      if (!settings) {
        const response = await fetch("/api/lifecycle", { signal: requestController.signal });
        if (!response.ok) throw new Error("lifetime unavailable");
        settings = await response.json();
      }
      if (!settings.enabled) {
        clearInterval(timer);
        message("常驻模式：关闭网页不会停止服务。请在终端按 Ctrl+C 退出。");
        return;
      }
      if (!active || current !== page) return;
      const response = await fetch("/api/lifecycle", { method: "POST", headers: { "Content-Type": "application/json" },
        body: payload("ping"), keepalive: true, signal: requestController.signal });
      if (!response.ok) { settings = undefined; throw new Error("lifetime unavailable"); }
      message(`关闭最后一个活动手账页面约 ${settings.grace_seconds} 秒后，程序自动退出；日历订阅和快捷指令地址也会停止服务。刷新或打开配置指南不会立即退出。`);
    } catch {
      if (!active || current !== page) return;
      settings = undefined;
      if (active) message("服务连接已中断或程序已退出；请检查终端，必要时重新启动活动手账。");
    } finally {
      clearTimeout(timeout);
      pending = false;
      if (active && current !== page) heartbeat();
    }
  }
  function resume() {
    if (!active) page = newPage();
    active = true;
    clearInterval(timer);
    timer = setInterval(heartbeat, 15000);
    heartbeat();
  }
  window.addEventListener("pagehide", () => {
    active = false;
    clearInterval(timer);
    controller?.abort();
    if (!settings?.enabled) return;
    const body = new Blob([payload("close")], { type: "application/json" });
    try {
      if (navigator.sendBeacon("/api/lifecycle", body)) return;
    } catch { /* Fall back to a keepalive request; expiry handles crashes. */ }
    fetch("/api/lifecycle", { method: "POST", body, keepalive: true }).catch(() => {});
  });
  window.addEventListener("pageshow", resume);
  document.addEventListener("visibilitychange", heartbeat);
  resume();
})();
