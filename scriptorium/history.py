"""Why each finished scene ended as it did, kept past a restart.

The log ring and the status page's finished list are both in memory. This is
one JSON line per scene in STATE_DIR, bounded at startup. It is a convenience:
a missing or read-only directory (Stash mode has no reason to mount one) means
the history lives in memory only, and nothing here ever fails a scene.
"""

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


class History:
    def __init__(self, directory):
        self._lock = threading.Lock()
        self._recent = deque(maxlen=SHOWN)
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
            self._recent.extend(entries[-SHOWN:])

    def record(self, scene, result):
        files = scene.get("files") or []
        path = files[0]["path"] if files else ""
        entry = {
            "at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "id": scene.get("id"),
            "title": scene.get("title") or (Path(path).name if path else ""),
            "path": path,
            "ok": result.ok,
            "summary": result.summary(),
        }
        with self._lock:
            self._recent.append(entry)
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

    def recent(self):
        """Newest first."""
        with self._lock:
            return list(reversed(self._recent))
