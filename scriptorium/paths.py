"""Translating between the path Stash reports and the path we can open."""

import logging
import re
from dataclasses import dataclass
from pathlib import Path

log = logging.getLogger(__name__)

# A Windows drive or UNC path. Only these get backslashes read as separators:
# on Linux a backslash is a legal filename character.
_WINDOWS = re.compile(r"^(?:[A-Za-z]:|\\\\)")


def _windows_style(path: str) -> bool:
    return bool(_WINDOWS.match(path))


def _norm(path: str) -> str:
    return path.replace("\\", "/") if _windows_style(path) else path


def _drive_folded(path: str) -> str:
    """Windows reports a drive letter in either case; compare it upper-cased.
    Same length, so slicing by the prefix's length still lines up."""
    if path[1:2] == ":":
        return path[:1].upper() + path[1:]
    return path


def _prefix(path: str) -> str:
    """The prefix as a comparable string: "/" becomes "", which then matches
    every absolute path at the boundary `startswith("/")`."""
    return _norm(path).rstrip("/")


@dataclass(frozen=True)
class PathMapper:
    frm: str = "/data"
    to: str = "/data"

    def to_local(self, stash_path: str) -> Path:
        """Map a Stash-reported path onto this container's filesystem.

        Anchored at a path boundary: a plain string replace would rewrite
        `/mnt/data/x.mp4` when mapping `/data`, because `/data` occurs in
        the middle of it.
        """
        frm, to = _prefix(self.frm), _prefix(self.to)
        if frm == to:
            return Path(stash_path)
        s = _norm(stash_path)
        key, frm_key = _drive_folded(s), _drive_folded(frm)
        if s and (key == frm_key or key.startswith(frm_key + "/")):
            # The root has no name to strip, so `PATH_TO=/` leaves "" here.
            return Path((to + s[len(frm):]) or "/")
        log.debug("no path mapping applies to %s", stash_path)
        return Path(stash_path)

    def to_stash(self, local: Path | str) -> str:
        frm, to = _prefix(self.frm), _prefix(self.to)
        if frm == to:
            return str(local)
        local = local.as_posix() if isinstance(local, Path) else _norm(local)
        if local and local == to:
            return frm or "/"
        if local.startswith(to + "/"):
            return (frm + local[len(to):]) or "/"
        return local


def stash_parent(stash_path: str) -> str:
    """The directory part of a Stash-reported file path, in Stash's separators.

    "" when there is none: a scan of "." would be a relative path that Stash
    never reports, so callers must skip it rather than send it.
    """
    seps = "/\\" if _windows_style(stash_path) else "/"
    i = max(stash_path.rfind(c) for c in seps)
    if i < 0:
        return ""
    if i == 0:
        return stash_path[:1]
    if i == 2 and stash_path[1] == ":":
        return stash_path[:3]
    return stash_path[:i]
