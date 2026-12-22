"""Why each finished scene ended as it did, kept past a restart.

The log ring and the status page's finished list are both in memory. This is
one JSON line per scene in STATE_DIR, bounded at startup. It is a convenience:
a missing or read-only directory (Stash mode has no reason to mount one) means
the history lives in memory only, and nothing here ever fails a scene.
"""

import hashlib
import json
import logging
import os
import threading
import time
from collections import deque
from pathlib import Path

from .subtitles import write_text

log = logging.getLogger(__name__)

NAME = "history.jsonl"
KEEP = 1000
SHOWN = 100


def key_of(entry):
    """A short handle for the video an entry is about. An id can be a path
    that is not valid UTF-8, which no form or URL carries unchanged."""
    name = f"{entry.get('library') or ''}\0{entry.get('id')}"
    return hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:16]


class History:
    def __init__(self, directory, library=""):
        self._lock = threading.Lock()
        self._recent = deque(maxlen=KEEP)
        # Which kind of library runs now: an id from another means nothing.
        self.library = library
        self._again = set()          # keys asked for again and not yet redone
        self._path = Path(directory) / NAME if directory else None
        self._warned = False

    def load(self):
        """Read what earlier runs left and trim the file to KEEP lines."""
        if self._path is None:
            return
        d = self._path.parent
        if not (d.is_dir() and os.access(d, os.W_OK | os.X_OK)):
            log.info("history is in-memory only: %s is missing or not writable", d)
            self._path = None
            return
        entries, lines = [], 0
        try:
            with open(self._path, encoding="utf-8", errors="replace") as f:
                for line in f:
                    lines += 1
                    try:
                        entry = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(entry, dict):
                        entries.append(entry)
            if lines > KEEP:
                entries = entries[-KEEP:]
                write_text("".join(json.dumps(e) + "\n" for e in entries),
                           self._path)
        except FileNotFoundError:
            pass
        except OSError as e:
            log.warning("could not read %s (%s); history is in-memory only",
                        self._path, e)
            self._path = None
            return
        with self._lock:
            self._recent.extend(entries[-KEEP:])

    def record(self, scene, result, asked=()):
        files = scene.get("files") or []
        path = files[0]["path"] if files else ""
        entry = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "id": scene.get("id"),
            "title": scene.get("title") or (Path(path).name if path else ""),
            "path": path,
            "ok": result.ok,
            "summary": result.summary(),
            # What a retry needs: which library, and the request tags the
            # outcome tag is about to replace.
            "library": self.library,
            "asked": list(asked),
        }
        with self._lock:
            self._recent.append(entry)
            self._again.discard(key_of(entry))
            target = self._path
        if target is None:
            return
        try:
            with open(target, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            if not self._warned:
                self._warned = True
                log.warning("could not append to %s (%s); history is "
                            "in-memory from here", target, e)

    def recent(self, limit=SHOWN):
        """Newest first."""
        with self._lock:
            return list(reversed(self._recent))[:limit]

    def search(self, text="", failed=False):
        """(entry, key, state) newest first, for entries holding every word of
        `text`. `state` is "retry" when the video can be asked for again,
        "asked" once it has been, else ""."""
        words = text.lower().split()
        with self._lock:
            entries, again = list(reversed(self._recent)), set(self._again)
        out, seen = [], set()
        for e in entries:
            key = key_of(e)
            latest = key not in seen
            seen.add(key)
            if failed and e.get("ok"):
                continue
            hay = " ".join(str(e.get(k) or "") for k in
                           ("id", "title", "path", "summary")).lower()
            if not all(w in hay for w in words):
                continue
            state = ""
            if latest and self._retryable(e):
                state = "asked" if key in again else "retry"
            out.append((e, key, state))
        return out

    def _retryable(self, e):
        return (not e.get("ok") and bool(e.get("id")) and bool(self.library)
                and e.get("library") == self.library
                and (self.library == "folder" or bool(e.get("asked"))))

    def ask_again(self, key):
        """The entry to retry, or None if it is unknown, was not a failure, or
        has been asked for already."""
        for e, k, state in self.search():
            if k == key and state:
                if state == "asked":
                    return None
                with self._lock:
                    self._again.add(key)
                return e
        return None

    def is_latest(self, entry):
        """Whether nothing has been recorded for that video since."""
        key = key_of(entry)
        with self._lock:
            return next((e is entry for e in reversed(self._recent)
                         if key_of(e) == key), False)

    def not_asked(self, entry):
        """The retry came to nothing: offer it once more."""
        with self._lock:
            self._again.discard(key_of(entry))
