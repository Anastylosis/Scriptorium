// Swaps in the parts of the page that changed. The server renders and escapes
// all of it, so without this script the page still works: it reloads instead.
(() => {
  "use strict";
  const body = document.body;
  // Not relative to document.baseURI: fetch refuses a URL with a password in it.
  const at = (path) => new URL(path, location.origin + location.pathname);
  const shown = {};
  const form = document.querySelector(".find");
  const lost = document.getElementById("lost");
  let timer = 0;
  let turn = 0;
  let noteUntil = 0;

  document.documentElement.classList.add("js");

  function swap(id, html) {
    const el = document.getElementById(id);
    if (!el || shown[id] === html) return;
    // The worker clears its note as soon as it has acted on it.
    if (id === "note" && Date.now() < noteUntil) return;
    const picked = getSelection();
    if (!picked.isCollapsed && el.contains(picked.anchorNode)) return;
    const focused = el.contains(document.activeElement) && document.activeElement.id;
    el.innerHTML = html;
    shown[id] = html;
    if (focused) document.getElementById(focused)?.focus();
  }

  async function tick() {
    clearTimeout(timer);
    const mine = ++turn;
    if (!document.hidden) {
      try {
        const r = await fetch(at(body.dataset.live + location.search),
          { cache: "no-store", signal: AbortSignal.timeout?.(10000) });
        // An older version answers here after a rollback: get its page.
        if (r.status === 404) return location.reload();
        if (!r.ok) throw new Error(r.status);
        const got = await r.json();
        if (mine !== turn) return;
        if (got.version !== body.dataset.version) return location.reload();
        for (const [id, html] of Object.entries(got.parts)) swap(id, html);
        lost.hidden = true;
      } catch {
        if (mine !== turn) return;
        lost.hidden = false;
      }
    }
    timer = setTimeout(tick, 2000);
  }

  document.addEventListener("visibilitychange", () => document.hidden || tick());

  document.addEventListener("submit", async (e) => {
    if (e.target.method !== "post") return;
    e.preventDefault();
    const note = document.getElementById("note");
    try {
      const r = await fetch(at(e.target.getAttribute("action")), {
        method: "POST", headers: { Accept: "application/json" },
        body: new URLSearchParams(new FormData(e.target)),
      });
      note.textContent = r.ok ? (await r.json()).note
        : `refused: ${r.status} ${r.statusText}`;
    } catch {
      note.textContent = "Scriptorium did not answer";
    }
    delete shown.note;
    noteUntil = Date.now() + 6000;
    tick();
  });

  if (form) {
    let wait = 0;
    const search = () => {
      const q = new URLSearchParams();
      for (const [k, v] of new FormData(form)) if (v) q.set(k, v);
      history.replaceState(null, "", location.pathname + (`${q}` && `?${q}`));
      tick();
    };
    form.addEventListener("input", () => {
      clearTimeout(wait);
      wait = setTimeout(search, 250);
    });
    form.addEventListener("submit", (e) => { e.preventDefault(); search(); });
  }

  tick();
})();
