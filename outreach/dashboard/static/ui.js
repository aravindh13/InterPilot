// Small page behaviour. No data and no rules here: the server decides everything.
const $ = (sel, root = document) => root.querySelector(sel);

// ---- theme toggle (theme.js already set the theme)
function syncToggle() {
  const b = $("#theme-toggle");
  if (b) b.setAttribute("aria-pressed", String(document.documentElement.dataset.theme === "dark"));
}
document.addEventListener("click", (e) => {
  if (e.target.closest("#theme-toggle")) { window.toggleTheme(); syncToggle(); }
  if (e.target.closest("[data-close-panel]")) closePanel();
});
syncToggle();

// ---- errors in plain words
const toast = (text) => {
  const t = $("#toast");
  if (!t) return;
  t.textContent = text;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { t.hidden = true; }, 8000);
};
document.body.addEventListener("htmx:sendError", () =>
  toast("The dashboard did not answer. Is it still running in your terminal? Start it again with: python -m outreach.dashboard"));
document.body.addEventListener("htmx:responseError", (e) => {
  const code = e.detail.xhr.status;
  toast(code === 403 ? "That action was refused. Reload this page and try again."
      : code === 404 ? "That item was not found. It may have been removed: reload the page."
      : "Something went wrong on the server (error " + code + "). Nothing was sent. Look at the terminal for the reason.");
});

// ---- companies side panel
function closePanel() {
  const panel = $("#panel");
  if (!panel) return;
  panel.replaceChildren();
  $(".split")?.classList.remove("open");
  document.querySelectorAll("tr.pick.on").forEach((r) => r.classList.remove("on"));
}
document.body.addEventListener("htmx:beforeRequest", (e) => {
  const row = e.target.closest?.("tr.pick");
  if (!row) return;
  document.querySelectorAll("tr.pick.on").forEach((r) => r.classList.remove("on"));
  row.classList.add("on");
});
document.body.addEventListener("htmx:afterSwap", (e) => {
  if (e.target.id === "panel") {
    $(".split")?.classList.add("open");
    $("#panel h2")?.setAttribute("tabindex", "-1");
    $("#panel h2")?.focus({ preventScroll: true });
  }
});
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && $(".split.open")) closePanel();
});

// ---- resume drop zone
document.addEventListener("change", (e) => {
  const drop = e.target.closest?.(".drop");
  if (drop) $(".fname", drop).textContent = e.target.files[0]?.name || "No file chosen";
});
for (const ev of ["dragover", "dragenter"]) {
  document.addEventListener(ev, (e) => {
    const drop = e.target.closest?.(".drop");
    if (drop) { e.preventDefault(); drop.classList.add("over"); }
  });
}
document.addEventListener("dragleave", (e) => e.target.closest?.(".drop")?.classList.remove("over"));
document.addEventListener("drop", (e) => {
  const drop = e.target.closest?.(".drop");
  if (!drop) return;
  e.preventDefault();
  drop.classList.remove("over");
  const input = $("input[type=file]", drop);
  if (e.dataTransfer.files.length) {
    input.files = e.dataTransfer.files;
    input.dispatchEvent(new Event("change", { bubbles: true }));
  }
});
