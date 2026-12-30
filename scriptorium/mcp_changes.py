"""What `scriptorium mcp` does beyond one request at a time: requests for many
videos, taking requests back, trying failures again, and the worker's buttons.

Everything but the buttons is a preview first, kept here under an id. The tool
that acts takes the id, works the plan out again, and does the entries that are
still as they were shown.
"""

import os
import secrets
import shlex
import stat
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from . import folder, langs
from . import mcp_server as base
from .library import scene_from_video
from .mcp_server import Failure

LOOK_SECONDS = 30          # for reading folders or a library
ACT_SECONDS = 30           # after which an apply starts nothing new,
APPLY_SECONDS = 38         # and with its second look, before the call times out
PREVIEW_LIFE = 3600
MAX_ENTRIES = 500          # changes in one preview, and videos of Stash or Cove
MAX_FOUND = 5000
PAGE = 100
BY_HAND = 20               # commands written out
CHUNK = 50

UNKNOWN_DEFAULT = (
    "The worker does not say which languages it makes for a video that nobody "
    "asked about (WATCH_LANGS), and a request here would replace them. A newer "
    "Scriptorium on the worker says it; request_subtitles does one video.")


# -- previews ---------------------------------------------------------------

class Previews:
    """The newest preview of each kind, in memory, good once and for an hour."""

    def __init__(self, now=time.time):
        self._now, self._kept, self._lock = now, {}, threading.Lock()

    def add(self, kind, value):
        key = secrets.token_hex(8)
        with self._lock:
            self._kept[kind] = (key, value, self._now())
        return key

    def _find(self, kind, key):
        kept = self._kept.get(kind)
        if kept is None or kept[0] != key.strip() or not (
                0 <= self._now() - kept[2] < PREVIEW_LIFE):
            raise Failure(
                "no_preview", f"There is no such preview. One works once, for an hour, "
                              f"until a newer one or until the app closes. Make a new "
                              f"one with {kind}.")
        return kept

    def look(self, kind, key):
        with self._lock:
            return self._find(kind, key)[1]

    def take(self, kind, key):
        with self._lock:
            kept = self._find(kind, key)
            del self._kept[kind]
            return kept

    def give_back(self, kind, kept):
        """Nothing was done with it. A newer one stays."""
        with self._lock:
            self._kept.setdefault(kind, kept)


@dataclass
class Entry:
    id: str
    where: object              # what finds it again: (folder, video or None), a video id
    shown: dict                # what the preview says of it
    work: list = field(default_factory=list)    # its request files, or tag ids


@dataclass
class Plan:
    head: dict
    entries: list = field(default_factory=list)
    skipped: list = field(default_factory=list)
    videos: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    by_hand: object = None     # (entries) -> how a person does it
    again: object = None       # (`where` of some entries, stop) -> a new Plan of them


class Clock:
    """Ends work that nobody waits for any more, or that takes too long."""

    def __init__(self, stop, seconds):
        self.stop, self.end = stop, time.monotonic() + seconds

    def late(self):
        return time.monotonic() > self.end

    def check(self):
        base._go(self.stop)
        if self.late():
            raise Failure("too_large", f"Reading that took more than {LOOK_SECONDS} "
                                       f"seconds, so nothing was done. Name a smaller "
                                       f"folder inside it, or fewer videos.")


def _part(rows, offset, limit):
    out = rows[offset:offset + limit]
    return out, (offset + limit if offset + limit < len(rows) else None)


def _present(settings, previews, kind, plan, act, offset=0, limit=50, show="changes",
             key=None):
    """One page of a preview."""
    limit = min(limit, PAGE)
    out = dict(plan.head) | {
        "changes": len(plan.entries),
        "skipped": dict(Counter(s["reason"] for s in plan.skipped))}
    rows = {"changes": [{"id": e.id} | e.shown for e in plan.entries],
            "videos": plan.videos, "skipped": plan.skipped}[show]
    out[f"{show}_list"], more = _part(rows, offset, limit)
    if more is not None:
        out["next_offset"] = more
    if plan.notes:
        out["notes"] = plan.notes
    if not plan.entries:
        return out | {"next": "Nothing would change."}
    out["preview_id"] = key or previews.add(kind, plan)
    if settings.offers(act):
        out["next"] = (f"Show the person what would change. After their yes, {act} takes "
                       f"this preview_id.")
        return out
    group = next(g for g, tools in base.GROUPS.items() if act in tools)
    how = (f"take {act} out of MCP_DISABLED_TOOLS" if group in settings.allowed
           else f"add {group} to MCP_ALLOW")
    out["next"] = (f"The settings do not let an AI app do this. The person can do it "
                   f"themselves (by_hand), or {how} in the settings file and restart the "
                   f"app.")
    out["by_hand"] = plan.by_hand(plan.entries)
    return out


def preview(settings, previews, kind, act, make, key, stop, **page):
    if key:
        return _present(settings, previews, kind, previews.look(kind, key), act,
                        key=key.strip(), **page)
    return _present(settings, previews, kind, make(stop), act, **page)


def _chosen(plan, only):
    if only is None:
        return plan.entries
    want = list(dict.fromkeys(str(i).strip() for i in only))
    known = {e.id: e for e in plan.entries}
    wrong = [i for i in want if i not in known]
    if wrong or not want:
        raise Failure("bad_id", f"The preview has no change {wrong[0][:40]!r}." if wrong
                      else "only is empty: name changes by their id, or leave it out.")
    return [known[i] for i in want]


def apply(settings, previews, kind, key, only, stop, act):
    """Do what a preview showed. `act(entries, clock)` yields (entry, status,
    reason) as it goes."""
    base._go(stop)
    end = time.monotonic() + APPLY_SECONDS
    kept = previews.take(kind, key)
    plan = kept[1]
    try:
        chosen = same = _chosen(plan, only)
        # An entry may lean on another, as a folder does on the one above it:
        # when one falls out, the rest is looked at again without it.
        while True:
            now = {e.where: e for e in plan.again([e.where for e in same], stop).entries}
            asked, same = len(same), [e for e in same if e.where in now
                                      and now[e.where].shown == e.shown]
            if len(same) == asked or not same:
                break
        base._go(stop)
    except BaseException:
        previews.give_back(kind, kept)
        raise
    ready = [Entry(e.id, e.where, e.shown, now[e.where].work) for e in same]
    changed = ("It is not as the preview showed, or depends on a change that was left out. "
               "Nothing was done with it.")
    late = "Time ran out before it. Make a new preview for the rest."
    results = {e.id: ("changed", changed) for e in chosen}
    results |= {e.id: ("not_reached", late) for e in ready}
    for entry, status, reason in act(ready, Clock(
            stop, min(ACT_SECONDS, end - time.monotonic()))):
        results[entry.id] = (status, reason)
    counts = Counter(status for status, _ in results.values())
    left = [{"id": e.id, "what": e.shown.get("path") or e.shown.get("title"),
             "status": results[e.id][0], "reason": results[e.id][1]}
            for e in chosen if results[e.id][0] != "done"]
    out = {"done": counts["done"], "counts": dict(counts)}
    if left:
        out["not_done"] = left[:PAGE]
        if len(left) > PAGE:
            out["not_done_more"] = len(left) - PAGE
    return out


# -- what the worker's settings mean for a request --------------------------

def _notes(known, lang, action, state=None):
    out = []
    if action == "request":
        if "REGENERATE" not in known:
            out.append("The worker did not say its REGENERATE setting. Unless the person "
                       "changed it from never, subtitles that exist are kept.")
        out += base.replaces(known)
        helped = (known.get("TRANSLATE_MODEL") != "not set"
                  or "turbo" not in known.get("MODEL", "")) if lang == "en" else False
        if known.get("LLM_URL") == "not set" and lang != "auto" and not helped:
            out.append("The worker has no translation server (LLM_URL), so it can make "
                       "this language only for videos where it is spoken. Others fail.")
    if known.get("DRY_RUN") == "on":
        out.append("The worker is in DRY_RUN: it writes nothing.")
    if action == "cancel" and (state or {}).get("scene"):
        out.append("The video being worked on now is finished as it was asked for.")
    return out


# -- folder mode ------------------------------------------------------------

@dataclass
class Dir:
    videos: list
    names: set
    markers: set
    captions: dict             # stem -> languages of the subtitles beside it


def _read(here, names, suffixes, folders=()):
    captions = {}
    for n in names:
        if n.endswith((".srt", ".vtt")):
            stem, _, code = n[:-4].rpartition(".")
            code = langs.normalize(code)
            if stem and code and code not in captions.setdefault(stem, []):
                captions[stem].append(code)
    return Dir(
        videos=sorted(n for n in names if not n.startswith("._")
                      and Path(n).suffix.lower() in suffixes
                      and n not in folders),
        names=set(names), captions=captions,
        markers={n for n in names
                 if (n.startswith(folder.MARKER) or "." + folder.MARKER in n)
                 and base._is_request(here / n)})


class Tree:
    """Folders with their videos and request files, read as the worker does."""

    def __init__(self, settings, name, root):
        self.settings, self.name, self.root = settings, name, root
        self.dirs, self.above, self.unreadable = {}, {}, []

    def walk(self, top, clock):
        def failed(e):
            self.unreadable.append(self.rel(e.filename or top))
        suffixes = base.known_suffixes(self.settings)
        self.above[top] = base.langs_above(self.settings, top)
        for here, below, names in os.walk(top, onerror=failed):
            clock.check()
            below[:] = sorted(d for d in below if not d.startswith("."))
            self.dirs[Path(here)] = _read(Path(here), names, suffixes)
        if top not in self.dirs:
            raise Failure("not_found", "That folder is missing or cannot be read. "
                                       "find_videos lists what is there.")
        return self

    def add(self, here, names):
        if here not in self.dirs:
            self.above[here] = base.langs_above(self.settings, here)
            suffixes = base.known_suffixes(self.settings)
            self.dirs[here] = _read(here, names, suffixes, {
                n for n in names if Path(n).suffix.lower() in suffixes
                and (here / n).is_dir()})

    def rel(self, path):
        try:
            return Path(path).relative_to(self.root).as_posix()
        except ValueError:
            return "."

    def asks(self, more=None, less=None):
        """{(folder, video or None): (languages or None if only the worker
        knows, where that is said)} with these request files added or gone."""
        more, less, out = more or {}, less or {}, {}
        for here, d in self.dirs.items():
            markers = (d.markers | set(more.get(here, ()))) - set(less.get(here, ()))
            own, per_file, _ = folder.read_markers(markers)
            up = out.get((here.parent, None)) or (self.above.get(here), None)
            out[here, None] = wanted = (own, here) if own else up
            for v in d.videos:
                mine = per_file.get(v) or per_file.get(Path(v).stem)
                out[here, v] = (mine, (here, v)) if mine else wanted
        return out

    def video_row(self, where, asks):
        here, v = where
        wanted, by = asks[where]
        return {"path": self.rel(here / v), "asks_for": wanted,
                "asked_by": "video" if by == where else "folder" if by else "default",
                "subtitles": sorted(self.dirs[here].captions.get(Path(v).stem, ()))}


def _own_markers(d, video, lang):
    """The request files in force for one video, or for the folder itself, that
    ask for `lang`, or for anything if it is None."""
    def of(names):
        return sorted(n for n in names if lang in (
            None, folder._lang(n.rpartition(folder.MARKER)[2])))
    if video is None:
        return of(n for n in d.markers if n.startswith(folder.MARKER)
                  and folder._lang(n[len(folder.MARKER):]))
    for key in (video, Path(video).stem):
        mine = [n for n in d.markers if not n.startswith(folder.MARKER)
                and folder.read_markers([n])[1].get(key)]
        if mine:
            return of(mine)
    return []


def folder_plan(settings, action, name, path, videos, language, stop, only=None):
    given = settings
    state, worker = base._worker_note(settings)
    known = base.facts(settings, state)
    settings = base.informed(settings, known)
    lang = base._language(language) if language else None
    clock, skipped = Clock(stop, LOOK_SECONDS), []
    if videos:
        if path:
            raise Failure("bad_arguments", "Give either path, for a folder, or videos.")
        tree, places = _read_videos(settings, name, videos, clock, skipped)
    else:
        name, root, here = base.find_folder(settings, name, path)
        tree, places = Tree(settings, name, root).walk(here, clock), None
        skipped = [{"path": p, "reason": "unreadable",
                    "why": "This folder could not be read."} for p in tree.unreadable]
    plan = Plan({"action": action, "language": lang or "every", "videos": 0})
    if tree:
        found, left = (_requests if action == "request" else _removals)(
            tree, places, lang, only)
        skipped += left
        _fill(plan, tree, action, found, lang)
    if len(plan.entries) > MAX_ENTRIES:
        raise Failure("too_large", f"That takes {len(plan.entries)} request files or more. "
                                   f"At most {MAX_ENTRIES} go into one preview: name a "
                                   f"folder inside it.")
    plan.skipped = skipped
    plan.head |= {"worker": worker}
    plan.notes = _notes(known, lang, action, state) + plan.notes
    plan.again = lambda keys, s: folder_plan(
        given, action, name, path, videos, language, s, set(keys))
    return plan


def _read_videos(settings, name, videos, clock, skipped):
    tree, places = None, []
    for path in dict.fromkeys(videos):
        clock.check()
        try:
            root, here, file, names = base.find_video(settings, name, path)
        except Failure as e:
            if e.code in ("unknown_folder", "folder_unavailable"):
                raise
            skipped.append({"path": path, "reason": e.code, "why": str(e)})
            continue
        tree = tree or Tree(settings, name or next(iter(settings.folders)), root)
        tree.add(here, names)
        if (here, file) not in places:
            places.append((here, file))
    return tree, places


def _requests(tree, places, lang, only):
    """(where, request files to create) and the videos left out."""
    before, out, skipped = tree.asks(), [], []

    def skip(where, reason, why):
        here, v = where
        skipped.append({"path": tree.rel(here / v if v else here),
                        "reason": reason, "why": why})

    if places is None:
        top = next(iter(tree.dirs))
        places = [(here, None) for here in tree.dirs
                  if here == top or before[here, None][1] == here]
        places += [(here, v) for here, d in tree.dirs.items() for v in d.videos
                   if before[here, v][1] == (here, v)]
    for where in places:
        here, v = where
        d, (wanted, by) = tree.dirs[here], before[where]
        if only is not None and where not in only:
            continue
        if wanted and lang in wanted:
            skip(where, "already_asked", "It asks for this language already.")
            continue
        if wanted is None:
            skip(where, "default_unknown", UNKNOWN_DEFAULT)
            continue
        if v is None:
            codes = [lang] if by == here else [*wanted, lang]
            files = [folder.MARKER + c for c in codes]
        else:
            exact = bool(folder.read_markers(d.markers)[1].get(v))
            files = base.files_for(v, wanted, exact, lang)
        if files is None:
            skip(where, "unsupported_name", "A video whose name starts with 'subs.' can "
                                            "only be asked for with its whole folder.")
            continue
        taken = next((f for f in files if base.is_taken(here, f, d.names)), None)
        if taken:
            skip(where, "name_taken", f"{taken} exists and is not an empty file, so it "
                                      f"is not a request. It is left alone.")
            continue
        out.append((where, files))
    return out, skipped


def _removals(tree, places, lang, only):
    before, out, skipped, seen = tree.asks(), [], [], set()
    named = places or [(next(iter(tree.dirs)), None)]
    if places is None:
        places = [(here, None) for here in tree.dirs]
        places += [(here, v) for here, d in tree.dirs.items() for v in d.videos]
    for where in places:
        here, v = where
        if only is not None and where not in only:
            continue
        wanted, by = before[where]
        files = _own_markers(tree.dirs[here], v, lang)
        path = tree.rel(here / v if v else here)
        if not files:
            if where not in named:
                continue
            if wanted is None or lang is None or lang in wanted:
                source = (f"the folder {tree.rel(by)}" if by else "a folder above, or from "
                          "the worker's settings (WATCH_LANGS)")
                skipped.append({
                    "path": path, "reason": "asked_elsewhere", "why":
                    f"What it asks for comes from {source}. It has no request of its own "
                    f"to take back."})
            else:
                skipped.append({"path": path, "reason": "not_asked",
                                "why": "It does not ask for this language."})
            continue
        # `clip.subs.en` is the request of clip.mkv and clip.mp4 alike.
        if (here, files[0]) in seen:
            continue
        seen.add((here, files[0]))
        linked = next((f for f in files if (here / f).is_symlink()), None)
        if linked:
            skipped.append({"path": path, "reason": "linked",
                            "why": f"{linked} is a link, not a request file."})
            continue
        out.append((where, files))
    if out and named[0][1] is None:
        # Of no interest for a folder when something below it does ask.
        skipped = [s for s in skipped if s["reason"] != "not_asked"]
    return out, skipped


def _fill(plan, tree, action, found, lang):
    change = {}
    for (here, _), files in found:
        change.setdefault(here, set()).update(files)
    before = tree.asks()
    after = tree.asks(**{"more" if action == "request" else "less": change})
    videos = [w for w in before if w[1] is not None]
    taking = Counter(before[w][1] for w in videos)
    for n, (where, files) in enumerate(found, 1):
        here, v = where
        plan.entries.append(Entry(str(n), where, {
            "path": tree.rel(here / v if v else here),
            "kind": "video" if v else "folder",
            "videos": taking[before[where][1]] if v is None else sum(
                before[w][1] == w and set(_own_markers(tree.dirs[here], w[1], None))
                & set(files) != set() for w in ((here, x) for x in tree.dirs[here].videos))
            if action == "cancel" else 1,
            "asks_for": before[where][0], "will_ask_for": after[where][0],
            "creates" if action == "request" else "removes": files}, files))
    changed = [w for w in videos
               if sorted(before[w][0] or ()) != sorted(after[w][0] or ())]
    if action == "request" and any(
            before[w][0] is None or not set(before[w][0]) < set(after[w][0])
            for w in changed):
        raise Failure("internal", "That would lose another request, so nothing is done.")
    plan.videos = [tree.video_row(w, before) | {"will_ask_for": after[w][0]}
                   for w in changed]
    plan.head |= {"folder": tree.name, "videos": len(changed)}
    plan.by_hand = lambda entries: _file_commands(action, entries)
    if not tree.settings.local and any(before[e.where][1] is None for e in plan.entries):
        plan.notes.append(base.UNSEEN)
    if action == "request":
        plan.head["have_it_already"] = sum(lang in v["subtitles"] for v in plan.videos)
        if any(e.shown["kind"] == "folder" for e in plan.entries):
            plan.notes.append("A request for a folder also counts for videos put there "
                              "later.")
        return
    other = sum(bool(set(v["will_ask_for"] or ()) - set(v["asks_for"] or ()))
                for v in plan.videos)
    if other:
        plan.notes.append(f"Without its own request, a video asks for what its folder or "
                          f"the worker's settings say: {other} then ask for something "
                          f"else, and the worker makes that.")
    if any(v["will_ask_for"] is None for v in plan.videos):
        plan.notes.append("will_ask_for is null where only the worker knows its default "
                          "(WATCH_LANGS).")


def _file_commands(action, entries):
    files = [str(here / f) for (here, _), fs in ((e.where, e.work) for e in entries)
             for f in fs]
    plain = [f for f in files if base.visible(f) == f and "\n" not in f]
    if os.name == "nt":
        verb = ("New-Item -ItemType File -Path " if action == "request"
                else "Remove-Item -LiteralPath ")
        commands = [verb + "'" + f.replace("'", "''") + "'" for f in plain[:BY_HAND]]
    else:
        verb = "touch -- " if action == "request" else "rm -- "
        commands = [verb + shlex.quote(f) for f in plain[:BY_HAND]]
    out = {"where": "PowerShell" if os.name == "nt" else "a terminal on this computer",
           "commands": commands}
    if len(files) > len(commands):
        out["left_out"] = len(files) - len(commands)
    return out


def folder_act(settings, action):
    def act(entries, clock):
        for e in entries:
            if clock.late():
                return
            here = e.where[0]
            try:
                root = _root_of(settings, here)
                if action == "request":
                    base._write_requests(root, here, e.work, clock.stop)
                else:
                    _remove_requests(root, here, e.work, clock.stop)
            except Failure as f:
                if f.code == "cancelled":
                    raise
                yield e, "failed", str(f)
            else:
                yield e, "done", None
    return act


def _root_of(settings, here):
    return next(r for r in (p.resolve() for p in settings.folders.values())
                if here.is_relative_to(r))


def _is_blank(path, dir_fd):
    """folder.is_empty, through the folder's handle."""
    f = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                | getattr(os, "O_BINARY", 0), dir_fd=dir_fd)
    try:
        head = os.read(f, 17)
    finally:
        os.close(f)
    return len(head) < 17 and not head.removeprefix(b"\xef\xbb\xbf").strip()


def _remove_requests(root, here, names, stop):
    """Delete request files, each looked at once more: only an empty file that
    is no link."""
    gone = []
    with base._writing:
        base._go(stop)
        fd = None
        try:
            fd = base._open_folder(root, here)
            for name in names:
                path = name if fd is not None else here / name
                info = os.stat(path, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(info.st_mode) or not _is_blank(path, fd):
                    raise Failure("name_taken", f"{name} is not an empty file any more, so "
                                                f"it was left alone.")
                os.unlink(path, dir_fd=fd)
                gone.append(name)
        except OSError as e:
            raise Failure("cannot_write", f"A request file could not be removed: "
                                          f"{e.strerror}. Removed before that: "
                                          f"{', '.join(gone) or 'none'}.") from None
        finally:
            if fd is not None:
                os.close(fd)


# -- Stash and Cove ---------------------------------------------------------

def _by_id(settings, client, ids, clock):
    """{id: scene or None}, with captions where the server gives them."""
    if settings.library == "cove":
        out = {}
        for i in ids:
            clock.check()
            video = client.get_video(i)
            out[i] = scene_from_video(video) if video else None
        return out
    out = {}
    for n in range(0, len(ids), CHUNK):
        clock.check()
        out |= client.scenes_by_id(ids[n:n + CHUNK])
    return out


def _path(scene):
    files = scene.get("files") or []
    return files[0].get("path") or "" if files else ""


def _find(settings, client, search, below, tag_ids, clock):
    """Scenes in path order. Lists of Cove have no captions."""
    slash = "\\" if "\\" in below and "/" not in below else "/"
    below = below.strip().rstrip("/\\")
    # A bare name would match in the middle of any path.
    if below and not (below[0] in "/\\" or below[1:2] == ":"):
        raise Failure("bad_arguments", f"folder must be a full path, as "
                                       f"{settings.library.capitalize()} shows it.")
    below += slash if below else ""
    get = client.find_videos if settings.library == "cove" else client.find_scenes
    out, page, seen = [], 1, 0
    while True:
        clock.check()
        rows, total = get(text=search, folder=below, tag_ids=tag_ids, page=page)
        if total > MAX_FOUND:
            raise Failure("too_large", f"{total} videos match. Narrow it down: at most "
                                       f"{MAX_FOUND} can be looked through at once.")
        seen += len(rows)
        out += rows
        if not rows or seen >= total:
            break
        page += 1
    if settings.library == "cove":
        out = [scene_from_video(v) for v in out]
    out = list({str(s["id"]): s for s in out}.values())
    if below:
        out = [s for s in out if _path(s).startswith(below)]
    return sorted(out, key=lambda s: (_path(s), str(s["id"])))


def _asked(scene, wanted):
    """The request tags on a scene: [(id, name, language)]."""
    return [(str(t["id"]), *wanted[str(t["id"])]) for t in scene.get("tags") or []
            if str(t["id"]) in wanted]


def _request_tags(client, cfg):
    lang_of = base.request_filter(cfg)
    return {str(t["id"]): (t["name"], lang_of(t["name"]))
            for t in base.tags._all_subs_tags(client) if lang_of(t["name"])}


def _languages(asked):
    return list(dict.fromkeys(code for _, _, code in asked))


def _captions(scene):
    # Stash writes null for a video that has none.
    if "captions" not in scene:
        return None
    return sorted({c for c in (langs.normalize(x.get("language_code"))
                               for x in scene["captions"] or ()) if c})


def tag_plan(settings, action, ids, below, language, stop, only=None, client=None):
    state, worker = base._worker_note(settings)
    known = base.facts(settings, state)
    lang = base._language(language) if language else None
    if bool(ids) == bool(below.strip()):
        raise Failure("bad_arguments", "Give either ids or folder.")
    ids = list(dict.fromkeys(base.video_id_of(settings, i) for i in ids))
    client = client or base.new_client(settings)
    clock, name, new = Clock(stop, LOOK_SECONDS), None, False
    with base.library_errors(settings):
        wanted = _request_tags(client, settings.cfg.tags)
        if action == "request":
            _, tag, name = base._pick_tag(client, settings.cfg.tags, lang)
            new = tag is None
        mine = [i for i, (_, code) in wanted.items() if lang in (None, code)]
        if only is not None:
            which = only
        elif ids:
            which = ids
        elif action == "cancel" and not mine:
            which = []
        else:
            which = [str(s["id"]) for s in _find(
                settings, client, "", below, mine if action == "cancel" else (), clock)]
        if len(which) > MAX_ENTRIES:
            raise Failure("too_large", f"That is {len(which)} videos. At most "
                                       f"{MAX_ENTRIES} go into one preview: name a folder "
                                       f"inside it, or fewer.")
        if settings.library == "stash":
            client.probe_captions()
        scenes = _by_id(settings, client, which, clock)
        plan = _tag_result(settings, action, which, scenes, wanted, lang, name)
    plan.head |= {"worker": worker}
    plan.notes = _notes(known, lang, action, state)
    note = action == "request" and base.tag_note(state, name, new)
    if note:
        plan.notes.append(note)
    plan.again = lambda keys, s: tag_plan(
        settings, action, ids, below, language, s, list(keys), client)
    return plan


def _tag_result(settings, action, which, scenes, wanted, lang, name):
    entries, skipped, videos = [], [], []
    done, failed = (settings.cfg.tags.done.lower(), settings.cfg.tags.failed.lower())
    seconds = have = 0
    for i in which:
        scene = scenes.get(i)
        if not scene:
            skipped.append({"id": i, "reason": "not_found", "why":
                            f"{settings.library.capitalize()} has no such video."})
            continue
        asked = _asked(scene, wanted)
        title, before = base.title_of(scene), _languages(asked)
        if action == "request" and lang in before:
            skipped.append({"id": i, "title": title, "reason": "already_asked",
                            "why": "It asks for this language already."})
            continue
        if action == "request":
            after, names = [*before, lang], [name]
        else:
            names = sorted(n for _, n, code in asked if lang in (None, code))
            after = [code for code in before if lang not in (None, code)]
            if not names:
                skipped.append({"id": i, "title": title, "reason": "not_asked", "why":
                                "It has no request for this language waiting."})
                continue
        captions = _captions(scene)
        shown = {"title": title, "path": _path(scene), "asks_for": before,
                 "will_ask_for": after,
                 "adds" if action == "request" else "removes": names}
        entries.append(Entry(i, i, shown, [
            t for t, n, _ in asked if action == "cancel" and n in names]))
        low = {str(t.get("name")).lower() for t in scene.get("tags") or []}
        videos.append({"id": i, "title": title, "subtitles": captions,
                       "outcome": "done" if done in low else "failed" if failed in low
                       else None})
        have += bool(captions and lang in captions)
        length = (scene.get("files") or [{}])[0].get("duration")
        seconds += length if isinstance(length, (int, float)) and length < 1e9 else 0
    head = {"action": action, "language": lang or "every", "videos": len(entries)}
    if action == "request":
        head |= {"have_it_already": have, "total_minutes": round(seconds / 60)}
    where = settings.library.capitalize()
    verb = (f"add the tag {name}" if action == "request"
            else "take off the tags listed under removes")
    return Plan(head, entries, skipped, videos, by_hand=lambda es: {
        "where": where, "how": f"In {where}, select these videos, choose Edit, and {verb}."})


def tag_act(settings, action, client=None):
    client = client or base.new_client(settings)

    def change(ids, tag_ids):
        if settings.library == "stash":
            client.change_tags(ids, tag_ids, "ADD" if action == "request" else "REMOVE")
            return True
        return client.change_tags(
            ids, tag_ids, "add" if action == "request" else "remove") == len(ids)

    def act(entries, clock):
        batches = {}
        for e in entries:
            # To add: a name, which may be that of a tag still to be made.
            batches.setdefault(tuple(e.shown["adds"] if action == "request"
                                     else sorted(e.work)), []).append(e)
        for which, rows in batches.items():
            for n in range(0, len(rows), CHUNK):
                part = rows[n:n + CHUNK]
                if clock.late():
                    return
                base._go(clock.stop)
                try:
                    with base.library_errors(settings):
                        tag_ids = [client.find_or_create_tag(name) for name in which] \
                            if action == "request" else which
                        base._go(clock.stop)
                        whole = change([e.id for e in part], tag_ids)
                except Failure as f:
                    if f.code == "cancelled":
                        raise
                    for e in part:
                        yield e, "failed", (f"{f} It may have been changed all the same: a "
                                            f"new preview shows it.")
                    continue
                unsure = ("One of these videos is gone from the library. A new preview shows "
                          "what the others ask for.")
                for e in part:
                    yield (e, "done", None) if whole else (e, "unsure", unsure)
    return act


# -- finding videos ---------------------------------------------------------

def find_videos(settings, folder_name, path, search, requested, lacks, limit, offset,
                stop, client=None):
    lacking = base._language(lacks) if lacks else None
    if lacking == "auto":
        raise Failure("bad_language", "lacks takes a language code, not auto.")
    clock, limit = Clock(stop, LOOK_SECONDS), min(limit, PAGE)
    if settings.library == "folder":
        try:
            known = base.facts(settings, base._state(settings))
        except Failure:
            known = {}
        settings = base.informed(settings, known)
        name, root, here = base.find_folder(settings, folder_name, path)
        tree = Tree(settings, name, root).walk(here, clock)
        asks = tree.asks()
        rows = [tree.video_row(w, asks) for w in asks if w[1] is not None]
        rows = [r for r in rows if base._matches(search, r["path"])
                and not (requested and r["asked_by"] == "default")
                and not (lacking and lacking in r["subtitles"])]
        rows.sort(key=lambda r: r["path"])
        out = {"folder": name, "videos": len(rows)}
        if tree.unreadable:
            out["unreadable"] = tree.unreadable[:PAGE]
        if any(r["asks_for"] is None for r in rows):
            out["note"] = ("asks_for is null where only the worker knows its default "
                           "(WATCH_LANGS).")
        out["list"], more = _part(rows, offset, limit)
    else:
        if not (search.strip() or path.strip() or requested):
            raise Failure("bad_arguments", "Give search, folder or requested, so that not "
                                           "the whole library is listed.")
        client = client or base.new_client(settings)
        with base.library_errors(settings):
            wanted = _request_tags(client, settings.cfg.tags)
            if settings.library == "stash":
                client.probe_captions()
            scenes = [] if requested and not wanted else _find(
                settings, client, search.strip(), path,
                list(wanted) if requested else (), clock)
            whole = settings.library == "stash"
            if lacking and not whole:
                if len(scenes) > MAX_ENTRIES:
                    raise Failure("too_large", f"{len(scenes)} videos match, too many to "
                                               f"look at the subtitles of each. Narrow it "
                                               f"down to {MAX_ENTRIES}.")
                full = _by_id(settings, client, [s["id"] for s in scenes], clock)
                scenes, whole = [s for s in full.values() if s], True
            if lacking:
                scenes = [s for s in scenes if lacking not in (_captions(s) or ())]
            page, more = _part(scenes, offset, limit)
            if not whole:
                full = _by_id(settings, client, [s["id"] for s in page], clock)
                page = [full[s["id"]] or s for s in page]
            names = {settings.cfg.tags.done.lower(): "done",
                     settings.cfg.tags.failed.lower(): "failed"}
            out = {"videos": len(scenes), "list": [{
                "id": str(s["id"]), "title": base.title_of(s), "path": _path(s),
                "asks_for": _languages(_asked(s, wanted)), "subtitles": _captions(s),
                "outcome": next((names[str(t.get("name")).lower()]
                                 for t in s.get("tags") or []
                                 if str(t.get("name")).lower() in names), None)}
                for s in page]}
            if lacking and any(r["subtitles"] is None for r in out["list"]):
                out["note"] = "This server does not say which subtitles a video has."
    if more is not None:
        out["next_offset"] = more
    return out


# -- the worker's own buttons -----------------------------------------------

def _press(settings, path, form=None):
    answer, _ = base._ask(settings, path, form or {})
    if not isinstance(answer, dict) or answer.get("ok") is not True:
        raise Failure("bad_answer", "The worker's address answered something that is not "
                                    "Scriptorium's.")
    return answer.get("note")


def press(settings, path, stop):
    """/pause, /resume or /poll, and how the worker is after it."""
    base._state(settings)
    base._go(stop)
    out = {"note": _press(settings, path)}
    try:
        state = base._state(settings)
    except Failure:
        return out
    out |= {k: state.get(k) for k in ("status", "paused")}
    if state.get("scene"):
        out["working_on"] = {"id": state.get("scene_id"), "title": state["scene"]}
    return out


def retry_plan(settings, search, keys, stop, only=None):
    keys = {str(k).strip() for k in keys}
    state = base._state(settings)
    rows = base.history(settings)
    if rows and not any("key" in e for e in rows):
        raise Failure(
            "worker_too_old",
            f"This worker is version {str(state.get('version'))[:20]}, where only its own "
            f"page can try a video again: the person presses Retry there. In Stash and Cove, "
            f"request_subtitles asks for the video again too.")
    plan, seen = Plan({"action": "retry"}), set()
    for e in rows:
        key = str(e.get("key"))
        latest = key not in seen
        seen.add(key)
        if (keys and key not in keys or only is not None and key not in only
                or not latest or e.get("ok") or not base._matches(
                    search, e.get("id"), e.get("title"), e.get("path"), e.get("summary"))):
            continue
        if e.get("retry") == "possible":
            plan.entries.append(Entry(key, key, {
                k: e.get(k) for k in ("title", "path", "at", "summary", "asked")}))
            continue
        plan.skipped.append({"id": key, "title": e.get("title")} | (
            {"reason": "asked_already", "why": "It is waiting to be tried again."}
            if e.get("retry") == "asked" else
            {"reason": "not_possible", "why":
             "The worker cannot try this again: it is in a dry run, or the attempt is from "
             "before 0.13 or from another library."}))
    for key in keys - seen:
        plan.skipped.append({"id": key[:40], "reason": "not_found",
                             "why": "The worker's history has no such key."})
    plan.head["videos"] = len(plan.entries)
    plan.by_hand = lambda entries: {
        "where": settings.worker_url,
        "how": "Press Retry beside each of them on the worker's status page."}
    plan.notes = _notes(facts := base.facts(settings, state), None, "retry", state)
    rule = facts.get("REGENERATE")
    if rule in ("always", "if-ours"):
        plan.notes.append(f"The worker is set to REGENERATE={rule}, so a new attempt can "
                          f"replace subtitles that were made the first time.")
    if state.get("paused"):
        plan.notes.append("The worker is paused, so they wait until it is resumed.")
    plan.again = lambda some, s: retry_plan(settings, search, keys, s, set(some))
    return plan


def retry_act(settings):
    def act(entries, clock):
        for e in entries:
            if clock.late():
                return
            base._go(clock.stop)
            try:
                _press(settings, "/retry", {"key": e.id})
            except base.HttpFailure as f:
                yield e, *(("changed", "The worker has tried it since, or was asked to.")
                           if f.status == 409 else ("failed", str(f)))
            except Failure as f:
                yield e, "failed", f"{f} It may have been asked all the same."
                return
            else:
                yield e, "done", None
    return act
