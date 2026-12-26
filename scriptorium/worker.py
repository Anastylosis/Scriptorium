"""The queue loop: take what the library offers, produce subtitles, record
the outcome. Which library it is — Stash, Cove, or a watched folder — is `library`'s
business, not this module's."""

import contextlib
import errno
import logging
import os
import tempfile
import threading
import time
from collections import Counter
from functools import partial

from . import __version__, captions, langs, outcomes, subtitles, tags
from .asr import Models, whisper_translates
from .audio import probe_duration
from .history import History
from .library import open_library
from .moansubs import MoanSubs
from .translate import Ollama, is_transient

log = logging.getLogger(__name__)

# A directory is asked for as soon as the queue holds no more scenes in it,
# which on a path-sorted queue is one job per directory. This is the backstop
# for the directory holding most of the queue, whose scenes are finished with
# long before it is: it caps how long a caption sits on disk unregistered, and
# with it how often Stash walks a directory still being written into.
#
# The cap has to be a duration. A count of directories never reaches a
# threshold, since a queue of thousands of scenes is usually a handful of
# directories, and a count of scenes means little when they differ in cost by
# two orders of magnitude.
SCAN_INTERVAL = 600

# Backoff for a scene whose translation found the LLM unreachable: doubling
# from the first, capped at the second, in seconds.
RETRY_FIRST = 300
RETRY_MAX = 3600

# Scenes named on the status page; the rest of the queue is only counted.
LISTED = 50


def _visible(path):
    """Whether the file can be stat'ed. Any OSError counts as "not visible":
    Path.exists() re-raises everything but ENOENT and a few others, so a dead
    FUSE mount (ENOTCONN), a stale NFS handle or an EIO would otherwise skip
    the mount guard or escape the loop."""
    try:
        return path.exists()
    except OSError:
        return False


def _looks_gone(path):
    """Whether a missing file is really gone, not behind a dropped mount.

    The nearest directory that still exists decides: a mount that dropped
    leaves an empty one, a deleted file or folder has neighbours."""
    for parent in path.parents:
        try:
            with os.scandir(parent) as entries:
                return next(entries, None) is not None
        except FileNotFoundError:
            continue
        except OSError:
            return False
    return False


# What a write fails with when the destination, not the subtitle, is at fault.
_CANNOT_WRITE = frozenset({
    errno.ENOSPC, errno.EDQUOT, errno.EROFS, errno.EACCES, errno.EPERM,
    errno.EFBIG})
_PROBE_BYTES = 256 * 1024


def _write_fault(directory):
    """Why `directory` cannot take a subtitle, or None.

    os.access alone misses a full disk, a quota and a root-squashed export,
    so a nameless file is really written."""
    if not os.access(directory, os.W_OK):
        return ("check the mount is not read-only and PUID/PGID can write "
                "to it")
    try:
        with tempfile.TemporaryFile(dir=directory, prefix=".scriptorium-") as f:
            f.write(bytes(_PROBE_BYTES))
            f.flush()
            os.fsync(f.fileno())
    except OSError as e:
        if e.errno in _CANNOT_WRITE:
            return os.strerror(e.errno)
    return None


class Control:
    """Wakeup, pause and stop signalling for the single worker thread."""

    def __init__(self):
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._paused = threading.Event()
        self._lock = threading.Lock()
        self._again = []

    @property
    def paused(self):
        return self._paused.is_set()

    @property
    def stopping(self):
        return self._stop.is_set()

    def request_poll(self):
        self._wake.set()
        if self._paused.is_set():
            return "paused — resume to process the queue"
        return "polling now"

    def request_retry(self, entry):
        """Pass a history entry to the worker thread, which alone may touch
        the library."""
        with self._lock:
            self._again.append(entry)
        self._wake.set()
        if self._paused.is_set():
            return "paused — it will be tried again once you resume"
        return "queued to be tried again"

    def take_retries(self):
        with self._lock:
            taken, self._again = self._again, []
        return taken

    def pause(self):
        self._paused.set()
        self._wake.set()
        return "pausing after the current scene"

    def resume(self):
        self._paused.clear()
        self._wake.set()
        return "resumed"

    def request_stop(self):
        self._stop.set()
        self._wake.set()

    def sleep(self, seconds):
        """Wait up to `seconds`; returns True if woken early."""
        woke = self._wake.wait(seconds)
        self._wake.clear()
        return woke


def _file_key(path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_size, st.st_mtime_ns)


class Worker:
    def __init__(self, cfg, store, control=None, client=None, library=None,
                 history=None):
        self.cfg = cfg
        self.store = store
        self.history = history or History(None)
        self.control = control or Control()
        # Where the work comes from: Stash, Cove, or a watched folder.
        # Everything below process_scene is the same either way.
        self.library = library or open_library(cfg, client=client)
        self.history.library = getattr(self.library, "kind", "")
        store.update(library=self.history.library)
        self.models = Models(cfg.model)
        self.ollama = Ollama(cfg.ollama, partial(store.health, "llm"))
        # Destinations already produced for the scene in hand; see write().
        self._written = set()
        self._stale = set()
        self._llm_ready = True
        self.moansubs = MoanSubs(cfg.moansubs,
                                 on_health=partial(store.health, "moansubs"))
        # Releases on MoanSubs matching the scene in hand; None until asked.
        self._releases = None
        # Extra arguments for every transcription of the scene in hand.
        self._hints = {}
        # scene id -> (retries so far, monotonic time it is next due)
        self._retries = {}
        # scene id -> how often its outcome could not be recorded
        self._unrecorded = {}
        # scene id -> (title, why it is waiting), for the status page
        self._waiting = {}
        # scene id -> the history entry a retry button asked for again
        self._reasked = {}
        self._unreachable = []
        # scene id -> {subtitle an unfinished attempt wrote: its own stat},
        # so the retry does not take its own files for a sibling's. Each is
        # exempt only while unchanged: a sibling rewriting it ends that. Kept
        # until the scene is finished, whatever polls and blocks come between.
        # In folder mode the ledger's pending record is the durable copy and
        # decides what a changed video made stale.
        self._rewritten = {}
        self._carried = set()
        # Scenes a dry run has already looked at: nothing is written, so the
        # same queue would otherwise be transcribed again on every poll.
        self._dry_seen = set()
        self._now = time.monotonic

    # -- setup ------------------------------------------------------------

    def bootstrap(self):
        self.library.bootstrap()
        self.store.health("library", True)
        self.publish_requests()

        if not whisper_translates(self.cfg.model.name):
            if self.cfg.model.translate_model:
                how = f"a second Whisper model ({self.cfg.model.translate_model})"
            elif self.cfg.ollama.url:
                how = f"the LLM ({self.cfg.ollama.model})"
            else:
                how = None
            if how:
                log.info("note: %s cannot translate; English output will use %s",
                         self.cfg.model.name, how)
            else:
                log.warning(
                    "WARNING: %s cannot translate and no fallback is configured. "
                    "Non-English audio asked for in English will be skipped. "
                    "Set OLLAMA_URL, or TRANSLATE_MODEL=large-v3.", self.cfg.model.name)

        # The model is loaded lazily, so a device the image cannot serve fails
        # forty minutes in, on the first scene, as an unreadable CUDA error
        # against a scene that then reads as failed. Say it on the way up.
        if self.cfg.model.device != "cpu":
            log.warning("WARNING: DEVICE=%s, but the published image ships CPU "
                        "wheels and no cuDNN — the model will most likely fail "
                        "to load on the first scene. CPU is the supported "
                        "configuration.", self.cfg.model.device)

        glossary = self.cfg.ollama.glossary
        if glossary and not os.path.isfile(glossary):
            log.warning("WARNING: GLOSSARY_FILE=%s is not a file in this "
                        "container; translating without it", glossary)
        if self.cfg.ollama.url:
            self._llm_ready = self.ollama.ready()
            if not self._llm_ready:
                log.warning("WARNING: LLM translation unavailable — targets that "
                            "need it will be skipped, but transcription still works")
        else:
            log.info("OLLAMA_URL not set — only source-language and English "
                     "output are possible")

    def publish_requests(self):
        self.store.update(request_tags=self.library.requested(),
                          waiting_hint=self.library.waiting_hint())

    # -- per scene --------------------------------------------------------

    def _progress(self, position):
        self.store.update(position=position)

    def _is_stale_ours(self, dest):
        # A changed video makes its old subtitle wrong, not merely old; only
        # the ones that carry our marker are ours to replace.
        # One corrected by hand since is its editor's.
        return (dest in self._stale
                and ((subtitles.looks_generated(dest)
                      and not self.library.edited(dest))
                     or self.library.fetched(dest)))

    def _may_write(self, dest):
        if self._is_stale_ours(dest):
            return True
        return subtitles.should_write(dest, self.cfg.run.regenerate)

    def process_scene(self, scene):
        self._written = set()
        self._carried = set()
        self._stale = set(scene.get("stale") or ())
        self._releases = None
        files = scene.get("files") or []
        if not files:
            log.info("scene %s: no file attached, skipping", scene["id"])
            return outcomes.failed("no file attached")
        held = self._rewritten.get(scene["id"], {})
        # A stale file is the old video's, whoever wrote it last.
        self._carried = ({p for p, key in held.items() if _file_key(p) == key}
                         | set(self.library.held(scene))) - self._stale

        local = self.library.to_local(scene)
        label = scene.get("title") or local.name
        log.info("scene %s: %s", scene["id"], label)

        if not _visible(local):
            log.error("  ERROR path not visible to this container: %s", local)
            return outcomes.not_visible(local)

        wanted = self.library.targets_for(scene)
        if not wanted:
            return outcomes.Scene()
        self._require_writable(local, scene, wanted)
        try:
            result = self._work(local, scene, wanted, files, label)
        except outcomes.Blocked:
            raise
        except Exception:
            if _visible(local):
                raise
            result = None
        # A mount that dropped mid-work surfaces as whatever the decoder or
        # writer raised; said so, it is not ledgered as this file's failure.
        if result is None or (not result.ok and not _visible(local)):
            log.error("  ERROR path no longer visible to this container: %s",
                      local)
            # What already landed still needs its scan.
            return outcomes.not_visible(local)._replace(
                wrote=tuple(sorted(self._written)))
        return result

    def _work(self, local, scene, wanted, files, label):

        duration = files[0].get("duration") or probe_duration(local)
        self.store.update(status="working", scene=label, scene_id=scene["id"],
                          stage="detecting language", targets=wanted,
                          duration=duration, position=0.0,
                          started_scene=time.time(), next_poll=None,
                          source_lang=None, lang_confidence=None)

        src, prob = self.models.detect_language(local, duration)
        log.info("  source language: %s (%.0f%% confident), %.0f min",
                 src, prob * 100, duration / 60)
        floor = self.cfg.run.min_lang_confidence
        if prob < floor:
            reason = (f"language detection too uncertain: {src} at {prob:.0%} "
                      f"(MIN_LANG_CONFIDENCE={floor:g})")
            log.error("  FAILED: %s", reason)
            return outcomes.failed(reason)
        # `auto` is a request, not a language. Until the detector has run the
        # page can only name the request; after it, it should say what is
        # actually being produced, and the language in hand is matched against
        # this list to be marked.
        resolved = []
        for t in wanted:
            lang = src if t == tags.AUTO else t
            if lang not in resolved:
                resolved.append(lang)
        self.store.update(source_lang=src, lang_confidence=prob,
                          targets=resolved)

        self._preload_translate_model(local, scene, src, resolved)

        names = list(dict.fromkeys(
            [*self.cfg.model.hotwords, *self.library.names_for(scene)]))
        self._hints = {"hotwords": ", ".join(names)} if names else {}
        if names:
            log.info("  names to expect: %s", ", ".join(names))

        cache = {}
        order = list(wanted)
        if self.moansubs.enabled:
            # The spoken language first: a transcript somebody made by hand
            # is then what the other languages are translated from.
            order.sort(key=lambda t: t != tags.AUTO
                       and not langs.same_language(t, src))
        done = {t: self._attempt(local, scene, src, t, cache, duration)
                for t in order}
        produced = tuple(done[t] for t in wanted)
        result = outcomes.Scene(
            targets=produced, src=src,
            wrote=tuple(sorted(self._written | self._carried)))
        if result.ok:
            self._drop_unreplaced_stale(local, scene)
        log.info("  %s", result.summary())
        return result

    def _preload_translate_model(self, local, scene, src, langs_):
        """Load TRANSLATE_MODEL before any target runs, when one will need it.

        A model that will not load is the worker's fault, so it blocks the
        poll with nothing written, as the main model does. Found out per
        target it would fail every scene asking for English, and an earlier
        target's files would already be on disk."""
        name = self.cfg.model.translate_model
        if not name or whisper_translates(self.cfg.model.name):
            return
        if any(lang == "en" and not langs.same_language(lang, src)
               and not self._nothing_to_write(local, scene, lang)
               for lang in langs_):
            self.models.get(name)

    def _drop_unreplaced_stale(self, local, scene):
        """Remove our subtitles for the old video that nothing rewrote: the
        language is no longer produced, and the ledger would otherwise lose
        track of a file describing content that is gone."""
        if self.cfg.run.dry_run:
            return
        for path in sorted(self._stale - self._written):
            if not self._is_stale_ours(path):
                continue
            # A same-stem sibling may have rewritten this name since: it is
            # then the sibling's current subtitle, not the old video's.
            if (self.library.owned_elsewhere(scene, path)
                    or subtitles.stem_rival(local, self.library.rivals(local))):
                log.info("  keeping %s: another video owns that name", path.name)
                continue
            try:
                path.unlink()
            except OSError as e:
                log.warning("  could not remove outdated %s: %s", path.name, e)
                continue
            log.info("  removed %s: it described the video before it changed",
                     path.name)
            side = subtitles.sidecar_for(path)
            try:
                side.unlink(missing_ok=True)
            except OSError as e:
                log.warning("  removed %s but not its sidecar %s: %s",
                            path.name, side.name, e)

    def _require_writable(self, local, scene, wanted):
        """Stop before the transcription, not after it: a destination nobody
        can write to would otherwise fail every scene once its audio has been
        fully transcribed. Skipped when every target is already on disk or
        covered, and nothing would be written anyway."""
        cfg = self.cfg
        if cfg.run.dry_run:
            return
        fault = _write_fault(local.parent)
        if fault is None:
            return
        if all(t != tags.AUTO and self._nothing_to_write(local, scene, t)
               for t in wanted):
            return
        raise outcomes.Unwritable(
            f"{local.parent} is not writable by this container ({fault})")

    def _nothing_to_write(self, local, scene, lang):
        formats = self.cfg.output.formats
        if not any(self._may_write(subtitles.dest_for(local, lang, f))
                   for f in formats):
            return True
        return self._covered_by(local, scene, lang) is not None

    def _covered_by(self, local, scene, lang):
        """The file of an equivalent spelling that already covers `lang`.

        The library may already carry this language under another spelling of
        the same code; writing ours as well would just add a duplicate
        track. Our own destinations are excluded: `should_write` has already
        ruled on those, and counting one of them as "covered" is how
        regenerate=if-ours came to refuse to regenerate anything once the
        caption was registered — in folder mode, where the caption list is
        read off the disk we just wrote to, that would be always."""
        if self.cfg.run.regenerate == "always":
            return None
        formats = self.cfg.output.formats
        mine = {subtitles.dest_for(local, lang, f) for f in formats}
        for f in formats:
            covered = captions.existing_file(local, scene, lang, ext=f)
            if covered is not None and covered not in mine:
                return covered
        return None

    def _writable_elsewhere(self, scenes, scene):
        """Whether another queued scene's directory is visible and writable
        right now: evidence the fault is this directory, not the worker."""
        checked = {self.library.to_local(scene).parent}
        for other in scenes:
            if other is scene or not other.get("files"):
                continue
            local = self.library.to_local(other)
            if local.parent in checked or not _visible(local):
                continue
            checked.add(local.parent)
            if _write_fault(local.parent) is None:
                return True
        return False

    def _attempt(self, local, scene, src, target, cache, duration):
        # One target raising must not take the files earlier targets wrote
        # out of the result: they still need registering, and the ledger
        # still needs to hear about them.
        before = len(self._written)
        try:
            return self.produce(local, scene, src, target, cache, duration)
        except outcomes.Blocked:
            raise
        except Exception as e:
            lang = src if target == tags.AUTO else target
            log.error("  %s FAILED: %s: %s", lang, type(e).__name__, e)
            return outcomes.Target(lang, outcomes.ERROR,
                                   f"{type(e).__name__}: {e}",
                                   new_caption=len(self._written) > before)

    def produce(self, local, scene, src, target, cache, duration):
        cfg = self.cfg
        lang = src if target == tags.AUTO else target

        # Belt and braces: a tag was validated before it got here, but the
        # `auto` target takes its language from Whisper's detector at runtime.
        if not langs.is_caption_suffix(lang):
            log.warning("  refusing to write .%s.srt: %s", lang,
                        langs.reject_reason(lang))
            return outcomes.Target(lang, outcomes.UNSUPPORTED,
                                   "not a caption language the library can attach")

        formats = cfg.output.formats
        pending = [f for f in formats
                   if self._may_write(subtitles.dest_for(local, lang, f))]
        if not pending:
            why = ("not ours to overwrite" if cfg.run.regenerate == "if-ours"
                   else "exists")
            log.info("  %s.%s %s, skipping", lang, "/".join(formats), why)
            # A scan lost to a kill, or a file from folder mode: on disk, but
            # nothing would ever ask the library to attach it. A Stash without
            # captions says null; one that cannot tell leaves the field out.
            unlisted = "captions" in scene and any(
                _visible(subtitles.dest_for(local, lang, f))
                and not captions.registered(scene, lang, ext=f)
                for f in formats)
            return outcomes.Target(lang, outcomes.SKIPPED, why,
                                   new_caption=unlisted)
        # Only reached when something would be written: a file already there
        # is the owner's, and skipping it above is the quiet answer.
        rival = subtitles.stem_rival(local, self.library.rivals(local))
        if rival is not None:
            log.error("  %s would share %s with %s and overwrite it; "
                      "not writing", local.name,
                      subtitles.dest_for(local, lang, pending[0]).name, rival.name)
            return outcomes.Target(
                lang, outcomes.UNSUPPORTED,
                f"shares its subtitle name with {rival.name}")
        dest = subtitles.dest_for(local, lang, pending[0])
        # Overwriting our own file is only safe when nothing else could own
        # it: a sibling tagged in an earlier or later poll is not a rival.
        if cfg.run.regenerate != "never":
            # Not this scene's own files: an earlier target of it (or a held
            # attempt) wrote them, and no sibling is behind that.
            own = self._written | self._carried
            ours = [f for f in pending
                    if subtitles.dest_for(local, lang, f) not in own
                    and subtitles.looks_generated(subtitles.dest_for(local, lang, f))]
            siblings = self.library.sleeping_siblings(local, scene) if ours else []
            if siblings:
                sibling = siblings[0]
                log.error("  %s.%s was written by this tool and may be %s's; "
                          "not overwriting it", lang, "/".join(ours), sibling.name)
                return outcomes.Target(
                    lang, outcomes.UNSUPPORTED,
                    f"its subtitle may belong to {sibling.name}")

        covered = self._covered_by(local, scene, lang)
        if covered is not None:
            log.info("  %s already covers %s, skipping", covered.name, lang)
            return outcomes.Target(lang, outcomes.SKIPPED,
                                   f"covered by {covered.name}")

        self.store.update(target=lang, position=0.0)
        ready_made = self._from_moansubs(local, scene, src, lang, duration, cache)
        if ready_made is not None:
            return ready_made
        salvage_new = False
        asr_model = cfg.model.name

        # Whisper can only translate INTO English, and turbo cannot translate
        # at all, so anything else has to go through the LLM.
        # Whisper reports jw for the Javanese a tag calls jv; comparing the
        # spellings would send the language it just heard to the LLM.
        if langs.same_language(lang, src):
            route = "transcribe"
        elif lang == "en" and whisper_translates(cfg.model.name):
            route = "whisper-translate"
        elif lang == "en" and cfg.model.translate_model:
            route = "whisper-translate-alt"
        else:
            route = "llm"

        if route == "transcribe":
            cues = self._transcribed(local, src, cache)
        elif route == "whisper-translate":
            self.store.update(stage=f"translating {src} → en (whisper)")
            cues, _ = self.models.transcribe(local, src, "translate",
                                             on_progress=self._progress,
                                             **self._hints)
        elif route == "whisper-translate-alt":
            asr_model = cfg.model.translate_model
            self.store.update(stage=f"translating {src} → en ({cfg.model.translate_model})")
            cues, _ = self.models.transcribe(
                local, src, "translate", model=cfg.model.translate_model,
                on_progress=self._progress, **self._hints)
        else:
            cues, salvage_new, why = self._via_llm(local, scene, src, lang,
                                                   cache, duration)
            if cues is None:
                # The translation did not happen, but a salvaged transcript
                # in a language the library has not seen still needs registering.
                return outcomes.Target(lang, why[0], why[1],
                                       new_caption=salvage_new)

        if not cues:
            log.info("  no speech found for %s, nothing written", lang)
            return outcomes.Target(lang, outcomes.NO_SPEECH,
                                   new_caption=salvage_new)
        if cfg.run.dry_run:
            log.info("  [dry run] would write %s (%d cues)", dest.name, len(cues))
            return outcomes.Target(lang, outcomes.DRY_RUN, f"{len(cues)} cues")
        wrote = self.write(cues, local, scene, src, lang, duration,
                           mt_model=cfg.ollama.model if route == "llm" else "",
                           asr_model=asr_model)
        # Only a language the library has not seen before needs a rescan; rewriting
        # a registered caption is served from disk.
        new = any(not captions.registered(scene, lang, ext=f) for f in wrote)
        return outcomes.Target(lang, outcomes.WRITTEN, f"{len(cues)} cues",
                               new_caption=new or salvage_new)

    def _from_moansubs(self, local, scene, src, lang, duration, cache):
        """The target, if somebody already made this subtitle, else None."""
        if not self.moansubs.enabled:
            return None
        if self._releases is None:
            self.store.update(stage="looking on MoanSubs")
            self._releases = self.moansubs.releases(
                local, duration, self.library.fingerprints(scene))
        track = self.moansubs.pick(self._releases, lang)
        if track is None:
            return None
        made = "machine-made" if track.get("generated") else "human-made"
        what = f"{made}, MoanSubs track {track['id']}"
        if self.cfg.run.dry_run:
            log.info("  [dry run] would take %s from MoanSubs (%s)", lang, what)
            return outcomes.Target(lang, outcomes.DRY_RUN, what)
        cues = self.moansubs.fetch(track, duration)
        if cues is None:
            return None
        log.info("  %s: %s, not transcribing", lang, what)
        # Written as it came: our marker would claim somebody else's work.
        wrote = self.write(cues, local, scene, src, lang, duration, ours=False)
        if not wrote:
            return outcomes.Target(lang, outcomes.SKIPPED, "exists")
        self.library.note_fetched(
            [subtitles.dest_for(local, lang, f) for f in wrote])
        if langs.same_language(lang, src):
            cache[src] = subtitles.without_marker(cues)
        new = any(not captions.registered(scene, lang, ext=f) for f in wrote)
        return outcomes.Target(lang, outcomes.WRITTEN,
                               f"{len(cues)} cues, {what}", new_caption=new)

    def write(self, cues, local, scene, src, lang, duration, mt_model="",
              asr_model="", ours=True):
        """Add the generation marker and write every requested format that
        `should_write` allows; returns the formats written.

        The marker is applied here rather than upstream so it can never be
        handed to the translator: translate() only ever sees transcribed cues.

        A destination already written for this scene is left alone. The
        source-language transcript has two claims on it — the salvage write
        that guards the LLM call, and `subs:<src>` asked for as a target in
        its own right — and whichever runs second was rewriting the first
        one's bytes: same cached cues, same provenance (dated, not stamped),
        one more line in the log and one more row on the status page for a
        file that had not changed.
        """
        cfg = self.cfg
        prov = self.provenance(src, lang, mt_model, asr_model)
        annotated = subtitles.with_annotation(
            cues, prov,
            mode=cfg.annotate.mode,
            seconds=cfg.annotate.seconds,
            gap=cfg.annotate.gap,
            media_duration=duration,
            template=cfg.annotate.text or subtitles.DEFAULT_TEMPLATE,
        )
        note = prov.as_json(cues=len(cues))
        if not ours:
            annotated, note = cues, None
        wrote = []
        for fmt in cfg.output.formats:
            dest = subtitles.dest_for(local, lang, fmt)
            if dest in self._written:
                continue
            # Asked per format: a hand-made .srt beside a missing .vtt is
            # still hand-made.
            if not self._may_write(dest):
                continue
            # A mount that dropped mid-transcription hides the old subtitle,
            # which would then be noted as new and certified when the write
            # fails, or written into the bare mountpoint and certified there.
            if not _visible(local):
                raise FileNotFoundError(f"{local} is no longer visible")
            # A new file is recorded before the write, so a kill between the
            # two cannot leave it untracked; if the write fails, the record
            # names a file that is not there, which is filtered as missing.
            # An existing one (the old video's subtitle on a redo) only after:
            # recorded first, a failed write would certify the old text.
            fresh = dest not in self._stale and not _visible(dest)
            if fresh:
                self.library.wrote(scene, [dest])
            self.library.writing(dest)
            try:
                subtitles.write_text(
                    subtitles.render(annotated, fmt=fmt, note=note), dest)
            except OSError as e:
                if e.errno in _CANNOT_WRITE:
                    raise outcomes.WriteFailed(
                        f"could not write {dest}: {e.strerror}") from e
                raise
            self._written.add(dest)
            if not fresh:
                self.library.wrote(scene, [dest])
            if ours:
                self.library.wrote_ours(dest)
            wrote.append(fmt)
            log.info("  wrote %s (%d cues)", dest.name, len(cues))
            self.store.add_completed(f"{dest.name} — {len(cues)} cues")
            if not ours:
                # Ours, describing the text just replaced.
                with contextlib.suppress(OSError):
                    subtitles.sidecar_for(dest).unlink()
            elif cfg.annotate.sidecar:
                # Optional, and the subtitle has landed: a sidecar that cannot
                # be written (a filename that is not valid UTF-8 cannot be
                # encoded into it) must not fail the target.
                try:
                    subtitles.write_text(prov.as_json(cues=len(cues),
                                                      media=str(local)),
                                         subtitles.sidecar_for(dest))
                except Exception as e:
                    # An old sidecar would describe the previous text.
                    with contextlib.suppress(OSError):
                        subtitles.sidecar_for(dest).unlink()
                    log.warning("  could not write the sidecar for %s: %s",
                                dest.name, e)
        return wrote

    def provenance(self, src, dst, mt_model="", asr_model=""):
        return subtitles.Provenance(
            version=__version__,
            asr_model=asr_model or self.cfg.model.name,
            mt_model=mt_model,
            src=src, src_name=langs.name_of(src),
            dst=dst, dst_name=langs.name_of(dst),
            date=time.strftime("%Y-%m-%d"),
        )

    def _transcribed(self, local, src, cache):
        if src not in cache:
            self.store.update(stage=f"transcribing {src}")
            cache[src], _ = self.models.transcribe(local, src, "transcribe",
                                                   on_progress=self._progress,
                                                   **self._hints)
        return cache[src]

    def _source_cues(self, local, scene, src, cache):
        """Cues to translate from.

        An existing transcript in the source language is read rather than
        re-derived: the audio has already been through Whisper once and
        doing it again costs minutes per scene for the same text. A
        hand-made or downloaded transcript is a better source than a fresh
        machine one anyway.
        """
        if src in cache:
            return cache[src]
        # Apart from the cues heard here: written out as `src`, these would
        # carry our marker over somebody else's text.
        reused = ("reused", src)
        if reused in cache:
            return cache[reused]
        # regenerate=always is a request to redo the work, not to recycle it;
        # if-ours says the same of files carrying our marker.
        if self.cfg.run.reuse_transcript and self.cfg.run.regenerate != "always":
            for path in self._transcripts(local, scene, src):
                # if-ours asks for our own output to be redone; translating
                # from it would republish the old transcript with a new date.
                if (self.cfg.run.regenerate == "if-ours"
                        and subtitles.looks_generated(path)):
                    continue
                # A changed video's old transcript describes content that is
                # gone, whatever REGENERATE says.
                if self._is_stale_ours(path):
                    continue
                existing = subtitles.load(path)
                if existing:
                    log.info("  translating from %s (%d cues), no new transcription",
                             path.name, len(existing))
                    cache[reused] = existing
                    return existing
        return self._transcribed(local, src, cache)

    def _transcripts(self, local, scene, src):
        """Where a transcript in `src` may be: under the name we would write,
        or another spelling the library lists, in either format."""
        out = []
        for fmt in dict.fromkeys((*self.cfg.output.formats, "srt", "vtt")):
            out.append(subtitles.dest_for(local, src, fmt))
            listed = captions.existing_file(local, scene, src, ext=fmt)
            if listed is not None:
                out.append(listed)
        return [p for p in dict.fromkeys(out) if _visible(p)]

    def _via_llm(self, local, scene, src, lang, cache, duration):
        """(cues or None, salvage needs registering, (action, detail))."""
        cfg = self.cfg
        cues = self._source_cues(local, scene, src, cache)
        if not cues:
            # Nothing was said, so nothing is missing.
            return [], False, ("", "")
        # Keep the transcript we just paid for even if the LLM step fails,
        # otherwise minutes of CPU work go in the bin.
        salvage_new = False
        # Nobody asked for this file, so a transcript of any kind already
        # there stays, whatever REGENERATE says.
        if (not cfg.run.dry_run
                and all(self._is_stale_ours(p) or p in self._written
                        for p in self._transcripts(local, scene, src))):
            wrote = self.write(cues, local, scene, src, src, duration)
            salvage_new = any(not captions.registered(scene, src, ext=f)
                              for f in wrote)
        if not cfg.ollama.url:
            log.info("  cannot produce %s: %s cannot translate and no OLLAMA_URL "
                     "is set. Set OLLAMA_URL, or TRANSLATE_MODEL=large-v3 for "
                     "English output.", lang, cfg.model.name)
            return None, salvage_new, (
                outcomes.UNSUPPORTED,
                f"{cfg.model.name} cannot translate and OLLAMA_URL is unset")
        # Ollama may have come up after we did; ready() is also what pulls
        # the model, and without it every translation is a 404.
        if not self._llm_ready:
            self._llm_ready = self.ollama.ready()
        self.store.update(stage=f"translating {src} → {lang} (llm)", position=0.0)

        def on_progress(done, total):
            self.store.update(position=duration * done / max(1, total))

        try:
            translated = self.ollama.translate(cues, src, lang,
                                               on_progress=on_progress)
            return translated, salvage_new, ("", "")
        except Exception as e:
            action = outcomes.TRANSIENT if is_transient(e) else outcomes.ERROR
            log.info("  translation to %s failed: %s", lang, e)
            kept = [subtitles.dest_for(local, src, f)
                    for f in cfg.output.formats]
            kept = [p.name for p in kept if p in self._written]
            if kept:
                log.info("  source transcript kept as %s", ", ".join(kept))
            return None, salvage_new, (action, f"translation failed: {e}")

    # -- loop -------------------------------------------------------------

    def _due(self, scenes):
        """The scenes not waiting out a retry backoff."""
        ids = {s["id"] for s in scenes}
        # A request withdrawn while it waited must not keep its count.
        for sid in [k for k in self._retries if k not in ids]:
            del self._retries[sid]
        for sid in [k for k in self._unrecorded if k not in ids]:
            del self._unrecorded[sid]
        # Absent is not finished (a file settling, a tag briefly gone): what
        # it wrote stays its own until another writer changes the file.
        for sid in [k for k in self._rewritten if k not in ids]:
            held = {p: key for p, key in self._rewritten[sid].items()
                    if _file_key(p) == key}
            if held:
                self._rewritten[sid] = held
            else:
                del self._rewritten[sid]
        now = self._now()
        return [s for s in scenes
                if self._retries.get(s["id"], (0, 0))[1] <= now]

    def _retry_later(self, scene, what="LLM unreachable"):
        """Hold a scene for something that may pass; False once the budget is
        spent and it should be finished as failed."""
        sid = scene["id"]
        tries = self._retries.get(sid, (0, 0))[0]
        budget = self.cfg.run.retry_transient
        if tries >= budget:
            if budget:
                log.info("  %s after %d retries, giving up", what, tries)
            return False
        delay = min(RETRY_FIRST * 2 ** tries, RETRY_MAX)
        self._retries[sid] = (tries + 1, self._now() + delay)
        self._waiting[sid] = (self._title(scene), what)
        if self.cfg.run.run_once:
            log.info("  %s: left queued for a later run", what)
        else:
            log.info("  %s: retry %d of %d in %d min",
                     what, tries + 1, budget, delay // 60)
        return True

    def _retry_unrecorded(self, scene):
        """Hold a scene whose outcome could not be recorded. It would be done
        again on every poll otherwise, under REGENERATE=always in full."""
        sid = scene["id"]
        tries = self._unrecorded.get(sid, 0)
        self._unrecorded[sid] = tries + 1
        self._retries[sid] = (0, self._now() + min(RETRY_FIRST * 2 ** min(tries, 10),
                                                   RETRY_MAX))
        self._waiting[sid] = (self._title(scene), "its outcome could not be recorded")

    @staticmethod
    def _title(scene):
        files = scene.get("files") or []
        return scene.get("title") or (
            files[0]["path"].replace("\\", "/").rpartition("/")[2] if files
            else str(scene["id"]))

    def _publish_queue(self, coming):
        """What the page lists: the scenes next in line, and those held back."""
        due_in = time.time() - self._now()
        held = [{"id": sid, "title": self._waiting.get(sid, (sid, ""))[0],
                 "why": self._waiting.get(sid, (sid, ""))[1],
                 "tries": tries,
                 # Those are tried for as long as it takes.
                 "budget": (0 if sid in self._unrecorded
                            else self.cfg.run.retry_transient),
                 "due": due + due_in}
                for sid, (tries, due) in self._retries.items()]
        held.sort(key=lambda h: h["due"])
        held += [{"id": s["id"], "title": self._title(s),
                  "why": "its folder is empty, as when a mount drops",
                  "tries": 0, "budget": 0, "due": None}
                 for s in self._unreachable]
        self.store.update(
            queue=len(coming), retry_waiting=len(self._retries),
            upcoming=[{"id": s["id"], "title": self._title(s),
                       "targets": self.library.targets_for(s)}
                      for s in coming[:LISTED]],
            held=held[:LISTED], held_count=len(held))

    def _apply_retries(self):
        """Hand over what the status page's retry buttons asked for. True if
        one could not be, which the page's note then says."""
        failed = False
        for entry in self.control.take_retries():
            # Redone since the button was pressed, while this scene or an
            # earlier one was in hand: asking again would do it twice.
            if not self.history.is_latest(entry):
                continue
            sid, name = entry["id"], entry.get("title") or entry["id"]
            try:
                if sid in self._retries:
                    self._retries[sid] = (self._retries[sid][0], self._now())
                else:
                    self.library.retry(entry)
                self._reasked[sid] = entry
                log.info("trying %s again, as asked on the status page", name)
            except Exception as e:
                self.history.not_asked(entry)
                log.error("could not queue %s again: %s", name, e)
                self.store.update(poll_note=f"could not queue {name} again: {e}")
                failed = True
        return failed

    def _forget_withdrawn(self, scenes):
        """Offer the button again where the new request was taken back."""
        ids = {s["id"] for s in scenes}
        for sid in [k for k in self._reasked if k not in ids]:
            self.history.not_asked(self._reasked.pop(sid))

    def _hold(self, scene):
        """Remember what this unfinished attempt wrote, for the next one."""
        done = {p: _file_key(p) for p in self._written | self._carried}
        if done:
            self._rewritten.setdefault(scene["id"], {}).update(done)

    def _mount_alive(self, scenes, scene):
        """Whether another queued file is visible right now.

        Checked at the moment of the verdict, not remembered from earlier in
        the poll, so a mount that drops mid-queue stops the tagging rather
        than failing everything after it.
        """
        return any(other is not scene and other.get("files")
                   and _visible(self.library.to_local(other))
                   for other in scenes)

    def run(self):
        pending_scans = set()
        try:
            return self._loop(pending_scans)
        finally:
            # A stop arrives as SystemExit, mid-scene if need be: a scene can
            # take hours. What earlier scenes wrote must still reach the library.
            self.library.flush(pending_scans)

    def _loop(self, pending_scans):
        cfg = self.cfg
        poll = cfg.run.poll_seconds
        while not self.control.stopping:
            if self.control.paused:
                self.store.update(status="paused", next_poll=None)
                self.control.sleep(1.0)
                continue
            keep_note = self._apply_retries()
            try:
                scenes = self.library.poll()
                self._forget_withdrawn(scenes)
                if not keep_note:
                    self.store.update(poll_note=None)
                self.publish_requests()
                self.store.health("library", True)
            except Exception as e:
                self.store.health("library", False, str(e))
                log.error("could not read the library (%s): %s",
                          self.library.label(), e)
                self.store.update(status="error", stage=str(e)[:200],
                                  next_poll=time.time() + poll)
                if cfg.run.run_once:
                    return 1
                self.control.sleep(poll)
                continue

            polled = scenes
            scenes = self._due(polled)
            if cfg.run.dry_run:
                scenes = [s for s in scenes if s["id"] not in self._dry_seen]
            self._unreachable = []
            self._publish_queue(scenes)
            if scenes:
                log.info("queue: %d scene(s)", len(scenes))
            blind = None
            left = []
            # How many scenes each directory (each video, for Cove) still has
            # coming. Counted rather than inferred from the path changing
            # between scenes: the sort is an optimisation Stash may refuse,
            # and on an id-sorted queue the same directory comes back dozens
            # of times.
            remaining = Counter(self.library.parent_of(s) for s in scenes)
            last_scan = time.monotonic()
            for i, scene in enumerate(scenes):
                if self.control.stopping or self.control.paused:
                    left = scenes[i:]
                    break
                self._apply_retries()
                self._publish_queue(scenes[i + 1:])
                # The queue can take days, so the request may be long gone.
                # The first scene was read a moment ago.
                if i and not self.library.still_wanted(scene):
                    log.info("scene %s: no longer asking, skipping", scene["id"])
                    remaining[self.library.parent_of(scene)] -= 1
                    continue
                result = outcomes.failed("unhandled error")
                raised = False
                try:
                    result = self.process_scene(scene)
                    if result.invisible and self._written:
                        pending_scans.add(self.library.parent_of(scene))
                except outcomes.Unwritable as e:
                    if self._written:
                        pending_scans.add(self.library.parent_of(scene))
                    late = isinstance(e, outcomes.WriteFailed)
                    held = late and self._retry_later(scene, "could not write")
                    if ((held or not late)
                            and not self._writable_elsewhere(polled, scene)):
                        self._hold(scene)
                        blind = str(e)
                        log.error("%s; nothing tagged, trying again next poll",
                                  blind)
                        break
                    if held:
                        self._hold(scene)
                        log.error("  %s", e)
                        remaining[self.library.parent_of(scene)] -= 1
                        continue
                    log.error("  FAILED: %s", e)
                    result = (outcomes.failed if late else outcomes.unwritable)(
                        str(e))._replace(wrote=tuple(sorted(self._written)))
                except outcomes.Blocked as e:
                    self._hold(scene)
                    if self._written:
                        pending_scans.add(self.library.parent_of(scene))
                    blind = str(e)
                    log.error("%s; nothing tagged, trying again next poll", blind)
                    break
                except Exception as e:
                    log.error("  FAILED: %s: %s", type(e).__name__, e)
                    raised = True
                    result = outcomes.failed(f"{type(e).__name__}: {e}")
                    self.store.add_completed(
                        f"FAILED scene {scene['id']}: {type(e).__name__}")
                except BaseException:
                    # Stopped mid-scene. It keeps its request and is redone,
                    # but under REGENERATE=never the redo skips these files,
                    # so this is the only scan they would get.
                    if self._written:
                        pending_scans.add(self.library.parent_of(scene))
                        # In case the stop landed between a write and its
                        # ledger update.
                        self.library.wrote(scene, sorted(self._written))
                    raise
                if (result.invisible and self.library.guards_mount
                        and not self._mount_alive(polled, scene)):
                    self._hold(scene)
                    blind = self.library.blind_hint(self.library.to_local(scene))
                    log.error("%s; nothing tagged, trying again next poll", blind)
                    break
                if (result.invisible and self.library.guards_mount
                        and not _looks_gone(self.library.to_local(scene))):
                    # Another mount is up, but this one looks dropped: the
                    # scene keeps its request and the queue goes on.
                    self._hold(scene)
                    self._unreachable.append(scene)
                    remaining[self.library.parent_of(scene)] -= 1
                    continue
                if cfg.run.dry_run:
                    # Not seen: a file that was not there, or a scene that
                    # raised, has not really been looked at.
                    if not (result.invisible or raised):
                        self._dry_seen.add(scene["id"])
                    continue
                self.history.record(scene, result,
                                    self.library.request_names(scene))
                parent = self.library.parent_of(scene)
                remaining[parent] -= 1
                # Queued first: the file is on disk whether or not the outcome
                # gets recorded, and the redo would find nothing new to scan.
                if result.needs_scan:
                    pending_scans.add(parent)
                if result.retry and self._retry_later(scene):
                    self._hold(scene)
                else:
                    self._retries.pop(scene["id"], None)
                    # Folder mode's unrecorded outcomes keep the ledger's
                    # pending record, which is what the next attempt reads.
                    self._rewritten.pop(scene["id"], None)
                    try:
                        self.library.finish(scene, result)
                        self._unrecorded.pop(scene["id"], None)
                    except Exception as e:
                        log.error("  could not record the outcome: %s", e)
                        self._hold(scene)
                        self._retry_unrecorded(scene)
                # Nothing more is coming for this directory, so it will not
                # get a better moment than now. The interval covers the one
                # that takes longer to finish than a caption can wait.
                if pending_scans and (
                        not remaining[parent]
                        or time.monotonic() - last_scan >= SCAN_INTERVAL):
                    self.library.flush(pending_scans)
                    last_scan = time.monotonic()

            # Also covers breaking out of the loop for pause or stop, so a
            # written caption is never left unregistered.
            self.library.flush(pending_scans)
            if blind:
                left = [s for s in scenes[i:] if s["id"] not in self._retries]
            self._publish_queue(left)
            if self._unreachable:
                log.error("%d scene(s) left queued: the folder holding them is "
                          "empty, as when a mount drops. If the videos were "
                          "deleted, remove their request tags", len(self._unreachable))

            if blind:
                self.store.update(status="error", stage=blind, scene=None,
                                  scene_id=None, target=None, targets=[],
                                  next_poll=time.time() + poll)
                if cfg.run.run_once:
                    return 1
                self.control.sleep(poll)
                continue
            if cfg.run.run_once:
                log.info("done (RUN_ONCE)")
                return 0
            self.store.update(status="idle", scene=None, scene_id=None, stage=None,
                              target=None, targets=[], position=0.0, duration=0.0,
                              source_lang=None, lang_confidence=None,
                              started_scene=None,
                              next_poll=time.time() + poll)
            self.control.sleep(poll)
        return 0
