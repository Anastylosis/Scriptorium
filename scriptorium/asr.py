"""Whisper transcription and the hallucination filter."""

import logging
import re
import unicodedata

from . import audio
from .outcomes import Blocked

log = logging.getLogger(__name__)

# Cue geometry. faster-whisper's `vad_filter` transcribes a timeline with the
# silence cut out and then maps the timestamps back onto the original. A
# segment whose end lands past a removed stretch is restored to the *far* side
# of it, so a two-word line can come back holding the screen until the next
# person speaks -- minutes, on sparse audio. The tell is that consecutive cues
# come back exactly contiguous, end[i] == start[i+1] to the millisecond, which
# real speech never is. Nothing in the text filters below sees this: it is a
# timestamp artefact, not a hallucinated word.
#
# So cap what a cue may occupy. 7s is the usual broadcast ceiling for a single
# subtitle event; the floor keeps a one-word cue on screen long enough to read.
# The true end is not recoverable here -- only bounded.
#
# Without word timings the bound also follows the text: a two-word cue whose end
# was stretched would otherwise sit there for the full 7s. 15 characters per
# second is the usual adult reading speed; the pad covers reaction time. A
# CJK character carries about three Latin ones, so it counts as three.
MAX_CUE_SECONDS = 7.0
MIN_CUE_SECONDS = 1.2
READING_CPS = 15.0
READING_PAD = 1.0
CJK_WEIGHT = 3
CJK = re.compile("[\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef\U00020000-\U0002fa1f]")
# Roughly one frame at 25fps: enough that two cues never render stacked.
CUE_GAP_SECONDS = 0.04
# Two 42-column lines. Counted in terminal columns, so a full-width CJK
# character is two: 84 of them would be 168 columns of screen. Without word
# timings a split is timed by length.
MAX_CUE_CHARS = 84
# What segments that share a start may merge into: two screens of text, since
# one past that is an unreadable block however long it is shown.
MAX_MERGED_COLS = 2 * MAX_CUE_CHARS
SENTENCE_END = ".?!…。？！"
CLOSERS = "\"'”’)»」』"
# A boundary is punctuation followed by a space or the end; CJK marks need no
# space. Decimals and abbreviations like "3.5" never match.
_CLOSE = re.escape(CLOSERS)
SENTENCE_RE = re.compile(rf"[.?!…]+[{_CLOSE}]*(?=\s|$)|[。？！]+[{_CLOSE}]*")
CLAUSE_RE = re.compile(r"[,;:](?=\s)|[、，；：]")

# Segments matching these are almost always Whisper hallucinating on non-speech.
JUNK_PATTERNS = [
    re.compile(p, re.IGNORECASE) for p in [
        r"^\s*subtitle[sd]?\s+by\b", r"^\s*subs?\s+by\b", r"\bamara\.org\b",
        r"^\s*thanks?\s+for\s+watching", r"^\s*thank\s+you\s+for\s+watching",
        r"^\s*please\s+subscribe", r"^\s*www\.", r"^\s*http", r"^\s*\[?music\]?\s*$",
        r"^\s*subtítulos\s+(por|realizados)", r"^\s*¡?\s*gracias\s+por\s+ver",
    ]
]


class ModelLoadError(Blocked):
    """The model cannot be loaded (no network for the download, a full
    /models, DEVICE=cuda without a GPU). Every scene would fail the same way."""


def whisper_translates(name: str) -> bool:
    """Whisper's turbo checkpoints were fine-tuned on transcription data with
    translation excluded. Asking them for task="translate" does not fail — it
    silently returns a transcript in the source language. So English output
    must not be routed through Whisper when running a turbo model."""
    return "turbo" not in name.lower()


def _cols(text):
    """Display columns: East Asian Wide and Fullwidth characters take two."""
    return len(text) + sum(unicodedata.east_asian_width(c) in "WF" for c in text)


def _fit(text, limit):
    """How many leading characters of `text` fit in `limit` columns (at least 1)."""
    used = 0
    for i, c in enumerate(text):
        used += _cols(c)
        if used > limit:
            return max(i, 1)
    return len(text)


def _reading_seconds(text):
    n = len(text) + (CJK_WEIGHT - 1) * len(CJK.findall(text))
    return n / READING_CPS + READING_PAD


def _reading_limit(text):
    """How long `text` may stay up when its end is not trustworthy."""
    return min(max(_reading_seconds(text), MIN_CUE_SECONDS), MAX_CUE_SECONDS)


def _join(a, b):
    """Two segments' text as one cue. Only Han and kana run on without a
    space; Hangul, Thai and the rest put one between phrases, so a segment
    boundary gets one."""
    return a + ("" if CJK.match(b[0]) and CJK.match(a[-1]) else " ") + b


def _split_text(text):
    """Break text into pieces of at most MAX_CUE_CHARS columns: at sentence
    ends, else clause marks, else spaces, else anywhere (unspaced scripts).

    Returns (pieces, gaps), gaps[i] being what joins pieces[i] and [i + 1]
    back up: a space where the cut took whitespace, else nothing. Guessed
    from the script instead, Thai lost the spaces between its phrases."""
    pieces, gaps = [], []
    while _cols(text) > MAX_CUE_CHARS:
        cut = 0
        reach = _fit(text, MAX_CUE_CHARS) + 1
        for rx in (SENTENCE_RE, CLAUSE_RE):
            ends = [m.end() for m in rx.finditer(text, 0, reach)
                    if _cols(text[:m.end()].strip()) <= MAX_CUE_CHARS]
            if ends:
                cut = ends[-1]
                break
        if not cut:
            # Even pieces, so 90 columns do not become 84 and 6.
            width = _cols(text)
            size = _fit(text, -(-width // -(-width // MAX_CUE_CHARS)))
            cut = text.rfind(" ", 1, size + 1)
            if cut <= 0:
                cut = size
        head, rest = text[:cut].strip(), text[cut:].strip()
        pieces.append(head)
        gaps.append(" " if len(head) + len(rest) < len(text) else "")
        text = rest
    if not text:
        return pieces, gaps[:-1]
    return pieces + [text], gaps


def _split_segment(start, end, text):
    """Spread a segment's span over its pieces in proportion to their length.

    The span is first bounded by twice the text's reading time: a stretched
    end would otherwise push every later piece far past the speech."""
    pieces, gaps = _split_text(text)
    if len(pieces) < 2:
        return [(start, end, text)]
    span = min(end - start, 2 * _reading_seconds(text))
    sizes = [_cols(p) for p in pieces]
    # Pieces too short for MIN_CUE_SECONDS are merged into a neighbour rather
    # than floored: floors laid end to end run past the segment, and the next
    # speech would then start before the cues already emitted.
    while len(pieces) > 1 and span * min(sizes) / sum(sizes) < MIN_CUE_SECONDS:
        i = sizes.index(min(sizes))
        j = i - 1 if i and (i == len(pieces) - 1 or sizes[i - 1] <= sizes[i + 1]) else i + 1
        a, b = sorted((i, j))
        pieces[a:b + 1] = [pieces[a] + gaps.pop(a) + pieces[b]]
        sizes[a:b + 1] = [sizes[a] + sizes[b]]
    if len(pieces) < 2:
        return [(start, end, text)]
    total, t, parts = sum(sizes), start, []
    for piece, size in zip(pieces, sizes):
        dur = span * size / total
        parts.append((t, t + dur, piece))
        t += dur
    return parts


def _usable_words(s):
    words = getattr(s, "words", None)
    if not words:
        return None
    if any(w.start is None or w.end is None for w in words):
        return None
    return words


def _split_words(words):
    """Break words into runs of at most MAX_CUE_CHARS columns, as (start, end, text).

    Pieces are joined exactly as given: unspaced languages carry no spaces in
    `.word`, and spaced ones carry their own leading space.
    """
    parts = []
    while words:
        if _cols("".join(w.word for w in words).strip()) <= MAX_CUE_CHARS:
            cut = len(words)
        else:
            fits = [i for i in range(1, len(words))
                    if _cols("".join(w.word for w in words[:i]).strip()) <= MAX_CUE_CHARS]
            if not fits:
                cut = 1
            else:
                ends = [i for i in fits
                        if words[i - 1].word.strip().rstrip(CLOSERS).endswith(
                            tuple(SENTENCE_END))]
                cut = ends[-1] if ends else max(
                    fits, key=lambda i: (words[i].start - words[i - 1].end, i))
        run, words = words[:cut], words[cut:]
        text = "".join(w.word for w in run).strip()
        if text:
            parts.append((run[0].start, run[-1].end, text))
    return parts


def _plain(text):
    return re.sub(r"\W+", " ", text.lower()).strip()


def junk_patterns(phrases):
    """EXTRA_JUNK phrases as patterns for a whole segment in `_plain` form.
    `*` stands for any text, or none."""
    return [re.compile(r"\s*".join(
                (r".*" if part == "*" else re.escape(_plain(part)))
                for part in re.split(r"(\*)", phrase) if part == "*" or _plain(part)))
            for phrase in phrases]


def clean(segments, on_progress=None, words=False, hotwords="", junk=()):
    """Drop hallucinations, and bound how long a cue may hold the screen.

    Junk phrases, silence artefacts and repeat loops are filtered out; every
    surviving cue is clamped to MAX_CUE_SECONDS (less, for short text) and
    trimmed back if it would overlap the cue after it (see MAX_CUE_SECONDS on why faster-whisper hands
    us ends that run minutes past the speech).

    With `words`, a segment carrying word timings is timed from its first and
    last word, and split when too long for two lines. Without them a long
    segment is split by punctuation and its span shared out by length. Filters
    still see the whole segment.

    `hotwords` is the hint given to Whisper: over silence it can come back as
    if it had been spoken.

    faster-whisper yields segments lazily, so consuming them here doubles as
    the progress signal: each segment's end timestamp is how far into the
    media we have decoded. Progress fires before filtering so the bar does
    not stall through a long run of junk.
    """
    out, prev, repeats = [], None, 0
    # A single name may well be spoken; the list of them is the hint.
    echo = _plain(hotwords) if "," in hotwords else ""
    for s in segments:
        if on_progress is not None:
            on_progress(s.end)
        text = s.text.strip()
        if not text:
            continue
        if getattr(s, "no_speech_prob", 0) > 0.85:
            continue
        if getattr(s, "compression_ratio", 0) > 2.6:
            continue
        if any(p.search(text) for p in JUNK_PATTERNS):
            continue
        if junk and any(p.fullmatch(_plain(text)) for p in junk):
            continue
        if echo and _plain(text) == echo:
            continue
        norm = re.sub(r"\W+", "", text.lower())
        if norm == prev:
            repeats += 1
            if repeats >= 2:      # same line 3x running = decoder loop
                continue
        else:
            prev, repeats = norm, 0
        cues, timed = [(s.start, s.end, text)], False
        if words:
            w = _usable_words(s)
            if w:
                cues = ([(w[0].start, w[-1].end, text)]
                        if _cols(text) <= MAX_CUE_CHARS else _split_words(w)) or cues
                timed = True
        if not timed and _cols(text) > MAX_CUE_CHARS:
            cues = _split_segment(s.start, s.end, text)
        for start, end, cue_text in cues:
            # Word-timed ends are real, so only the broadcast ceiling applies.
            limit = MAX_CUE_SECONDS if timed else _reading_limit(cue_text)
            end = max(min(end, start + limit), start + MIN_CUE_SECONDS)
            # Trim the previous cue rather than looking ahead: clean() consumes
            # segments lazily and that iteration is the progress bar, so it must
            # not buffer one to peek at the next.
            if out:
                p_start, p_end, p_text = out[-1]
                if p_end > start - CUE_GAP_SECONDS:
                    if start - CUE_GAP_SECONDS < p_start + 0.05:
                        # No room left to show the previous cue: it starts
                        # with this one, and a sliver over it would overlap.
                        joined = _join(p_text, cue_text)
                        if _cols(joined) <= MAX_MERGED_COLS:
                            out.pop()
                            start, cue_text = p_start, joined
                            # The segment may have started before the cue it
                            # joins, so its end can fall before the new start.
                            end = max(end, start + MIN_CUE_SECONDS)
                        else:
                            # Too much for one screen: it follows the previous
                            # cue instead of piling onto it.
                            start = p_end + CUE_GAP_SECONDS
                            end = max(end, start + _reading_limit(cue_text))
                    else:
                        out[-1] = (p_start, start - CUE_GAP_SECONDS, p_text)
            out.append((start, end, cue_text))
    return out


class Models:
    """Lazily loaded, cached Whisper models.

    Not thread-safe: two concurrent loads would pull the model twice. There
    is exactly one worker thread by design.
    """

    def __init__(self, cfg):
        self.cfg = cfg
        self._cache = {}
        self._resolved = (None, 0)
        self._junk = junk_patterns(cfg.extra_junk)

    def get(self, name=None):
        name = name or self.cfg.name
        if name not in self._cache:
            # Imported here so the module graph stays stdlib-only until a
            # transcription actually starts.
            log.info("loading model %s (%s, %s threads)",
                     name, self.cfg.compute_type, self.cfg.threads)
            try:
                from faster_whisper import WhisperModel
                self._cache[name] = WhisperModel(
                    name, device=self.cfg.device,
                    compute_type=self.cfg.compute_type,
                    cpu_threads=self.cfg.threads,
                    download_root=self.cfg.directory,
                )
            except Exception as e:
                raise ModelLoadError(
                    f"could not load model {name}: {type(e).__name__}: {e}"
                ) from e
        return self._cache[name]

    def _stream(self, path):
        # detect_language and transcribe both ask; resolve (and log) once per file.
        if self._resolved[0] != path:
            self._resolved = (path, audio.resolve_stream(path, self.cfg.audio_stream))
        return self._resolved[1]

    def detect_language(self, path, duration):
        stream = self._stream(path)
        try:
            sample = audio.language_sample(path, duration, stream=stream)
        except Exception as e:
            # Bounded on purpose. Handing the whole file to transcribe() costs
            # minutes on a long scene, because faster-whisper computes the
            # full log-mel before yielding anything.
            log.info("  language sampling failed (%s); using the first %.0fs",
                     e, audio.FALLBACK_SECONDS)
            sample = audio.decode_window(path, 0.0, audio.FALLBACK_SECONDS, stream)
        _, info = self.get().transcribe(sample, language=None, vad_filter=True,
                                        beam_size=1)
        return info.language, info.language_probability

    def transcribe(self, path, language, task="transcribe", model=None, on_progress=None,
                   hotwords=""):
        stream = self._stream(path)
        # A non-default stream is decoded into memory: faster-whisper only
        # decodes the first audio stream of a path itself.
        source = audio.decode_all(path, stream) if stream else str(path)
        extra = {"word_timestamps": True} if self.cfg.word_timestamps else {}
        if hotwords:
            extra["hotwords"] = hotwords
        segments, info = self.get(model).transcribe(
            source,
            language=language,
            task=task,
            beam_size=self.cfg.beam_size,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 300},
            condition_on_previous_text=False,   # stops repetition death-spirals
            no_speech_threshold=0.6,
            temperature=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
            **extra,
        )
        return (clean(segments, on_progress=on_progress,
                      words=self.cfg.word_timestamps, hotwords=hotwords,
                      junk=self._junk), info)
