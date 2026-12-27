"""Logging: stdout plus an in-memory ring the status page renders.

The ring handler owns its own lock and never touches the status store.
Holding the status lock while logging, or reaching into the status store
from a handler, would deadlock the worker against the HTTP thread.
"""

import logging
import re
import sys
import threading
from collections import deque

FORMAT = "[%(asctime)s] %(message)s"
DATEFMT = "%Y-%m-%d %H:%M:%S"


def redact(text):
    """`text` without what a URL in it may hide: a user and password, a query
    or a fragment. Up to the last @, as a password can hold an @ or a /."""
    text = re.sub(r"(?<=://)\S*@", "***@", str(text))
    return re.sub(r"(://[^\s?#]*[?#])[^\s>\"')]+", r"\1***", text)


class Formatter(logging.Formatter):
    """Hides credentials in URLs, as the status page shows the log. Escapes what UTF-8 cannot carry: a filename that is not valid UTF-8
    arrives as lone surrogates, which stdout and the status page refuse."""

    def format(self, record):
        return (redact(super().format(record)).encode("utf-8", "backslashreplace")
                .decode("utf-8"))


class RingHandler(logging.Handler):
    def __init__(self, maxlen=200):
        super().__init__()
        self._lock = threading.Lock()
        self._lines = deque(maxlen=maxlen)

    def emit(self, record):
        line = self.format(record)
        with self._lock:
            self._lines.append(line)

    def lines(self):
        with self._lock:
            return list(self._lines)


def configure(level="INFO", ring_size=200) -> RingHandler:
    ring = RingHandler(ring_size)
    fmt = Formatter(FORMAT, datefmt=DATEFMT)
    ring.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(level)
    # A dozen lines per model load, in a ring of 200.
    for name in ("httpx", "httpx2"):
        logging.getLogger(name).setLevel(logging.WARNING)
    for h in list(root.handlers):
        root.removeHandler(h)

    # sys.stdout is None under a GUI subsystem; guard so a console handler
    # is never attached to nothing.
    if sys.stdout is not None:
        # Windows gives a redirected log its old code page, and a title it
        # cannot spell would lose the line.
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(errors="backslashreplace")
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(fmt)
        root.addHandler(console)
    root.addHandler(ring)
    return ring
