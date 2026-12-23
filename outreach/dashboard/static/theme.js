// Runs in <head> before the page paints: no flash of the wrong theme.
// The saved choice wins; with none, the system setting is followed (also when it changes).
(function () {
  const root = document.documentElement;
  const dark = matchMedia("(prefers-color-scheme: dark)");
  const saved = () => { try { return localStorage.getItem("theme"); } catch (e) { return null; } };
  const apply = () => { root.dataset.theme = saved() || (dark.matches ? "dark" : "light"); };
  apply();
  dark.addEventListener("change", apply);
  window.toggleTheme = () => {
    const next = root.dataset.theme === "dark" ? "light" : "dark";
    try { localStorage.setItem("theme", next); } catch (e) { /* private mode: it lasts until reload */ }
    root.dataset.theme = next;
    return next;
  };
})();
