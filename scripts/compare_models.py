"""Compare translation models the way docs/translation-models.md does.

    python scripts/compare_models.py --lang pl,de gemma4:e4b translategemma:4b

Asks each model for the same subtitle lines through Scriptorium's own translator,
into English and out of it, scores them against human translations, and writes a
report to paste into an issue. Needs Python 3.12, a checkout, and the models already
in Ollama (`ollama pull`); nothing to install. The human translations come from
Tatoeba, through OPUS, and are downloaded once (1 to 10 MB per language).
"""

import argparse
import collections
import io
import json
import logging
import platform
import random
import re
import string
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scriptorium.config import TRANSLATE_MODES, OllamaCfg
from scriptorium.langs import name_of
from scriptorium.translate import Ollama, resolve_mode

CORPUS = "https://object.pouta.csc.fi/OPUS-Tatoeba/v2023-04-12/moses/{}.txt.zip"
LINES = 40
# Written for this, so no model has seen a translation of it: slang, unfinished
# sentences, and "you" and "I" whose form many languages must guess.
DIALOGUE = """\
Hey, you made it.
Yeah, the traffic was killing me.
Sit down, make yourself comfortable.
You look amazing tonight.
Stop it, you're making me blush.
I mean it. I've been thinking about you all day.
Is that so?
Come here and I'll show you.
Easy, tiger. We've got all night.
Can I get you something to drink?
Just water. I'm driving.
You're not driving anywhere tonight.
Bossy. I like that.
So, how do you two know each other?
We go way back.
She used to babysit my little brother.
No way! You never told me that.
Give me a hand with this zipper, will you?
Hold still. It's stuck.
There you go.
God, your hands are freezing.
Sorry. Want me to stop?
Don't you dare.
Turn off the light, would you?""".splitlines()


def human_pairs(lang, cache):
    """[(English, other)]: the same lines on every computer."""
    pair = "-".join(sorted(("en", lang)))
    file = cache / f"tatoeba-{pair}.zip"
    if not file.exists():
        print(f"downloading {pair}...", flush=True)
        with urllib.request.urlopen(CORPUS.format(pair), timeout=120) as r:
            data = r.read()
        zipfile.ZipFile(io.BytesIO(data)).testzip()     # A cut-off one raises.
        file.write_bytes(data)
    with zipfile.ZipFile(file) as z:
        def read(code):
            name = next(n for n in z.namelist() if n.endswith(f".{code}"))
            return z.read(name).decode("utf-8").splitlines()
        # Chosen by the English side: not every language puts spaces between words.
        rows = [(en, other) for en, other in zip(read("en"), read(lang), strict=True)
                if 5 <= len(en.split()) <= 14
                and re.search(r"\b(I|you|you're|he|she|we|me)\b", en, re.IGNORECASE)]
    random.Random(7).shuffle(rows)
    seen, out = set(), []
    for en, other in rows:
        if en not in seen and other not in seen:
            seen |= {en, other}
            out.append((en, other))
        if len(out) == LINES:
            break
    return out


def _words(line):
    out = []
    for w in line.split():
        if len(w) > 1 and w[-1] in string.punctuation:
            out += [w[:-1], w[-1]]
        elif len(w) > 1 and w[0] in string.punctuation:
            out += [w[0], w[1:]]
        else:
            out.append(w)
    return out


def _ngrams(seq, n):
    return collections.Counter(tuple(seq[i:i + n]) for i in range(len(seq) - n + 1))


def chrf(got, want, words=True):
    """chrF++ from 0 to 100, as sacrebleu computes it: how much of the letters'
    order, and of pairs of words, a translation shares with the human one."""
    kinds = [(lambda s: "".join(s.split()), n) for n in range(1, 7)]
    if words:
        kinds += [(_words, n) for n in (1, 2)]
    precision = recall = used = 0
    for split, n in kinds:
        same = ours = theirs = 0
        for g, w in zip(got, want, strict=True):
            a, b = _ngrams(split(g), n), _ngrams(split(w), n)
            same += sum((a & b).values())
            ours += sum(a.values())
            theirs += sum(b.values())
        if ours and theirs:
            precision += same / ours
            recall += same / theirs
            used += 1
    if not used or not precision + recall:
        return 0.0
    p, r = precision / used, recall / used
    return 100 * 5 * p * r / (4 * p + r)


class Counter(logging.Handler):
    """How often a reply could not be used and lines were asked for again."""

    count = 0

    def emit(self, record):
        text = record.getMessage()
        self.count += "falling back" in text or "retrying" in text


def ask(url, path, body=None):
    data = json.dumps(body).encode() if body else None
    try:
        with urllib.request.urlopen(urllib.request.Request(url + path, data), timeout=30) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return {}


def run(llm, again, lines, src, dst):
    again.count, start = 0, time.monotonic()
    cues = [(i, i + 1, text) for i, text in enumerate(lines)]
    try:
        out = [text for _, _, text in llm.translate(cues, src, dst)]
    except Exception as e:
        return {"error": str(e)[:200]}
    return {"lines": out, "seconds": round(time.monotonic() - start, 1),
            "again": again.count}


def compare(args, again):
    cache = Path(args.cache)
    cache.mkdir(parents=True, exist_ok=True)
    pairs = {lang: human_pairs(lang, cache) for lang in args.lang}
    own = (Path(args.lines).read_text(encoding="utf-8").splitlines() if args.lines else [])
    sizes = {m.get("name"): round(m.get("size", 0) / 1e9, 1)
             for m in ask(args.url.rstrip("/"), "/api/tags").get("models") or []}
    for wanted in args.model:
        model, _, mode = wanted.partition("=")
        cfg = OllamaCfg(url=args.url.rstrip("/"), model=model, mode=mode or "auto",
                        api=args.api)
        llm = Ollama(cfg)
        print(f"{model} ({resolve_mode(cfg)} mode)", flush=True)
        try:
            llm.chat("Say ok.")         # Loading it is not translating.
        except Exception as e:
            print(f"  skipped: {e}", flush=True)
            continue
        loaded = ask(cfg.url, "/api/ps").get("models") or [{}]
        details = ask(cfg.url, "/api/show", {"model": model}).get("details") or {}
        result = {"model": model, "mode": resolve_mode(cfg),
                  "size_gb": sizes.get(model),
                  "on_gpu": round(loaded[0].get("size_vram", 0)
                                  / max(loaded[0].get("size", 0), 1), 2),
                  "quantization": details.get("quantization_level"), "tests": {}}
        for lang, rows in pairs.items():
            english, other = map(list, zip(*rows, strict=True))
            for name, src, dst, lines, want in (
                    (f"en-{lang}", "en", lang, english, other),
                    (f"{lang}-en", lang, "en", other, english),
                    (f"dialogue-{lang}", "en", lang, DIALOGUE, None),
                    (f"own-{lang}", "en", lang, own, None)):
                if not lines:
                    continue
                r = run(llm, again, lines, src, dst)
                if want and "lines" in r:
                    r["score"] = round(chrf(r["lines"], want, words=dst not in (
                        "ja", "zh", "th", "yue", "lo", "km", "my")), 1)
                result["tests"][name] = r
                print(f"  {name}: " + ", ".join(
                    f"{k} {v}" for k, v in r.items() if k != "lines"), flush=True)
        yield result


def report(results, args):
    langs = args.lang
    ways = [w for lang in langs for w in (f"en-{lang}", f"{lang}-en")]
    out = ["| Model | Mode | " + " | ".join(w.replace("-", " → ") for w in ways)
           + " | Lines a minute | Asked again | Size |",
           "|---|---|" + "---|" * (len(ways) + 3)]
    for r in results:
        t = r["tests"]
        good = [x for x in t.values() if "lines" in x]
        seconds = sum(x["seconds"] for x in good)
        speed = round(60 * sum(len(x["lines"]) for x in good) / seconds) if seconds else "-"
        out.append(f"| `{r['model']}` | {r['mode']} | "
                   + " | ".join(str(t[w].get("score", "failed")) for w in ways)
                   + f" | {speed} | {sum(x['again'] for x in good)} | "
                   + (f"{r['size_gb']} GB" if r["size_gb"] else "?") + " |")
    version = ask(args.url.rstrip("/"), "/api/version").get("version")
    out.append(f"\n{LINES} lines each way, chrF++ (higher is closer to the human "
               f"translation). Compare only within a column.")
    if results:
        out.append(f"Ollama {version or '?'}; {platform.system()} {platform.machine()}; "
                   f"on the graphics card: {', '.join(f'{r['on_gpu']:.0%}' for r in results)}.")
    for lang in langs:
        shown = [r for r in results if "lines" in r["tests"].get(f"dialogue-{lang}", {})]
        if not shown:
            continue
        out += ["", f"### Dialogue in {name_of(lang)}", "",
                "| English | " + " | ".join(f"`{r['model']}`" for r in shown) + " |",
                "|---|" + "---|" * len(shown)]
        for i, line in enumerate(DIALOGUE):
            cells = [r["tests"][f"dialogue-{lang}"]["lines"][i] for r in shown]
            out.append("| " + " | ".join(
                c.replace("|", "\\|").replace("\n", " ") for c in (line, *cells)) + " |")
    return "\n".join(out) + "\n"


def main():
    p = argparse.ArgumentParser(description="Compare translation models on the same "
                                            "subtitle lines.")
    p.add_argument("model", nargs="+",
                   help="as `ollama list` names it; model=json or model=lines sets "
                        "TRANSLATE_MODE for it")
    p.add_argument("--lang", required=True, type=lambda s: s.lower().split(","),
                   help="languages besides English, such as pl,de")
    p.add_argument("--url", default="http://localhost:11434", help="Ollama's address")
    p.add_argument("--api", default="ollama", choices=("ollama", "openai"))
    p.add_argument("--lines", metavar="FILE", help="also translate your own English "
                                                   "lines; only the .json shows them")
    p.add_argument("--out", default="translation-comparison",
                   help="name of the reports, .md and .json")
    p.add_argument("--cache", default=str(Path(tempfile.gettempdir()) / "scriptorium-compare"))
    args = p.parse_args()
    for m in args.model:
        if m.partition("=")[2] not in ("", *TRANSLATE_MODES):
            p.error(f"{m}: the mode must be one of {', '.join(TRANSLATE_MODES)}")
    sys.stdout.reconfigure(errors="backslashreplace")
    again = Counter()
    logging.getLogger().addHandler(again)
    logging.getLogger().setLevel(logging.INFO)
    results = []
    for result in compare(args, again):
        results.append(result)
        # After each, so stopping early keeps what is done.
        Path(args.out + ".json").write_text(
            json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
        Path(args.out + ".md").write_text(report(results, args), encoding="utf-8")
    if not results:
        sys.exit("no model could be tested")
    print(f"\n{report(results, args)}\nwritten to {args.out}.md and {args.out}.json")


if __name__ == "__main__":
    main()
