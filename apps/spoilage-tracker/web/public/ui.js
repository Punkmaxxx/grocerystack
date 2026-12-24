// Shared web UI parity helpers (light/dark/system theme, dropdown menu buttons,
// collapsible Activity Log). Mirrors the desktop suiteqt behaviours so both web
// apps feel like the local PySide6 apps. Kept dependency-free and cached by the
// service worker.
(() => {
  "use strict";

  const THEME_KEY = "spoil_theme_v1";
  const APP_SCOPE = typeof location !== "undefined" &&
    String(location.pathname || "").includes("inventory") ? "inventory" : "spoilage";
  const ACTIVITY_KEY = `spoil_activity_open_v1_${APP_SCOPE}`;
  const THEMES = ["system", "light", "dark"];
  const DARK_BG = "#1c1c1e";
  const LIGHT_BG = "#f5f5f7";

  function systemTheme() {
    try {
      return window.matchMedia("(prefers-color-scheme: dark)").matches ? "dark" : "light";
    } catch (_) {
      return "light";
    }
  }

  function storedTheme() {
    try {
      const v = localStorage.getItem(THEME_KEY);
      return THEMES.includes(v) ? v : "system";
    } catch (_) {
      return "system";
    }
  }

  function resolveTheme(mode) {
    return mode === "dark" || mode === "light" ? mode : systemTheme();
  }

  function applyTheme(mode, persist = true) {
    mode = THEMES.includes(mode) ? mode : "system";
    if (persist) {
      try { localStorage.setItem(THEME_KEY, mode); } catch (_) { /* private mode */ }
    }
    const resolved = resolveTheme(mode);
    if (typeof document !== "undefined") {
      const root = document.documentElement;
      root.dataset.theme = resolved;
      root.dataset.themeMode = mode;
      root.style.colorScheme = resolved;
      const meta = document.querySelector('meta[name="theme-color"]');
      if (meta) meta.setAttribute("content", resolved === "dark" ? DARK_BG : LIGHT_BG);
      for (const sel of document.querySelectorAll("select#themeSelect, select[data-theme-select]")) {
        if (sel.value !== mode) sel.value = mode;
      }
    }
    try {
      if (typeof window !== "undefined") {
        window.dispatchEvent(new CustomEvent("suite-theme-change", { detail: { mode, resolved } }));
      }
    } catch (_) { /* CustomEvent unavailable */ }
    return resolved;
  }

  // Apply before first paint so dark mode never flashes light.
  applyTheme(storedTheme(), false);

  // ── Dropdown menu buttons (<details class="menu-btn">) ───────────────
  function closeMenus(except) {
    for (const d of document.querySelectorAll("details.menu-btn[open]")) {
      if (d !== except) d.open = false;
    }
  }

  function positionMenu(details) {
    if (!details || !details.open) return;
    const summary = details.querySelector(":scope > summary");
    const panel = details.querySelector(":scope > .menu-panel");
    if (!summary || !panel) return;
    const rect = summary.getBoundingClientRect();
    const minW = 220;
    const maxW = Math.max(minW, window.innerWidth - 16);
    panel.style.position = "fixed";
    panel.style.width = `${Math.min(Math.max(panel.scrollWidth || minW, minW), maxW)}px`;
    const panelW = panel.offsetWidth || minW;
    let left = rect.left;
    if (left + panelW > window.innerWidth - 8) {
      left = Math.max(8, window.innerWidth - 8 - panelW);
    }
    const panelH = panel.offsetHeight || 180;
    let top = rect.bottom + 4;
    if (top + panelH > window.innerHeight - 8) {
      top = Math.max(8, window.innerHeight - 8 - panelH);
    }
    panel.style.left = `${left}px`;
    panel.style.top = `${top}px`;
  }

  function wireMenus() {
    document.addEventListener("toggle", (ev) => {
      const d = ev.target;
      if (!d || !d.matches || !d.matches("details.menu-btn")) return;
      if (d.open) {
        closeMenus(d);
        positionMenu(d);
      }
    }, true);
    document.addEventListener("click", (ev) => {
      const target = ev.target;
      if (!target || !target.closest) return;
      if (target.closest(".menu-panel button")) {
        closeMenus();
        return;
      }
      if (!target.closest("details.menu-btn")) closeMenus();
    });
    document.addEventListener("keydown", (ev) => {
      if (ev.key === "Escape") closeMenus();
    });
    window.addEventListener("resize", () => closeMenus());
    window.addEventListener("scroll", () => closeMenus(), true);
  }

  // ── Collapsible Activity Log (<details class="activity-panel">) ──────
  function updateActivitySummary(details) {
    const toggle = details.querySelector(".activity-toggle");
    if (toggle) toggle.textContent = details.open ? "Hide log" : "Show log";
    details.classList.toggle("open", Boolean(details.open));
  }

  function wireActivityPanels() {
    let savedOpen = false;
    try { savedOpen = localStorage.getItem(ACTIVITY_KEY) === "1"; } catch (_) { /* ignore */ }
    for (const details of document.querySelectorAll("details.activity-panel")) {
      if (details.dataset.activityWired === "1") continue;
      details.dataset.activityWired = "1";
      details.open = savedOpen;
      updateActivitySummary(details);
      details.addEventListener("toggle", () => {
        updateActivitySummary(details);
        try {
          localStorage.setItem(ACTIVITY_KEY, details.open ? "1" : "0");
        } catch (_) { /* ignore */ }
      });
    }
  }

  function wireThemeSelects() {
    for (const sel of document.querySelectorAll("select#themeSelect, select[data-theme-select]")) {
      if (sel.dataset.themeWired === "1") continue;
      sel.dataset.themeWired = "1";
      sel.value = storedTheme();
      sel.addEventListener("change", () => applyTheme(sel.value));
    }
  }

  function init() {
    wireThemeSelects();
    wireMenus();
    wireActivityPanels();
    applyTheme(storedTheme(), false);
    try {
      const mq = window.matchMedia("(prefers-color-scheme: dark)");
      const onChange = () => {
        if (storedTheme() === "system") applyTheme("system", false);
      };
      if (mq.addEventListener) mq.addEventListener("change", onChange);
      else if (mq.addListener) mq.addListener(onChange);
    } catch (_) { /* ignore */ }
  }

  if (typeof document !== "undefined") {
    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", init);
    } else {
      init();
    }
  }

  const api = {
    themes: THEMES,
    storageKey: THEME_KEY,
    activityStorageKey: ACTIVITY_KEY,
    getTheme: storedTheme,
    resolveTheme,
    applyTheme,
    setTheme: applyTheme,
    closeMenus,
    positionMenu,
  };
  if (typeof window !== "undefined") window.SuiteUi = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})();
