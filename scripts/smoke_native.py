"""End-to-end check of an installed `scriptorium` command: real speech, the
tiny model, on whatever system runs it. What scripts/smoke.sh is to the image.

    python scripts/smoke_native.py speech.wav

Uses the default folders on purpose, so it writes to the user's own and
replaces their settings file. Made for CI machines; elsewhere, set HOME.
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from scriptorium import system


def run(*args, **env):
    cmd = [shutil.which("scriptorium") or "scriptorium", *map(str, args)]
    print("+", *cmd, flush=True)
    done = subprocess.run(cmd, env={**os.environ, "MODEL": "tiny", "WATCH_MIN_AGE": "0",
                                    **env}, timeout=600, check=False)
    assert done.returncode == 0, f"exit {done.returncode}"


def main():
    # A Windows log is not UTF-8.
    sys.stdout.reconfigure(errors="backslashreplace")
    speech = Path(sys.argv[1]).resolve()
    dirs = system.defaults()
    with tempfile.TemporaryDirectory() as tmp:
        media = Path(tmp).resolve() / "vidéos, 日本"
        media.mkdir()
        clip = media / "clip é 日本.wav"
        shutil.copy(speech, clip)
        ext = {"WATCH_EXTENSIONS": "wav"}

        run(media, "--lang", "en", "--once", **ext)
        srt = clip.with_suffix(".en.srt")
        text = srt.read_text(encoding="utf-8")
        print(text)
        assert re.search(r"\d\d:\d\d:\d\d,\d{3} --> ", text)
        assert "[scriptorium]" in text
        assert re.search("fox|dog|test", text, re.IGNORECASE)

        ledger = json.loads((Path(dirs.state_dir) / "ledger.json").read_text(encoding="utf-8"))
        assert str(clip) in json.dumps(ledger, ensure_ascii=False).replace("\\\\", "\\")
        assert any(Path(dirs.model_dir).iterdir())

        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\nhand made\n", encoding="utf-8")
        # The second run takes everything from the settings file.
        conf = system.settings_file()
        run("--init")
        assert conf.is_file()
        conf.write_text(f"STASH_URL=http://unused.test\nWATCH_LANGS=en\nMODEL_DIR={dirs.model_dir}\n",
                        encoding="utf-8")
        run(media, "--once", OUTPUT_FORMATS="srt,vtt", **ext)
        assert "hand made" in srt.read_text(encoding="utf-8")
    print("smoke: ok")


if __name__ == "__main__":
    main()
