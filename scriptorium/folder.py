"""Watching a mount, with no Stash anywhere.

The request that a tag carries in a Stash library is carried here by an empty
file named `subs.<lang>`:

    /media/spanish/subs.en        everything under /media/spanish wants English
    /media/spanish/subs.es        ...and Spanish; several may sit together
    /media/spanish/otra.subs.auto just this video, source language only

The nearest directory holding any marker wins, so a marker deeper in the tree
replaces the one above it rather than adding to it — the same way you would
expect a directory-level setting to behave. A video with its own marker
ignores the directory entirely. With no marker anywhere, `WATCH_LANGS`
decides, and its default is `auto`: transcribe whatever is spoken.

What a tag also gave us was a record of the work: `subs:done` is why a scene
is not offered twice. Disk alone cannot replace it. An `auto` request has no
destination filename until the detector has run, so every poll would reload
the model and listen to every file again, and a file with no speech in it
would be retried forever. Hence the ledger, which is that record and nothing
more — deleting it costs a re-detection, never a subtitle.
"""

import glob
import hashlib
import json
import logging
import math
import os
import secrets
import time
from pathlib import Path

from . import langs, subtitles, system
from .tags import AUTO

log = logging.getLogger(__name__)

MARKER = "subs."
# `subs.names`, or `<video>.subs.names`: names Whisper should expect, one per
# line. Not a request, so it is never read as a marker.
NAMES = "names"
_NAMES_BYTES = 4096
# Written into STATE_DIR, never beside the media: it is our bookkeeping, and
# a media folder should hold what a player can use.
LEDGER_NAME = "ledger.json"
# {subtitle: sha256} of those taken from MoanSubs. They carry no marker, and
# without this a replaced video would keep the old one's subtitle. Apart from
# the ledger, so an older version still reads that.
FETCHED_NAME = "fetched.json"
# The same of those we wrote: one that no longer matches was corrected by hand
# and is not redone when the video changes.
WRITTEN_NAME = "written.json"


def _lang(text):
    """The language a marker names, or None."""
    text = text.strip().lower()
    if text == AUTO:
        return AUTO
    return langs.normalize(text)


def is_empty(path):
    """Whether a file can be a marker: nothing in it, or only blank text."""
    try:
        size = os.path.getsize(path)
        if size == 0 or size > 16:
            return size == 0
        with open(path, "rb") as f:
            return not f.read(16).removeprefix(b"\xef\xbb\xbf").strip()
    except OSError:
        return False


def read_markers(names):
    """(directory langs, {key: langs}, unreadable marker names).

    A per-file marker is keyed on both spellings a user might reach for —
    `otra.subs.en` and `otra.mkv.subs.en` — so neither is a silent no-op.
    """
    here, per_file, bad = [], {}, []
    for name in sorted(names):
        if name.startswith(MARKER):
            lang = _lang(name[len(MARKER):])
            if lang is None:
                bad.append(name)
            elif lang not in here:
                here.append(lang)
            continue
        key, sep, suffix = name.rpartition("." + MARKER)
        if not sep:
            continue
        lang = _lang(suffix)
        if lang is None:
            bad.append(name)
            continue
        langs_for = per_file.setdefault(key, [])
        if lang not in langs_for:
            langs_for.append(lang)
    return here, per_file, bad


def ignored_stash_settings(cfg):
    """Stash-only settings that are set but can mean nothing here.

    Compared against the defaults rather than read from the environment,
    because config has already been through `from_env` by the time anyone
    asks. Someone moving a working compose file across is the case this is
    for: PATH_FROM silently doing nothing looks exactly like PATH_FROM
    working, right up until the paths are wrong.
    """
    from .config import StashCfg, TagsCfg
    stash, tags = StashCfg(), TagsCfg()
    checks = [
        ("STASH_API_KEY", bool(cfg.stash.api_key)),
        ("PATH_FROM", cfg.stash.path_from != stash.path_from),
        ("PATH_TO", cfg.stash.path_to != stash.path_to),
        ("REQUEST_TAGS", cfg.tags.request_explicit),
        ("TAG_DISCOVERY", cfg.tags.discover != tags.discover),
        ("CREATE_TAGS", cfg.tags.create != tags.create),
        ("IGNORE_TAGS", bool(cfg.tags.ignore)),
        ("DONE_TAG", cfg.tags.done != tags.done),
        ("FAILED_TAG", cfg.tags.failed != tags.failed),
    ]
    return [name for name, set_ in checks if set_]


def _finite(x):
    # NaN and infinity pass isinstance but make int(mtime) raise in handled().
    return (isinstance(x, (int, float)) and not isinstance(x, bool)
            and math.isfinite(x))


def _str_lists(entry, keys):
    return all(isinstance(entry.get(k, []), list)
               and all(isinstance(x, str) for x in entry.get(k, []))
               for k in keys)


def _well_formed(entry):
    # Checked here, not where they are used: a bad entry must not break every poll.
    return _finite(entry.get("mtime")) and _str_lists(
        entry, ("requested", "wrote", "stale", "formats"))


def _pending_well_formed(rec):
    # Every field note_written reads must be there, not just well-typed.
    return (isinstance(rec, dict) and _finite(rec.get("mtime"))
            and isinstance(rec.get("size"), int)
            and all(k in rec for k in ("wrote", "stale"))
            and _str_lists(rec, ("wrote", "stale")))


def _exists(path):
    try:
        return Path(path).exists()
    except OSError:
        return False


def _is_dir(path):
    """A dead mount or an unreadable directory raises; it reads as missing,
    so the other directories carry on."""
    try:
        return path.is_dir()
    except OSError:
        return False


def _keep_bad(path):
    """Move a corrupt state file aside; the next save would replace it."""
    try:
        os.replace(path, path.with_name(path.name + ".bad"))
    except OSError as e:
        log.warning("could not keep a copy of %s: %s", path, e)


class Ledger:
    """What has already been done, keyed on the file as it was when we did it.

    An entry is only trusted while the video is unchanged, the request has not
    grown, and the files it claims to have written are still there. A
    re-encode, a new `subs.<lang>` marker, or a deleted subtitle each put the
    video back in the queue on the next poll.

    `pending` is the attempt in progress, written as each subtitle lands:
    the video's stat when it was queued, the files written for that version,
    and older ones still waiting to be replaced. It outlives a held retry, a
    blocked poll and a restart, so the next attempt knows which files are its
    own and which describe content that is gone, and finish() folds it into
    the entry. On disk it is a `pending` field of the entry; an entry with
    only that field is a video never finished yet.
    """

    def __init__(self, path):
        self.path = Path(path)
        self.entries = {}
        self.pending = {}
        # Identifies this start-up: WATCH_RETRY_FAILED retries a failure
        # recorded by an earlier one, not on every poll of this one.
        self.run = secrets.token_hex(8)

    def load(self):
        self.entries, self.pending = {}, {}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self
        except OSError as e:
            # It may be fine and only out of reach; starting without it would
            # replace it on the first save.
            raise RuntimeError(
                f"cannot read the ledger {self.path} ({e}). Check that "
                f"PUID/PGID can read it.") from None
        except ValueError as e:
            # Losing the ledger costs re-detection, not subtitles; refusing to
            # start over a corrupt bookkeeping file would cost more.
            log.warning("ignoring corrupt ledger, kept as %s.bad: %s",
                        self.path, e)
            _keep_bad(self.path)
            return self
        if not isinstance(data, dict):
            log.warning("ignoring ledger %s: not a JSON object", self.path)
            return self
        bad = 0
        for k, v in data.items():
            if not isinstance(v, dict):
                continue
            v = dict(v)
            if "pending" in v:
                rec = v.pop("pending")
                if _pending_well_formed(rec):
                    self.pending[k] = rec
                else:
                    bad += 1
                if not v:
                    continue
            if _well_formed(v):
                self.entries[k] = v
            else:
                bad += 1
        if bad:
            # Re-detection for these files, not a poll that raises every time.
            log.warning("dropped %d malformed ledger entr%s in %s",
                        bad, "y" if bad == 1 else "ies", self.path)
        return self

    def save(self):
        data = {k: dict(v) for k, v in self.entries.items()}
        for k, rec in self.pending.items():
            data.setdefault(k, {})["pending"] = rec
        subtitles.write_text(
            # ASCII escapes: a filename that is not valid UTF-8 (surrogates)
            # would otherwise make every save raise.
            json.dumps(data, ensure_ascii=True, sort_keys=True, indent=1),
            self.path)

    def handled(self, path, size, mtime, requested, retry_failed=False,
                formats=()):
        e = self.entries.get(str(path))
        if not e:
            return False
        if e.get("again"):
            return False
        if e.get("size") != size or int(e.get("mtime", -1)) != int(mtime):
            return False
        if not set(requested) <= set(e.get("requested") or []):
            return False
        # An entry from before formats were recorded can only be judged by
        # what it wrote; one that wrote nothing is left alone.
        had = e.get("formats") or [Path(p).suffix[1:] for p in e.get("wrote") or []]
        if had and not set(formats) <= set(had):
            return False
        if retry_failed and e.get("result") != "ok" and e.get("run") != self.run:
            return False
        return all(_exists(p) for p in e.get("wrote") or [])

    def reopen(self, path):
        """Offer a finished video again. The entry stays: it is what knows
        which subtitles are ours. record() replaces it, and the flag with it."""
        e = self.entries.get(str(path))
        if e and not e.get("again"):
            e["again"] = True
            try:
                self.save()
            except Exception:
                del e["again"]
                raise

    @staticmethod
    def _same(rec, size, mtime):
        return rec.get("size") == size and int(rec.get("mtime", -1)) == int(mtime)

    def stale_wrote(self, path, size, mtime):
        """Files written for an older version of this video: they describe
        content that is gone. Includes those an earlier redo failed to replace,
        which the entry keeps until they are rewritten or removed, and those
        an unfinished attempt wrote for a version since replaced."""
        e = self.entries.get(str(path)) or {}
        rec = self.pending.get(str(path)) or {}
        paths = (e.get("wrote") or [] if e and not self._same(e, size, mtime)
                 else []) + (e.get("stale") or []) + (rec.get("stale") or [])
        current = set()
        if rec and not self._same(rec, size, mtime):
            paths += rec.get("wrote") or []
        elif rec:
            # Rewritten for this version by an attempt not finished yet.
            current = set(rec.get("wrote") or [])
        return [Path(p) for p in dict.fromkeys(paths)
                if p not in current and _exists(p)]

    def held(self, path, size, mtime):
        """What an unfinished attempt on this version of the video wrote."""
        rec = self.pending.get(str(path))
        if not rec or not self._same(rec, size, mtime):
            return []
        return [Path(p) for p in rec.get("wrote") or [] if _exists(p)]

    def note_written(self, path, size, mtime, written, stale=()):
        """Record files as an attempt writes them. A record for an older
        version of the video keeps its files as stale; another video's
        unfinished attempt loses any of them, since this one wrote it last."""
        key, written = str(path), [str(p) for p in written]
        rec = self.pending.get(key)
        if rec is None or not self._same(rec, size, mtime):
            old = rec or {}
            rec = {"size": size, "mtime": int(mtime), "wrote": [],
                   "stale": [p for p in dict.fromkeys(
                       [*(old.get("stale") or []), *(old.get("wrote") or []),
                        *(str(p) for p in stale)]) if _exists(p)]}
            self.pending[key] = rec
        for p in written:
            if p not in rec["wrote"]:
                rec["wrote"].append(p)
        rec["stale"] = [p for p in rec["stale"] if p not in written]
        for other, o in self.pending.items():
            if other != key:
                o["wrote"] = [p for p in o.get("wrote") or [] if p not in written]
                o["stale"] = [p for p in o.get("stale") or [] if p not in written]
        self.save()

    def record(self, path, size, mtime, requested, ok, wrote, stale=(),
               formats=()):
        self.pending.pop(str(path), None)
        self.entries[str(path)] = {
            "size": size,
            "mtime": int(mtime),
            "requested": list(requested),
            "formats": list(formats),
            "result": "ok" if ok else "failed",
            "run": self.run,
            "wrote": [str(p) for p in wrote],
            "stale": [str(p) for p in stale],
            "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        }
        self.save()


def _digest(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


class Digests:
    """{subtitle: sha256 of its content}, to tell whether one was changed."""

    def __init__(self, path):
        self.path = Path(path)
        self.known = {}

    def load(self):
        try:
            known = json.loads(self.path.read_text(encoding="utf-8"))
            self.known = known if isinstance(known, dict) else {}
        except FileNotFoundError:
            pass
        except (OSError, ValueError) as e:
            log.warning("ignoring unreadable %s: %s", self.path, e)

    def _save(self):
        try:
            subtitles.write_text(
                json.dumps(self.known, sort_keys=True, indent=1), self.path)
        except Exception as e:
            log.warning("could not update %s: %s", self.path, e)

    def note(self, paths):
        self.known.update((str(p), _digest(p)) for p in paths)
        self._save()

    def forget(self, paths):
        gone = [str(p) for p in paths if str(p) in self.known]
        for p in gone:
            del self.known[p]
        if gone:
            self._save()

    def unchanged(self, path):
        """True or False, or None for a file not known here."""
        known = self.known.get(str(path))
        return None if known is None else known == _digest(path)


class FolderLibrary:
    """Videos under a watched mount, with `subs.<lang>` files for requests."""

    # Every job came off a walk of the disk moments ago; the ledger's own
    # pruning rule and finish() declining to record an invisible file are
    # what guard a dropped mount here.
    guards_mount = False
    kind = "folder"

    def __init__(self, cfg, ledger=None):
        self.cfg = cfg
        self.roots = [Path(d) for d in cfg.watch.dirs]
        self.extensions = {"." + e.lstrip(".").lower()
                           for e in cfg.watch.extensions}
        self.ledger = ledger or Ledger(Path(cfg.watch.state_dir) / LEDGER_NAME)
        self._fetched = Digests(Path(cfg.watch.state_dir) / FETCHED_NAME)
        self._written = Digests(Path(cfg.watch.state_dir) / WRITTEN_NAME)
        self._warned = set()
        self._seen_langs = set()

    def label(self):
        return "folder mode, watching " + ", ".join(str(r) for r in self.roots)

    def waiting_hint(self):
        where = str(self.roots[0]) if self.roots else "the watched folder"
        return (f"Put a video under {where} and it will be picked up. "
                f"An empty file named subs.en beside it asks for English; "
                f"with no marker the spoken language is transcribed.")

    def requested(self):
        return sorted(self._seen_langs)

    # -- setup ------------------------------------------------------------

    def bootstrap(self):
        missing = [r for r in self.roots if not _is_dir(r)]
        if len(missing) == len(self.roots):
            raise RuntimeError(
                f"none of the watched directories can be read: "
                f"{', '.join(str(m) for m in missing)}. Check the mount.")
        for m in missing:
            log.warning("watched directory %s is missing or unreadable, skipping", m)
        state = Path(self.cfg.watch.state_dir)
        try:
            state.mkdir(parents=True, exist_ok=True)
            probe = state / ".writable"
            probe.write_text("")
            probe.unlink()
        except OSError as e:
            raise RuntimeError(
                f"STATE_DIR {state} is not writable ({e}). Without it every "
                f"poll would listen to every file again.") from None
        self.ledger.load()
        self._fetched.load()
        self._written.load()
        # The label is logged at startup; say only what it leaves out.
        log.info("default request: %s (for anything with no subs.<lang> "
                 "marker near it)", ", ".join(self.cfg.watch.langs))
        # A ledger on the container filesystem works perfectly until the
        # container is recreated, and then the whole library is listened to
        # again. That is a mount people forget, so name the file.
        log.info("ledger: %s (%d file(s) already done)%s",
                 self.ledger.path, len(self.ledger.entries),
                 " — keep it on a mount or the library is re-examined after "
                 "every rebuild" if system.in_container() else "")
        ignored = ignored_stash_settings(self.cfg)
        if ignored:
            log.warning("ignoring %s: folder mode never talks to Stash",
                        ", ".join(ignored))

    # -- the queue --------------------------------------------------------

    def poll(self):
        scenes, seen, alive = [], set(), []
        self._settling = set()
        jobs = {root: [] for root in self.roots}
        # Nested roots — /media and /media/films — offer the same video twice,
        # and the ledger only learns about it once the first copy has been
        # transcribed. The outer one is walked first, whatever order they are
        # listed in, because it knows the markers above the inner one.
        for root in sorted(jobs, key=lambda r: len(r.parts)):
            if not _is_dir(root):
                continue
            found, here = self._walk(root)
            for scene in found:
                if scene["id"] in seen:
                    continue
                # Queued under the first listed root that holds it.
                home = next(r for r in self.roots
                            if Path(scene["id"]).is_relative_to(r))
                jobs[home].append(scene)
            seen |= here
            if here:
                alive.append(root)
        for found in jobs.values():
            scenes += found
        self._forget_missing(seen, alive)
        self._seen_langs = {lang for s in scenes for lang in s["targets"]}
        # A watching worker gets to these on a later poll; a single run does not.
        if self._settling and self.cfg.run.run_once:
            log.warning("skipped %d video(s) changed in the last %d seconds, as "
                        "they may still be copying. Run again in a moment, or "
                        "set WATCH_MIN_AGE=0",
                        len(self._settling), self.cfg.watch.min_age)
        return scenes

    def _forget_missing(self, seen, alive):
        """Drop entries for videos that are no longer there.

        Only under a root that produced at least one file this poll. A mount
        that has dropped out reads as an empty directory, not an error, and
        forgetting a library because its NFS server blinked would re-transcribe
        every file on it when the mount came back. The same goes for a
        mount nested under a live root, which shows as a directory that is
        missing or empty; a stale entry costs a line in the ledger.
        """
        def missing(p):
            return (p not in seen
                    and any(Path(p).is_relative_to(r) for r in alive)
                    and _has_entries(Path(p).parent))
        gone = [p for p in self.ledger.entries if missing(p)]
        unfinished = [p for p in self.ledger.pending if missing(p)]
        if not gone and not unfinished:
            return
        self._written.forget(w for p in gone
                             for w in self.ledger.entries[p].get("wrote") or [])
        for p in gone:
            del self.ledger.entries[p]
        for p in unfinished:
            del self.ledger.pending[p]
        self.ledger.save()
        if gone:
            log.info("forgot %d ledger entr%s for files no longer on disk",
                     len(gone), "y" if len(gone) == 1 else "ies")

    def _walk(self, root):
        """(scenes to do, every video path seen under this root)."""
        cfg = self.cfg.watch
        inherited = {str(root.parent): list(cfg.langs)}
        names = {}
        found, seen = [], set()
        for dirpath, dirnames, filenames in os.walk(root):
            # A dotted directory is somebody's metadata, not a library.
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            here, per_file, bad = read_markers(
                self._empty_markers(dirpath, filenames))
            for name in bad:
                self._warn(os.path.join(dirpath, name))
            wanted = here or inherited.get(os.path.dirname(dirpath),
                                           list(cfg.langs))
            inherited[dirpath] = wanted
            names[dirpath] = (self._names(dirpath, MARKER + NAMES, filenames)
                              or names.get(os.path.dirname(dirpath), []))

            for name in sorted(filenames):
                # What macOS leaves beside a file on a network share.
                if name.startswith("._"):
                    continue
                path = Path(dirpath) / name
                if path.suffix.lower() not in self.extensions:
                    continue
                # Counted before anything filters it: a file the ledger has
                # already done is still a file that is there, and that is
                # what stops it being forgotten.
                seen.add(str(path))
                targets = (per_file.get(name)
                           or per_file.get(path.with_suffix("").name)
                           or wanted)
                scene = self._scene(path, targets)
                if scene is not None:
                    scene["names"] = next(
                        (n for n in (self._names(dirpath, f"{key}.{MARKER}{NAMES}",
                                                 filenames)
                                     for key in (name, path.with_suffix("").name))
                         if n), names[dirpath])
                    found.append(scene)
        return found, seen

    def _names(self, dirpath, name, filenames):
        if name not in filenames:
            return []
        try:
            with open(os.path.join(dirpath, name), "rb") as f:
                text = f.read(_NAMES_BYTES).decode("utf-8", "replace")
        except OSError as e:
            log.warning("could not read %s: %s", os.path.join(dirpath, name), e)
            return []
        return [n.strip() for n in text.replace(",", "\n").splitlines()
                if n.strip()]

    def _empty_markers(self, dirpath, filenames):
        """The names in a directory that can be markers. A marker is an empty
        file: `subs.rar` and `subs.bak` would otherwise ask for Rarotongan
        and Bashkir. Blank text counts as empty, as `echo > subs.en` leaves."""
        out = []
        for name in filenames:
            if not name.startswith(MARKER) and "." + MARKER not in name:
                continue
            if name == MARKER + NAMES or name.endswith("." + MARKER + NAMES):
                continue
            path = os.path.join(dirpath, name)
            if is_empty(path):
                out.append(name)
            elif path not in self._warned and read_markers([name])[:2] != ([], {}):
                self._warned.add(path)
                log.warning("ignoring %s: a marker is an empty file, and this "
                            "one has content", path)
        return out

    def _scene(self, path, targets):
        """A scene-shaped job, or None when this file is not ours to do."""
        try:
            st = path.stat()
        except OSError:
            return None
        # A file still being copied in is not a file yet: half an mkv gives a
        # short transcript, and nothing would ever come back to finish it.
        # Slightly in the future counts too: a NAS clock a few seconds fast. Far
        # in the future (a restored backup) is not settling.
        age = time.time() - st.st_mtime
        if abs(age) < self.cfg.watch.min_age:
            log.debug("%s changed %ds ago, leaving it to settle", path, max(age, 0))
            self._settling.add(str(path))
            return None
        if self.ledger.handled(path, st.st_size, st.st_mtime, targets,
                               self.cfg.watch.retry_failed,
                               self.cfg.output.formats):
            return None
        return {
            "id": str(path),
            "title": path.name,
            "files": [{"path": str(path), "duration": None}],
            "tags": [],
            # Read off the disk, so the same "already covered by foo.eng.srt"
            # reasoning the Stash library gets from its caption list applies
            # here with nothing in the worker having to know the difference.
            "captions": sibling_captions(path),
            "targets": list(targets),
            # Our own output for the video as it was before it changed: the
            # worker redoes these whatever REGENERATE says, or the stale
            # subtitle stays and the ledger forgets it.
            "stale": self.ledger.stale_wrote(path, st.st_size, st.st_mtime),
            "size": st.st_size,
            "mtime": st.st_mtime,
        }

    def to_local(self, scene):
        return Path(scene["files"][0]["path"])

    def rivals(self, local):
        # Every watched video is asked for (WATCH_LANGS applies to all), so
        # each one beside this claims its name.
        try:
            with os.scandir(local.parent) as entries:
                return [local.parent / e.name for e in entries
                        if Path(e.name).suffix.lower() in self.extensions
                        and not e.is_dir()]
        except OSError:
            return []

    def names_for(self, scene):
        return list(scene.get("names") or [])

    def fingerprints(self, scene):
        return {}

    def note_fetched(self, paths):
        self._fetched.note(paths)

    def fetched(self, path):
        return self._fetched.unchanged(path) is True

    def writing(self, path):
        # A stop between the write and its record must not read as an edit.
        self._written.forget([path])

    def wrote_ours(self, path):
        self._written.note([path])

    def edited(self, path):
        return self._written.unchanged(path) is False

    def still_wanted(self, scene):
        return True

    def request_names(self, scene):
        return []                  # the markers are still on disk

    def retry(self, entry):
        if not _exists(entry["id"]):
            raise LookupError("the video is not there")
        self.ledger.reopen(entry["id"])

    def targets_for(self, scene):
        return list(scene.get("targets") or [])

    def sleeping_siblings(self, local, scene):
        # The ledger and the watched-extension rivals already arbitrate here.
        return []

    def owned_elsewhere(self, scene, path):
        mine, path = scene["files"][0]["path"], str(path)
        return any(k != mine and path in (e.get("wrote") or [])
                   + (e.get("stale") or [])
                   for records in (self.ledger.entries, self.ledger.pending)
                   for k, e in records.items())

    def held(self, scene):
        return [p for p in self.ledger.held(scene["files"][0]["path"],
                                            scene["size"], scene["mtime"])
                if not self.owned_elsewhere(scene, p)]

    def wrote(self, scene, paths):
        try:
            self.ledger.note_written(scene["files"][0]["path"], scene["size"],
                                     scene["mtime"], paths,
                                     scene.get("stale") or ())
        except Exception as e:
            # Any error, not only OSError: an escaping one would fail this
            # target and every later write. finish() still records the file
            # if reached.
            log.warning("could not update the ledger %s: %s",
                        self.ledger.path, e)

    @staticmethod
    def parent_of(scene):
        return str(Path(scene["files"][0]["path"]).parent)

    # -- finishing --------------------------------------------------------

    def finish(self, scene, result):
        path = Path(scene["files"][0]["path"])
        # A video that vanished after the poll is not a failure to remember:
        # when the mount returns its stat matches the queue-time one, so a
        # `failed` entry would bury it. Unrecorded, it is offered again, or
        # forgotten by pruning if it is really gone.
        if result.invisible:
            return
        # A read-only directory is fixed outside the ledger; recorded failed,
        # the video would stay buried once it is writable again.
        if result.unwritable:
            return
        # The stat taken when the job was queued, not a fresh one: a file
        # that changed while we were transcribing it has not been done.
        # The pending record too: a result that failed before the work began
        # carries none of what earlier attempts wrote.
        wrote = [str(p) for p in result.wrote if _exists(p)]
        wrote += [str(p) for p in self.held(scene) if str(p) not in wrote]
        wrote += [p for p in self._ours_on_disk(path, scene, result)
                  if p not in wrote]
        # Old subtitles the redo did not get to replace stay on the entry, or
        # a later retry would find them "existing" and call the file done.
        stale = [str(p) for p in scene.get("stale") or ()
                 if _exists(p) and str(p) not in wrote
                 and ((subtitles.looks_generated(p) and not self.edited(p))
                      or self.fetched(p))
                 and not self.owned_elsewhere(scene, p)]
        # The same video asked for more: what the earlier run wrote is still
        # ours to track, or deleting it would no longer re-open the file.
        before = self.ledger.entries.get(str(path)) or {}
        if (before.get("size") == scene["size"]
                and int(before.get("mtime", -1)) == int(scene["mtime"])):
            wrote += [p for p in before.get("wrote") or []
                      if p not in wrote and p not in stale and _exists(p)]
        self.ledger.record(path, scene["size"], scene["mtime"],
                           self.targets_for(scene), result.ok,
                           wrote + stale, stale, self.cfg.output.formats)

    def _ours_on_disk(self, path, scene, result):
        """Our subtitles for a requested language that no record lists: what
        is left after a lost ledger. Never one another video's entry claims,
        and never with a same-stem sibling, which may have written it: an
        attempt's own files reach finish() through the pending record, so
        nothing on disk needs guessing at there."""
        if self._same_stem(path):
            return []
        wanted = {t.lang for t in result.targets}
        wanted.update(t for t in self.targets_for(scene) if t != AUTO)
        if result.src:
            wanted.add(result.src)
        # A stale file is the old video's: it stays stale until rewritten.
        claimed = {str(p) for p in scene.get("stale") or ()}
        found = []
        for lang in sorted(wanted):
            for fmt in self.cfg.output.formats:
                dest = subtitles.dest_for(path, lang, fmt)
                if (_exists(dest) and str(dest) not in claimed
                        and not self.owned_elsewhere(scene, dest)
                        and subtitles.looks_generated(dest)):
                    found.append(str(dest))
        return found

    def _same_stem(self, path):
        """Whether another video shares this one's subtitle names. Any such
        video, not only an earlier-sorting one: a file nobody's ledger entry
        claims could be either's, and the first-sorting claimant is no more
        likely to be its author."""
        stem = path.with_suffix("").name
        return any(p != path and p.with_suffix("").name == stem
                   for p in self.rivals(path))

    def flush(self, pending):
        # Nothing to tell: the player reads the folder we just wrote into.
        pending.clear()

    # -- noise control ----------------------------------------------------

    def _warn(self, path):
        if path in self._warned:
            return
        self._warned.add(path)
        name = os.path.basename(path)
        code = name.rpartition(MARKER)[2]
        log.warning("ignoring marker %s: %s", name, langs.reject_reason(code))


def _has_entries(directory):
    try:
        with os.scandir(directory) as it:
            return next(it, None) is not None
    except OSError:
        return False


def sibling_captions(video):
    """Caption entries for the subtitle files already sitting beside a video.

    Shaped like Stash's `captions` list, because that is what reads it.
    """
    stem = video.with_suffix("").name
    out = []
    for ext in ("srt", "vtt"):
        pattern = f"{glob.escape(stem)}.*.{ext}"
        for path in sorted(video.parent.glob(pattern)):
            code = path.name[len(stem) + 1:-(len(ext) + 1)]
            if langs.is_caption_suffix(code):
                out.append({"language_code": code, "caption_type": ext})
    return out
