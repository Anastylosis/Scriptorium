"""What happened to each language a scene asked for.

The distinction that matters is between "there was nothing to do" and "this
cannot be done". Both used to end with the scene tagged subs:done, so a
request the worker could never honour — a target needing an LLM with no
OLLAMA_URL set, say — looked identical to a finished one and the user's tag
was gone with only a log line to show for it.
"""

from typing import NamedTuple

WRITTEN = "written"          # a file was produced
SKIPPED = "skipped"          # already covered; nothing needed doing
NO_SPEECH = "no-speech"      # nothing to transcribe
DRY_RUN = "dry-run"          # would have been written
UNSUPPORTED = "unsupported"  # cannot be produced as configured
ERROR = "error"              # tried and failed
TRANSIENT = "transient"      # failed because a service was unreachable

# Anything here means the request was not honoured and will not be on a
# retry without the user changing something, so the scene is a failure.
FAILURES = frozenset({UNSUPPORTED, ERROR})


class Blocked(Exception):
    """Nothing is wrong with this scene: the worker cannot work at all (model
    will not load, destination not writable). The poll stops with the request
    tags untouched, as it does for a dropped mount."""


class Unwritable(Blocked):
    """The scene's directory cannot be written to. Blocks the poll only when
    no other queued scene's directory can be: one read-only folder must not
    starve the rest."""


class WriteFailed(Unwritable):
    """The destination refused the subtitle once it was made. Asking again
    costs a whole transcription, so it is retried with a backoff and then
    recorded as failed, unlike a directory known to be shut beforehand."""


class Target(NamedTuple):
    lang: str
    action: str
    detail: str = ""
    # A caption file Stash does not already list was written to disk. Not
    # tied to `action`: a target can fail at translation and still have left
    # a salvaged source-language transcript that needs attaching.
    new_caption: bool = False


class Scene(NamedTuple):
    targets: tuple = ()
    fatal: str = ""      # set when the scene failed before any target ran
    # Every file written for this scene. Not derivable from `targets`: the
    # salvaged source transcript is written under a language nobody asked
    # for, by a target that went on to fail.
    wrote: tuple = ()
    # The file was not there to open, which says as much about the mount as
    # about the scene; the loop decides which.
    invisible: bool = False
    # Failed because its directory is read-only, which a mount fix undoes.
    unwritable: bool = False
    # The language heard, so a library can find the source transcript that an
    # earlier attempt salvaged under a language nobody asked for.
    src: str = ""

    @property
    def ok(self) -> bool:
        if self.fatal:
            return False
        return not any(t.action in FAILURES or t.action == TRANSIENT
                       for t in self.targets)

    @property
    def retry(self) -> bool:
        """Worth asking again later rather than recording as failed."""
        if self.fatal or any(t.action in FAILURES for t in self.targets):
            return False
        return any(t.action == TRANSIENT for t in self.targets)

    @property
    def needs_scan(self) -> bool:
        # Keyed on a file having landed, not on the target having succeeded.
        # A failed translation still leaves a transcript, and skipping the
        # scan would leave it on disk where Stash never sees it.
        return any(t.new_caption for t in self.targets)

    def summary(self) -> str:
        if self.fatal:
            return self.fatal
        if not self.targets:
            return "nothing requested"
        return ", ".join(
            f"{t.lang}: {t.action}" + (f" ({t.detail})" if t.detail else "")
            for t in self.targets)


def failed(reason: str) -> Scene:
    return Scene(fatal=reason)


def unwritable(reason: str) -> Scene:
    return Scene(fatal=reason, unwritable=True)


def not_visible(path) -> Scene:
    return Scene(fatal=f"path not visible: {path}", invisible=True)
