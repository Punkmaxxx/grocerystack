// Prevents a blocked/failed client module from leaving a blank CoPOS Bridge page.
(function () {
  if (!/\/co-pos\/bridge\//.test(location.pathname)) return;
  function reveal(message) {
    var lv = document.getElementById("loginView");
    var lf = document.getElementById("loginForm");
    if (lv) lv.classList.remove("hidden");
    if (lf) lf.classList.remove("hidden");
    if (message) {
      var el = document.getElementById("loginError");
      if (el) el.textContent = message;
    }
  }
  function isBridgeModuleFailure(ev) {
    var target = ev && ev.target;
    var src = (target && (target.src || target.href)) || "";
    var msg = String((ev && ev.message) || "");
    if (/\/co-pos\/(?:bridge\/)?(?:app|lib\/[^/]*\.js)/.test(src)) return true;
    return /module|import/i.test(msg) && !/cloudflareinsights|analytics\.js/i.test(src + " " + msg);
  }
  window.addEventListener("error", function (ev) {
    if (window.__coPosBridgeBooted || !isBridgeModuleFailure(ev)) return;
    window.__coPosBootError = (ev && ev.message) || "A required script failed to load.";
    reveal("CoPOS Bridge failed to start. Refresh the page or check your browser's content blocker.");
  }, true);
  window.addEventListener("unhandledrejection", function (ev) {
    if (window.__coPosBridgeBooted) return;
    var r = ev && ev.reason;
    var msg = String((r && r.message) || r || "");
    if (!/module|import/i.test(msg)) return;
    window.__coPosBootError = msg || "startup rejected";
    reveal("CoPOS Bridge failed to start. Refresh the page or check your browser's content blocker.");
  });
  setTimeout(function () {
    if (window.__coPosBridgeBooted) return;
    reveal("CoPOS Bridge did not finish loading. Refresh the page or check your browser's content blocker.");
  }, 8000);
})();
