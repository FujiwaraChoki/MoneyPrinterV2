// Runs before the first paint, so that the page does not flash in the wrong theme.
(function () {
  let theme = "system";
  try {
    theme = localStorage.getItem("mpv2-theme") || "system";
  } catch {
    // Storage can be blocked. The system theme works without it.
  }
  if (theme === "light" || theme === "dark") {
    document.documentElement.dataset.theme = theme;
  }
})();
