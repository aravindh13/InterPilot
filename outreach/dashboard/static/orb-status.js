// Shows an orb next to a step's text. The text always stays, even if the orb fails.
//   <span class="orb-status" data-step="scout">Scoring 3 of 12</span>
// steps: find clean read scout contact write check wait retry refresh paused done error
import { mountOrb } from "./vendor/thinking-orbs/orb-core.js";

const LOOKS = {
  find: { state: "searching", variant: "lighthouse" },
  clean: { state: "compacting" },
  read: { state: "searching" },
  scout: { state: "reasoning" },
  contact: { state: "searching", variant: "lighthouse" },
  write: { state: "using", variant: "type" },
  check: { state: "reasoning", variant: "twins" },
  wait: { state: "waiting" },
  retry: { state: "retrying" },
  refresh: { state: "working" },
  paused: { state: "idle" },
};
const MARKS = { done: "\u2713", error: "!" };
const live = new Map(); // element -> { step, orb }

function show(el) {
  const step = el.dataset.step;
  if (live.get(el)?.step === step) return;
  live.get(el)?.orb?.destroy();
  el.querySelector(".orb-icon")?.remove();
  let orb = null;
  if (MARKS[step]) {
    const mark = document.createElement("span");
    mark.className = "orb-icon orb-mark";
    mark.setAttribute("aria-hidden", "true");
    mark.textContent = MARKS[step];
    el.prepend(mark);
  } else if (LOOKS[step]) {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.classList.add("orb-icon");
    el.prepend(svg);
    try {
      orb = mountOrb(svg, { size: Number(el.dataset.size) || 24, ...LOOKS[step] });
      if (step === "paused" || matchMedia("(prefers-reduced-motion: reduce)").matches) orb.pause();
    } catch (e) {
      svg.remove(); // the text is enough
    }
  }
  live.set(el, { step, orb });
}

export function refreshOrbs() {
  for (const [el, { orb }] of live) {
    if (!el.isConnected) {
      orb?.destroy();
      live.delete(el);
    }
  }
  document.querySelectorAll(".orb-status[data-step]").forEach(show);
}

refreshOrbs();
// Catches HTMX swaps and changed data-step values.
let queued = false;
new MutationObserver(() => {
  if (queued) return;
  queued = true;
  requestAnimationFrame(() => { queued = false; refreshOrbs(); });
}).observe(document.body, {
  childList: true, subtree: true, attributes: true, attributeFilter: ["data-step"],
});
