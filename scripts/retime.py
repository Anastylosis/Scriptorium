#!/usr/bin/env python3
"""Tidy the timing of subtitles an early Scriptorium made.

Early versions could leave a line up until the next one began, and wrote long
sentences as one block. This applies the current rules to files already
written: end times move earlier and long blocks are split. No word changes, and
files without our marker are left alone. Not for files made with
WORD_TIMESTAMPS=1: their end times are already real, and this would shorten
them to the time it takes to read them.

    python3 scripts/retime.py /media                      # says what it would do
    python3 scripts/retime.py /media --backup DIR --write

It needs what Scriptorium needs; the image has it all.
"""
import argparse
import hashlib
import itertools
import os
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scriptorium import asr, subtitles

TIME = r"(?:\d+:)?\d{1,2}:\d{2}[,.]\d{3}"
CUE = re.compile(
    rf"^(?P<number>\d+[ \t]*\r?\n)?(?P<head>[ \t]*(?P<start>{TIME})[ \t]*-->[ \t]*)(?P<end>{TIME})"
    rf"(?P<rest>[^\r\n]*\r?\n)(?P<text>(?:"
    # A line of text, not the next cue in a file without blank lines.
    rf"(?!(?:\d+[ \t]*\r?\n)?[ \t]*{TIME}[ \t]*-->)"
    r"[^\r\n]*\S[^\r\n]*(?:\r?\n|\Z))*)", re.MULTILINE)
NUMBER = re.compile(rf"^\d+(?=[ \t]*\r?\n[ \t]*{TIME}[ \t]*-->)", re.MULTILINE)
MARKERS = ("[scriptorium]", "[stash-subs]")
SLACK = 0.05


def seconds(stamp):
    total = 0.0
    for part in stamp.replace(",", ".").split(":"):
        total = total * 60 + float(part)
    return total


def stamp(value, like):
    """`value` written the way `like` is: same separator, hours only if it had
    them or they are needed."""
    text = subtitles.ts(value, "," if "," in like else ".")
    return (text if like.count(":") == 2 or value >= 3600
            else text.split(":", 1)[1])


def retime(content):
    """(new content, lines shortened, blocks split)."""
    bom = "\ufeff" if content.startswith("\ufeff") else ""
    content = content.removeprefix(bom)
    shortened = split = 0

    def fix(m):
        nonlocal shortened, split
        text = " ".join(m["text"].split())
        if not text or any(marker in text for marker in MARKERS):
            return m[0]
        start, end = seconds(m["start"]), seconds(m["end"])
        parts = [(start, end, text)]
        if asr._cols(text) > asr.MAX_CUE_CHARS and "<" not in text:
            pieces = asr._split_segment(start, end, text)
            # Never through a word: only at spaces, or in a script without them.
            if asr.CJK.search(text) or " ".join(t for *_, t in pieces) == text:
                parts = pieces
        out = []
        for a, b, t in parts:
            # One left whole for want of room gets the time it takes to read.
            whole = asr._cols(t) > asr.MAX_CUE_CHARS
            latest = a + (asr._reading_seconds(t) if whole else asr._reading_limit(t))
            out.append((a, latest if b > latest + SLACK else b, t))
        if len(out) == 1:
            if out[0][1] == end:
                return m[0]
            shortened += 1
            return (m["number"] or "") + m["head"] + stamp(out[0][1], m["end"]) + m["rest"] + m["text"]
        split += 1
        nl = "\r\n" if m["rest"].endswith("\r\n") else "\n"
        number = f"0{nl}" if m["number"] else ""
        return number + (nl + number).join(
            f"{stamp(a, m['start'])} --> {stamp(b, m['end'])}{m['rest']}{t}{nl}" for a, b, t in out)

    new = CUE.sub(fix, content)
    if split:
        count = itertools.count(1)
        new = NUMBER.sub(lambda _: str(next(count)), new)
    return bom + new, shortened, split


def candidates(roots):
    for root in roots:
        if root.is_file():
            yield root, root.parent
            continue
        for folder, dirs, names in os.walk(root):
            dirs.sort()
            for name in sorted(names):
                if name.lower().endswith((".srt", ".vtt")):
                    yield Path(folder, name), root


def beside(path):
    """A temporary name next to `path`, whatever length its own is."""
    return path.with_name(
        "." + hashlib.sha1(os.fsencode(path.name)).hexdigest() + ".retime")


def back_up(path, data, keep):
    """Make sure `data`, the content of `path`, is under `keep`, or under a
    numbered name if that holds something else. A copy cut short by a full
    disk never gets the final name."""
    keep.parent.mkdir(parents=True, exist_ok=True)
    for n in itertools.count():
        spot = keep.with_name(f"{keep.name}.{n}") if n else keep
        if not spot.exists():
            break
        if spot.read_bytes() == data:
            return
    tmp = beside(spot)
    try:
        with open(tmp, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copystat(path, tmp)
        if tmp.read_bytes() != data:
            raise OSError(f"the copy in {keep.parent} does not match")
        os.replace(tmp, spot)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def replace(path, data):
    """Swap the file in one step, keeping its owner and mode."""
    st = path.stat()
    tmp = beside(path)
    try:
        with open(tmp, "xb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        shutil.copymode(path, tmp)
        if (tmp.stat().st_uid, tmp.stat().st_gid) != (st.st_uid, st.st_gid):
            os.chown(tmp, st.st_uid, st.st_gid)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("paths", nargs="+", type=Path)
    ap.add_argument("--write", action="store_true", help="change the files; needs --backup")
    ap.add_argument("--backup", type=Path, help="where the originals are copied first")
    ap.add_argument("--list", type=Path, help="write the changed files' paths here")
    args = ap.parse_args(argv)
    if args.write and not args.backup:
        ap.error("--write needs --backup DIR")
    missing = [str(p) for p in args.paths if not p.exists()]
    if missing:
        ap.error("no such file or folder: " + ", ".join(missing))
    if args.backup:
        # Neither inside nor around: around, a copy could land on the original.
        backup = args.backup.resolve()
        for p in (p.resolve() for p in args.paths):
            if backup.is_relative_to(p) or p.is_relative_to(backup):
                ap.error("--backup must be apart from the folders being changed")

    seen = ours = lines = blocks = failed = 0
    fixed = []
    for path, root in candidates(args.paths):
        seen += 1
        try:
            if path.is_symlink():
                continue
            raw = path.read_bytes()
            if not any(m.encode() in raw for m in MARKERS):
                continue
            ours += 1
            new, n, k = retime(raw.decode("utf-8"))
            if not n and not k:
                continue
            if args.write:
                back_up(path, raw, args.backup / root.resolve().name
                        / path.relative_to(root))
                replace(path, new.encode("utf-8"))
        except (OSError, UnicodeDecodeError) as e:
            failed += 1
            print(f"FAILED {path}: {e}", file=sys.stderr)
            continue
        lines += n
        blocks += k
        fixed.append(str(path))
    if args.list:
        args.list.write_text("".join(f + "\n" for f in fixed), encoding="utf-8",
                             errors="surrogateescape")
    print(f"{seen} subtitle file(s), {ours} made by Scriptorium; "
          f"{'fixed' if args.write else 'would fix'} {len(fixed)}: {lines} line(s) shortened, "
          f"{blocks} block(s) split; {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
