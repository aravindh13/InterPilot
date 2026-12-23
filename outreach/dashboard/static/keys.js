// Review keys: A approve, E edit, R reject, S skip. Esc cancels an edit.
// Ignored while the cursor is in a text box. Every key only clicks the visible button.
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey || e.repeat) return;
  const t = e.target;
  // typing: ignore. A tick box or a button has the focus after a click: the keys still work.
  if (t && t.matches && t.matches("textarea, select, [contenteditable=true], " +
      "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit])")) return;
  const key = e.key.toLowerCase();
  const byId = (id) => document.getElementById(id);
  if (key === "r") {
    const why = byId("reject-reason");
    if (!why) return;
    e.preventDefault();
    if (why.value.trim()) byId("btn-reject").click();
    else why.focus();           // type the reason, press Enter
    return;
  }
  if (key === "a") {
    const btn = byId("btn-approve");
    if (!btn) return;
    e.preventDefault();
    const red = document.querySelector("input[name=red_ok]");
    if (red && !red.checked) { red.focus(); return; }   // RED warning: read it and tick first
    btn.click();
    return;
  }
  const btn = { e: byId("btn-edit"), s: byId("btn-skip"), escape: byId("btn-cancel") }[key];
  if (btn) { e.preventDefault(); btn.click(); }
});
