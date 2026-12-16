"""LLM translation (Ollama or an OpenAI-compatible server), used when Whisper cannot reach the target language.

Takes and returns plain cue tuples; timings are never altered.
"""

import http.client
import json
import logging
import re
import urllib.error
import urllib.request

from .langs import name_of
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


class Ollama:
    def __init__(self, cfg):
        self.cfg = cfg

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
            return OPENER.open(self._request(url, body), timeout=timeout)
        except Exception as e:
            key = self.cfg.api_key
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
        batch_size = self.cfg.batch
        out = []

        for i in range(0, len(cues), batch_size):
            batch = cues[i:i + batch_size]
            texts = [c[2].replace("\n", " ").strip() for c in batch]
            if mode == "json":
                lines = self._batch_json(texts, src, dst, src_name, dst_name, i)
            else:
                lines = self._batch_lines(texts, src, dst, src_name, dst_name, i)
            for (start, end, _), text in zip(batch, lines):
                out.append((start, end, text or ""))
            done = min(i + batch_size, len(cues))
            if on_progress is not None:
                on_progress(done, len(cues))
            log.info("  translated %d/%d lines", done, len(cues))
        return out

    def _batch_json(self, texts, src, dst, src_name, dst_name, offset):
        prompt = (
            f"Translate these {src_name} subtitle lines into {dst_name}.\n"
            f"They are consecutive lines of one conversation — use that context.\n"
            f"Keep each translation about the same length so it fits on screen.\n"
            f"Return ONLY a JSON object with the same keys and translated values.\n\n"
            + json.dumps({str(n): t for n, t in enumerate(texts)}, ensure_ascii=False)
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
                out.append(self._single(t, src, dst, src_name, dst_name, offset + n))
        return out

    def _batch_lines(self, texts, src, dst, src_name, dst_name, offset):
        prompt = (
            f"You are a professional {src_name} ({src}) to {dst_name} ({dst}) "
            f"translator. Translate each numbered line below. Produce only the "
            f"{dst_name} translation, one per line, numbered identically, "
            f"with no commentary.\n\n"
            + "\n".join(f"{n + 1}. {t}" for n, t in enumerate(texts))
        )
        lines = self._numbered(strip_think(self.chat(prompt)), len(texts))
        if lines is not None:
            return lines

        # Alignment is lost, which would shift every later subtitle. Redo the
        # batch one line at a time instead.
        log.info("  batch at %d: reply is not lines 1-%d, falling back to per-line",
                 offset, len(texts))
        return [self._single(t, src, dst, src_name, dst_name, offset + n)
                for n, t in enumerate(texts)]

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

    def _single(self, text, src, dst, src_name, dst_name, at):
        prompt = (
            f"You are a professional {src_name} ({src}) to {dst_name} "
            f"({dst}) translator. Produce only the {dst_name} "
            f"translation, without commentary.\n\n{text}"
        )
        try:
            reply = strip_think(self.chat(prompt))
        except Exception as e:
            raise TranslateError(f"line at cue {at}: {e}") from e
        lines = [ln.strip() for ln in reply.splitlines() if ln.strip()]
        # "Here is the translation:" is not the translation.
        if len(lines) > 1 and lines[0].endswith((":", "：")):
            lines = lines[1:]
        if not lines:
            raise TranslateError(f"line at cue {at}: empty reply")
        return lines[0]
