// The UI's theme, set before the page draws (no flash of the other one): "light" or "dark"
// from this browser's storage (the gear menu's Theme), else none: as the system's
// (app.css's prefers-color-scheme).
(function () {
  try {
    const t = localStorage.getItem("wjtest.theme");
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  } catch (_) { /* no storage: as the system's */ }
})();
