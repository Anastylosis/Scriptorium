"""What the status page says, as HTML. Nothing here touches the worker.

A page is a dict of parts, each filling the element of the same id. The first
load has them in place; web/app.js then asks for the parts again and swaps in
the ones that changed. Every value is escaped here, on the server.
"""

import html
import time
from datetime import UTC, datetime
from pathlib import Path

from . import __version__, settings

WEB = Path(__file__).parent / "web"
FOUND = 20           # history rows on the page
QUEUED = 10          # and scenes next in line

# One ruled leaf, not a stack of cards: a continuous margin rule with labels
# hanging in the margin and the record in the text block. Two inks with jobs:
# lapis is the machine's own voice (state, structure, links), rubric is for
# what the operator must not miss (the write head, the target in hand, a
# failure). No webfont: a box with no route out would stall on it.
PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Scriptorium</title>
<noscript><meta http-equiv="refresh" content="5"></noscript>
<link rel="icon" href="data:,">
<link rel="stylesheet" href="style.css?v={stamp}">
<script src="app.js?v={stamp}" defer></script></head>
<body data-live="{live}" data-version="{version}">
<div class="leaf">
<header class="masthead"><h1>Scriptorium</h1><nav>{nav}</nav>
<p class="ver">{version}</p></header>
<main>{body}</main>
<footer>up <span id="uptime">{uptime}</span> &middot;
<a href="https://github.com/Anastylosis/Scriptorium">github.com/Anastylosis/Scriptorium</a>
<strong id="lost" class="bad" hidden>&middot; no answer, trying again</strong></footer>
</div></body></html>"""


def esc(value):
    return html.escape(str(value), quote=True)


def fmt_hms(seconds):
    seconds = int(seconds)
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _scenes(n):
    return f'<span class="tally">{n}</span> {"scene" if n == 1 else "scenes"}'


def _row(label, block):
    return (f'<div class="row"><div class="margin">'
            f'<h2 class="label">{label}</h2></div>'
            f'<div class="block">{block}</div></div>')


def _more(hidden, what="more"):
    return f'<p class="more">and {hidden} {what}</p>' if hidden > 0 else ""


# -- state -----------------------------------------------------------------

def _writing_line(position, duration, pct):
    """The progress indicator: inked behind the write head, ruled ahead of it."""
    return (f'<div class="writing">'
            f'<span class="tc">{fmt_hms(position)}</span>'
            f'<span class="ruling"><span class="inked" style="width:{pct:.1f}%">'
            f'<i class="nib"></i></span></span>'
            f'<span class="tc">{fmt_hms(duration)}</span></div>')


def _working(st):
    pct = (st["position"] / st["duration"] * 100) if st["duration"] else 0
    pct = max(0, min(100, pct))
    elapsed = time.time() - (st["started_scene"] or time.time())
    eta = (elapsed / pct * (100 - pct)) if pct > 2 else 0
    speed = (st["position"] / elapsed) if elapsed > 0 else 0

    left = f' &middot; {fmt_hms(eta)} left' if eta else ''
    out = ['<div class="state state-working">working</div>',
           f'<p class="work">{esc(st["scene"])}</p>',
           f'<p class="meta">scene {esc(st["scene_id"])} &middot; '
           + esc(st["stage"] or "") + "</p>",
           _writing_line(st["position"], st["duration"], pct),
           (f'<p class="meta">{pct:.0f}% &middot; {speed:.1f}&times;'
            f' realtime{left}</p>'),
           '<dl class="facts">']
    if st["source_lang"]:
        conf = (f' <span class="lang">{st["lang_confidence"]:.0%} confident</span>'
                if st["lang_confidence"] else '')
        out.append(f'<dt>heard</dt><dd>{esc(st["source_lang"])}{conf}</dd>')
    if st["targets"]:
        # The language in hand is rubricated: it is the one fact here that
        # changes while you are looking at the page.
        marks = " ".join(
            f'<span class="{"lang-now" if t == st["target"] else "lang"}">'
            f'{esc(t)}</span>'
            for t in st["targets"])
        out.append(f'<dt>writing</dt><dd>{marks}</dd>')
    out.append(f'<dt>waiting</dt><dd>{_scenes(st["queue"])}</dd></dl>')
    return "".join(out)


def _resting(st, status):
    queue = st["queue"]
    names = st.get("request_tags") or ["subs:en"]
    tags = esc(", ".join(names))
    if len(names) > 1:
        tags = f"one of {tags}"
    head = f"{_scenes(queue)} waiting" if queue else "Nothing waiting"

    # A paused worker does not start on the next poll, so it may not say so.
    if status == "paused":
        note = "Nothing starts until you resume."
    else:
        if queue:
            note = "Work starts on the next poll."
        else:
            hint = st.get("waiting_hint")
            note = (esc(hint) if hint else
                    f"Tag a scene in Stash with {tags} and it will be picked up.")
        nxt = st.get("next_poll")
        if nxt:
            note += f" Next poll in {max(0, int(nxt - time.time()))}s."
    out = [f'<div class="state state-{status}">{status}</div>',
           f'<p class="work">{head}</p>']
    if status == "error" and st.get("stage"):
        out.append(f'<p class="meta">{esc(st["stage"])}</p>')
    out.append(f'<p class="meta">{note}</p>')
    return "".join(out)


def _controls(paused):
    swap = "resume" if paused else "pause"
    return ('<form method="post" action="poll">'
            '<button id="b-poll">Poll now</button></form>'
            f'<form method="post" action="{swap}">'
            f'<button id="b-pause">{swap.title()}</button></form>')


def _update(upd):
    if not upd:
        return ""
    return (f'<p class="update">Scriptorium v{esc(upd["version"])} is '
            f'available. <a href="{esc(upd["url"])}">Release notes</a></p>')


# -- queue -----------------------------------------------------------------

def _due(held):
    if held["due"] is None:
        return "next poll"
    wait = held["due"] - time.time()
    return "next poll" if wait <= 0 else f"in {max(1, round(wait / 60))} min"


def _queue(st):
    out = []
    held, coming = st["held"], st["upcoming"][:QUEUED]
    count = max(st["held_count"], len(held))
    if held:
        out.append(f"<h3>{_scenes(count)} held back</h3>"
                   '<ol class="list">')
        for h in held:
            tries = (f', retry {h["tries"]} of {h["budget"]}' if h["budget"] else "")
            out.append(f'<li><span class="what">{esc(h["title"])}</span>'
                       f'<span class="aside">{_due(h)}</span>'
                       f'<span class="why">{esc(h["why"])}{tries}</span></li>')
        out.append("</ol>" + _more(count - len(held)))
    if coming:
        if held:
            out.append("<h3>next</h3>")
        out.append('<ol class="list">')
        out += [f'<li><span class="what">{esc(s["title"])}</span>'
                f'<span class="aside">{esc(" ".join(s["targets"]))}</span></li>'
                for s in coming]
        out.append("</ol>" + _more(st["queue"] - len(coming)))
    return _row("queue", "".join(out)) if out else ""


# -- history ---------------------------------------------------------------

def _parsed(at):
    try:
        return _when(datetime.strptime(at, "%Y-%m-%dT%H:%M:%S%z"))
    except (TypeError, ValueError):
        return ""


def _when(t):
    t = t.astimezone()
    now = datetime.now().astimezone()
    if t.date() == now.date():
        return t.strftime("%H:%M")
    # Not %-d, which Windows refuses.
    return f"{t.day} " + t.strftime("%b %H:%M" if t.year == now.year else "%b %Y")


def _found(history, query):
    if history is None:
        return ""
    rows = history.search(query.get("q", ""), failed=query.get("show") == "failed")
    if not rows:
        return ('<p class="meta">Nothing matches.</p>'
                if query.get("q") or query.get("show") else
                '<p class="meta">Nothing finished yet.</p>')
    shown = rows[:FOUND]
    out = ['<ol class="list">']
    for e, key, state in shown:
        again = ""
        if state == "retry":
            again = (f'<form class="again" method="post" action="retry">'
                     f'<input type="hidden" name="key" value="{key}">'
                     f'<button id="r-{key}">Retry</button></form>')
        elif state == "asked":
            again = (f'<span class="again aside" id="r-{key}" tabindex="-1">'
                     'will be tried again</span>')
        out.append(
            f'<li{"" if e.get("ok") else " class=failed"}>'
            f'<span class="what">{esc(e.get("title") or e.get("id"))}</span>'
            f'<time class="aside">{_parsed(e.get("at"))}</time>'
            f'<span class="why">{esc(e.get("summary") or "")}</span>{again}</li>')
    out.append("</ol>")
    if len(shown) < len(rows):
        out.append(f'<p class="more">The latest {len(shown)} of {len(rows)}. '
                   'Search to narrow them down.</p>')
    return "".join(out)


def _find_form(query):
    failed = " selected" if query.get("show") == "failed" else ""
    return (
        '<form class="find" method="get" role="search">'
        f'<input type="search" name="q" value="{esc(query.get("q", ""))}" '
        'placeholder="Title, path or reason" aria-label="Search the history">'
        '<select name="show" aria-label="Which results">'
        '<option value="">Everything</option>'
        f'<option value="failed"{failed}>Failures</option></select>'
        '<button>Search</button></form>')


# -- settings --------------------------------------------------------------

_SERVICES = {"library": "", "llm": "Translation server", "moansubs": "MoanSubs"}


def _connections(st, cfg):
    used = {"library": settings.mode(cfg).title(), "llm": _SERVICES["llm"],
            "moansubs": _SERVICES["moansubs"]}
    if cfg.watch.dirs:
        used["library"] = "Watched folders"
    if not cfg.ollama.url:
        del used["llm"]
    if cfg.moansubs.mode == "off":
        del used["moansubs"]
    out = ['<dl class="set">']
    for key, name in used.items():
        seen = st["health"].get(key)
        if seen is None:
            text = "not used yet"
        else:
            when = _when(datetime.fromtimestamp(seen["at"], UTC))
            text = (f'<span class="ok">working</span>, last used {when}' if seen["ok"]
                    else f'<span class="bad">failed</span> at {when}: '
                         f'{esc(seen["detail"])}')
        out.append(f"<dt>{name}</dt><dd>{text}</dd>")
    return "".join(out) + "</dl>"


def _settings(cfg):
    out = []
    for heading, rows in settings.groups(cfg):
        items = "".join(
            f'<dt>{name}</dt><dd{" class=changed" if changed else ""}>{esc(value)}</dd>'
            for name, value, changed in rows)
        out.append(f'<h3>{heading}</h3><dl class="set">{items}</dl>')
    return ('<p class="meta">Set as environment variables. The '
            'bright ones differ from their default.</p>' + "".join(out))


# -- whole pages -----------------------------------------------------------

def parts(store, ring, paused=False, history=None, query=None):
    """The status page's changing parts, by element id."""
    st = store.snapshot()
    status = st["status"]
    working = status == "working" and st["scene"]
    return {
        "state": _working(st) if working else _resting(st, status),
        "controls": _controls(paused),
        "note": esc(st.get("poll_note") or ""),
        "update": _update(st.get("update")),
        "queue": _queue(st),
        "history": _found(history, query or {}),
        "log": esc("\n".join(ring.lines())) or "(nothing yet)",
        "uptime": fmt_hms(time.time() - st["started"]),
    }


def settings_parts(store, cfg):
    st = store.snapshot()
    return {"connections": _connections(st, cfg),
            "uptime": fmt_hms(time.time() - st["started"])}


def stamp():
    """Changes when a page's script or style does, so neither is served stale."""
    return "-".join(str(int((WEB / f).stat().st_mtime))
                    for f in ("app.js", "style.css"))


def _page(current, live, body, uptime):
    nav = "".join(
        f'<a href="{href}"{" aria-current=page" if name == current else ""}>'
        f'{name}</a>' for name, href in (("Status", "./"), ("Settings", "settings")))
    return PAGE.format(nav=nav, live=live, body=body, uptime=uptime,
                       version=esc(__version__), stamp=stamp())


def render(store, ring, paused=False, history=None, query=None):
    p = parts(store, ring, paused, history, query)
    body = (
        "<section>" + _row("state", (
            f'<div id="state">{p["state"]}</div>'
            f'<div id="controls" class="controls">{p["controls"]}</div>'
            f'<p id="note" class="note" role="status">{p["note"]}</p>'
            f'<div id="update">{p["update"]}</div>')) + "</section>"
        f'<section id="queue">{p["queue"]}</section>'
        "<section>" + _row("history", (
            _find_form(query or {}) + f'<div id="history">{p["history"]}</div>'))
        + "</section><section>" + _row("log", (
            f'<div class="logwrap" tabindex="0" aria-label="Log">'
            f'<pre id="log">{p["log"]}</pre></div>')) + "</section>")
    return _page("Status", "live", body, p["uptime"])


def render_settings(store, cfg):
    p = settings_parts(store, cfg)
    body = ("<section>" + _row("connections", (
                f'<div id="connections">{p["connections"]}</div>')) + "</section>"
            "<section>" + _row("settings", _settings(cfg)) + "</section>")
    return _page("Settings", "live/settings", body, p["uptime"])
