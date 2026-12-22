// Review keys: A approve, E edit, R reject. Ignored while the cursor is in a text box.
document.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey || e.repeat) return;
  const t = e.target;
  // typing: ignore. A tick box or a button has the focus after a click: the keys still work.
  if (t && t.matches && t.matches("textarea, select, [contenteditable=true], " +
      "input:not([type=checkbox]):not([type=radio]):not([type=button]):not([type=submit])")) return;
  const key = e.key.toLowerCase();
  if (key === "r") {
    const why = document.getElementById("reject-reason");
    if (!why) return;
    e.preventDefault();
    if (why.value.trim()) document.getElementById("btn-reject").click();
    else why.focus();           // type the reason, press Enter
    return;
  }
  const btn = { a: "btn-approve", e: "btn-edit" }[key] && document.getElementById({ a: "btn-approve", e: "btn-edit" }[key]);
  if (btn) { e.preventDefault(); btn.click(); }
});
