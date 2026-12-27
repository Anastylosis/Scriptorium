"""LLM translation (Ollama or an OpenAI-compatible server), used when Whisper cannot reach the target language.

Takes and returns plain cue tuples; timings are never altered.
"""

import http.client
import json
import logging
import re
import urllib.error
import urllib.request

from .langs import name_of, normalize, same_language
from .opener import OPENER

log = logging.getLogger(__name__)

SPECIALIST_HINTS = ("translategemma", "translator", "opus-mt", "madlad")


class TranslateError(RuntimeError):
    pass


# Rate limiting and a request timeout say "later", unlike the rest of the 4xx.
_RETRY_CODES = frozenset({408, 429})


def is_transient(exc) -> bool:
    """True when the LLM could not be reached, as opposed to answering badly.

    The cause chain is walked because `_single` rewraps whatever the call
    raised as a TranslateError.
    """
    while exc is not None:
        if getattr(exc, "transient", False):
            return True
        # HTTPError is an OSError too; a 404 for an unpulled model is not
        # going to fix itself.
        if isinstance(exc, urllib.error.HTTPError):
            return exc.code >= 500 or exc.code in _RETRY_CODES
        # A reply cut off mid-body (IncompleteRead) is an HTTPException, not
        # an OSError.
        if isinstance(exc, OSError | http.client.HTTPException):
            return True
        exc = exc.__cause__
    return False


_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_NUMBERED = re.compile(r"^\s*(\d+)[.)]\s*(.*)$")


def strip_think(reply: str) -> str:
    """Drop a reasoning model's <think> block, which is not the translation.
    A reply cut to its closing tag (the opener sat in the template) too."""
    reply = _THINK.sub("", reply)
    reply = re.split(r"</think>", reply, flags=re.IGNORECASE)[-1]
    # An opener with no closer is a reply cut off at the token limit: what
    # follows it is reasoning, never the translation.
    return re.split(r"<think>", reply, flags=re.IGNORECASE)[0].strip()


def resolve_mode(cfg) -> str:
    """Dedicated translation models will not emit structured JSON."""
    if cfg.mode != "auto":
        return cfg.mode
    name = cfg.model.lower()
    return "lines" if any(k in name for k in SPECIALIST_HINTS) else "json"


_GLOSSARY_LINE = re.compile(r"^(?:([a-z]{2,3})\s*:\s+)?([^=]+?)\s*=\s*(.+)$",
                            re.IGNORECASE)


def read_glossary(path):
    """[(language or None, source, translation)] from a text file.

    One `source = translation` a line; `fr: source = translation` is for that
    target only. Blank lines and `#` comments are skipped."""
    out = []
    with open(path, encoding="utf-8-sig", errors="replace") as f:
        for n, line in enumerate(f, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            m = _GLOSSARY_LINE.match(line)
            if m is None:
                log.warning("%s line %d is not `source = translation`, "
                            "skipping it", path, n)
                continue
            lang, term = m.group(1), m.group(2).strip()
            if lang and normalize(lang) is None:
                lang, term = None, f"{lang}: {term}"      # "Dr: Who"
            out.append((lang and lang.lower(), term, m.group(3).strip()))
    return out


def _mentions(term, text):
    """Whether `term` is in `text` as a word. Scripts written without spaces
    have no word edges to look for."""
    edge = r"(?<!\w){}(?!\w)" if term.isascii() else "{}"
    return re.search(edge.format(re.escape(term)), text, re.IGNORECASE) is not None


class _Hints:
    """What a request carries besides the lines to translate."""

    def __init__(self, before, glossary, limit):
        self.before, self.glossary, self.limit = before, glossary, limit

    def after(self, texts, done):
        """The hints for a line redone alone, `texts` being those before it."""
        if not self.limit:
            return self
        before = [*self.before, *zip(texts, done)][-self.limit:]
        return _Hints(before, self.glossary, self.limit)

    def text(self, texts):
        parts = []
        joined = "\n".join(texts)
        terms = [(a, b) for a, b in self.glossary if _mentions(a, joined)]
        if terms:
            parts.append("Always translate these terms this way:\n"
                         + "\n".join(f"- {a} = {b}" for a, b in terms))
        if self.before:
            parts.append("The lines just before, already translated. They are "
                         "context only: do not repeat them.\n"
                         + "\n".join(f"- {a} = {b}" for a, b in self.before))
        if not parts:
            return ""
        return "\n\n".join(parts) + "\n\nTranslate only this:\n"


class Ollama:
    def __init__(self, cfg, on_health=None):
        self.cfg = cfg
        self.on_health = on_health or (lambda ok, detail="": None)

    def _openai(self):
        return self.cfg.api == "openai"

    def _openai_url(self, path):
        base = self.cfg.url.removesuffix("/v1")
        return f"{base}/v1{path}"

    def _request(self, url, body=None):
        headers = {"Content-Type": "application/json"}
        if self._openai() and self.cfg.api_key:
            headers["Authorization"] = f"Bearer {self.cfg.api_key}"
        data = json.dumps(body).encode() if body is not None else None
        return urllib.request.Request(url, data=data, headers=headers)

    def _open(self, url, body=None, timeout=1800):
        try:
            reply = OPENER.open(self._request(url, body), timeout=timeout)
            self.on_health(True)
            return reply
        except Exception as e:
            key = self.cfg.api_key
            self.on_health(False, str(e).replace(key, "***") if key else str(e))
            if key and key in str(e):
                # Not chained: the original's text carries the key. The verdict
                # travels on the replacement instead.
                err = TranslateError(str(e).replace(key, "***"))
                err.transient = is_transient(e)
                raise err from None
            raise

    def chat(self, prompt, json_format=False):
        if self._openai():
            body = {
                "model": self.cfg.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": 0.2,
                "stream": False,
            }
            if json_format:
                body["response_format"] = {"type": "json_object"}
            with self._open(self._openai_url("/chat/completions"), body) as r:
                return json.loads(r.read().decode())["choices"][0]["message"]["content"]
        body = {
            "model": self.cfg.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            # A reasoning model thinks by default, for minutes per batch. Models
            # that cannot think take this too.
            "think": False,
            "options": {"temperature": 0.2},
        }
        if json_format:
            body["format"] = "json"
        with self._open(f"{self.cfg.url}/api/chat", body) as r:
            return json.loads(r.read().decode())["message"]["content"]

    def ready(self) -> bool:
        if not self.cfg.url:
            return False
        if self._openai():
            return self._ready_openai()
        return self._ready_ollama()

    def _ready_openai(self) -> bool:
        try:
            with self._open(self._openai_url("/models"), timeout=30) as r:
                raw = r.read().decode()
        except Exception as e:
            log.info("LLM server unreachable at %s: %s", self.cfg.url, e)
            return False
        try:
            have = {m["id"] for m in json.loads(raw)["data"]}
        except Exception:
            have = None
        if have is not None and self.cfg.model not in have:
            log.warning("model %s is not in the server's model list; "
                        "continuing, many servers use whatever is loaded",
                        self.cfg.model)
        else:
            log.info("LLM server ready at %s", self.cfg.url)
        return True

    def _ready_ollama(self) -> bool:
        """Check Ollama is up and the model present, pulling it if not."""
        try:
            with self._open(f"{self.cfg.url}/api/tags", timeout=30) as r:
                have = {m["name"] for m in json.loads(r.read().decode()).get("models", [])}
        except Exception as e:
            log.info("Ollama unreachable at %s: %s", self.cfg.url, e)
            return False

        if self.cfg.model in have or f"{self.cfg.model}:latest" in have:
            log.info("Ollama ready, model %s present", self.cfg.model)
            return True
        if not self.cfg.pull:
            log.info("model %s not present and OLLAMA_PULL=0", self.cfg.model)
            return False

        log.info("pulling %s — this runs once and may take a while", self.cfg.model)
        try:
            with self._open(f"{self.cfg.url}/api/pull",
                            {"model": self.cfg.model, "stream": True}) as r:
                last = 0
                for raw in r:
                    if not raw.strip():
                        continue
                    msg = json.loads(raw.decode())
                    if msg.get("error"):
                        log.info("pull failed: %s", msg["error"])
                        return False
                    total, done = msg.get("total"), msg.get("completed")
                    if total and done:
                        pct = done / total * 100
                        if pct - last >= 10:
                            last = pct
                            log.info("  %s %.0f%%", msg.get("status", ""), pct)
        except Exception as e:
            log.info("pull failed: %s", e)
            return False
        log.info("model %s ready", self.cfg.model)
        return True

    def translate(self, cues, src, dst, on_progress=None):
        if not self.cfg.url:
            raise TranslateError("OLLAMA_URL not set — cannot translate to " + dst)
        src_name, dst_name = name_of(src), name_of(dst)
        mode = resolve_mode(self.cfg)
        glossary = self._glossary(dst)
        batch_size = self.cfg.batch
        out = []

        for i in range(0, len(cues), batch_size):
            batch = cues[i:i + batch_size]
            texts = [c[2].replace("\n", " ").strip() for c in batch]
            n = self.cfg.context
            before = [(c[2].replace("\n", " ").strip(), o[2])
                      for c, o in zip(cues[max(0, i - n):i], out[max(0, i - n):])]
            hints = _Hints(before, glossary, n)
            batch_of = self._batch_json if mode == "json" else self._batch_lines
            lines = batch_of(texts, src, dst, src_name, dst_name, i, hints)
            for (start, end, _), text in zip(batch, lines):
                out.append((start, end, text or ""))
            done = min(i + batch_size, len(cues))
            if on_progress is not None:
                on_progress(done, len(cues))
            log.info("  translated %d/%d lines", done, len(cues))
        return out

    def _glossary(self, dst):
        if not self.cfg.glossary:
            return []
        # Read each time, so an edit needs no restart.
        try:
            entries = read_glossary(self.cfg.glossary)
        except OSError as e:
            log.warning("translating without the glossary: %s", e)
            return []
        return [(term, to) for lang, term, to in entries
                if lang is None or same_language(lang, dst)]

    def _batch_json(self, texts, src, dst, src_name, dst_name, offset, hints):
        prompt = (
            f"Translate these {src_name} subtitle lines into {dst_name}.\n"
            f"They are consecutive lines of one conversation — use that context.\n"
            f"Keep each translation about the same length so it fits on screen.\n"
            f"Return ONLY a JSON object with the same keys and translated values.\n\n"
            + hints.text(texts) + json.dumps({str(n): t for n, t in enumerate(texts)}, ensure_ascii=False)
        )
        try:
            got = json.loads(strip_think(self.chat(prompt, json_format=True)))
        except json.JSONDecodeError:
            got = None
        if not isinstance(got, dict):
            log.info("  batch at %d: reply is not a JSON object, "
                     "falling back to per-line", offset)
            got = {}
        out = []
        for n, t in enumerate(texts):
            v = got.get(str(n))
            if isinstance(v, str) and v.strip():
                out.append(v.strip())
            else:
                if got:
                    log.info("  batch at %d: no usable line %d, retrying it alone",
                             offset, n)
                out.append(self._single(t, src, dst, src_name, dst_name,
                                        offset + n, hints.after(texts[:n], out)))
        return out

    def _batch_lines(self, texts, src, dst, src_name, dst_name, offset, hints):
        prompt = (
            f"You are a professional {src_name} ({src}) to {dst_name} ({dst}) "
            f"translator. Translate each numbered line below. Produce only the "
            f"{dst_name} translation, one per line, numbered identically, "
            f"with no commentary.\n\n"
            + hints.text(texts) + "\n".join(f"{n + 1}. {t}" for n, t in enumerate(texts))
        )
        lines = self._numbered(strip_think(self.chat(prompt)), len(texts))
        if lines is not None:
            return lines

        # Alignment is lost, which would shift every later subtitle. Redo the
        # batch one line at a time instead.
        log.info("  batch at %d: reply is not lines 1-%d, falling back to per-line",
                 offset, len(texts))
        out = []
        for n, t in enumerate(texts):
            out.append(self._single(t, src, dst, src_name, dst_name, offset + n,
                                    hints.after(texts[:n], out)))
        return out

    @staticmethod
    def _numbered(reply, n):
        """The n translations if the reply numbers them 1..n in order, else None.

        A count alone is not alignment: a preamble line plus two lines the
        model merged also makes n. Unnumbered text before the first number is
        a preamble and is ignored; anywhere after it, it is a wrapped or
        merged line we cannot place.
        """
        out = []
        for raw in reply.splitlines():
            raw = raw.strip()
            if not raw:
                continue
            m = _NUMBERED.match(raw)
            if m is None:
                if out:
                    return None
                continue
            if int(m.group(1)) != len(out) + 1 or not m.group(2).strip():
                return None
            out.append(m.group(2).strip())
        return out if len(out) == n else None

    def _single(self, text, src, dst, src_name, dst_name, at, hints=None):
        def ask(extra):
            prompt = (
                f"You are a professional {src_name} ({src}) to {dst_name} "
                f"({dst}) translator. Produce only the {dst_name} "
                f"translation, without commentary.\n\n{extra}{text}"
            )
            try:
                reply = strip_think(self.chat(prompt))
            except Exception as e:
                raise TranslateError(f"line at cue {at}: {e}") from e
            # Paragraphs: what follows a blank line is commentary, while the
            # lines of one are a translation the model wrapped, such as two
            # speakers.
            paras = [[]]
            for ln in reply.splitlines():
                if ln.strip():
                    paras[-1].append(ln.strip())
                elif paras[-1]:
                    paras.append([])
            paras = [p for p in paras if p]
            # "Here is the translation:" is not the translation.
            if sum(map(len, paras)) > 1 and paras[0][0].endswith((":", "：")):
                paras[0].pop(0)
                paras = [p for p in paras if p]
            return paras

        extra = hints.text([text]) if hints else ""
        paras = ask(extra)
        if extra and [len(p) for p in paras] != [1]:
            # Translated the context as well, and nothing says which line is
            # ours: ask for this one bare.
            paras = ask("")
        if not paras:
            raise TranslateError(f"line at cue {at}: empty reply")
        return "\n".join(paras[0])
