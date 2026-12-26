"""scripts/retime.py: old files get today's timing, and nothing else changes."""
import importlib.util
from itertools import pairwise
from pathlib import Path

import pytest

from scriptorium import subtitles

spec = importlib.util.spec_from_file_location(
    "retime", Path(__file__).resolve().parent.parent / "scripts" / "retime.py")
retime = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retime)

MARK = "[scriptorium] machine-generated subtitles · m · English · 2026-08-01"
LONG = ("This is the first sentence of a rather long block of text. "
        "Here is a second sentence that follows it. And a third one closes the block.")


def words(content):
    return " ".join(t for _, _, t in subtitles.parse(content)).split()


def srt(*cues):
    return subtitles.render_srt([*cues, (900.0, 903.0, MARK)])


def test_a_stretched_line_ends_after_its_reading_time():
    old = srt((10.0, 250.0, "Here we go."), (250.0, 251.0, "Yes."))
    new, shortened, split = retime.retime(old)
    assert (shortened, split) == (1, 0)
    assert new == old.replace("00:04:10,000\nHere", "00:00:11,733\nHere")


def test_a_long_block_is_split_and_the_file_renumbered():
    old = srt((10.0, 100.0, LONG), (100.0, 101.0, "Yes."))
    new, _, split = retime.retime(old)
    cues = subtitles.parse(new)
    assert split == 1 and len(cues) > 3
    assert words(new) == words(old)
    assert new == subtitles.render_srt(cues)          # numbers 1..n, same layout
    assert all(a[1] <= b[0] for a, b in pairwise(cues))
    assert cues[0][0] == 10.0 and cues[-2][2] == "Yes."


def test_a_word_is_never_cut():
    old = srt((10.0, 100.0, "dum-" * 40 + "dum"))
    new, shortened, split = retime.retime(old)
    assert (shortened, split) == (1, 0) and words(new) == words(old)


def test_running_it_again_changes_nothing():
    once, *_ = retime.retime(srt((10.0, 100.0, LONG), (100.0, 160.0, "Yes.")))
    assert retime.retime(once) == (once, 0, 0)


def test_vtt_keeps_its_header_note_and_settings():
    old = ("WEBVTT\r\n\r\nNOTE\r\n{\"tool\": 1}\r\n\r\n01:02.000 --> 04:02.000 align:start\r\n"
           f"Hello.\r\n\r\n05:00.000 --> 05:03.000\r\n{MARK}\r\n")
    new, shortened, _ = retime.retime(old)
    assert shortened == 1
    assert new == old.replace("04:02.000", "01:03.400")


def test_only_our_files_are_written_and_the_original_is_kept(tmp_path):
    lib, bak = tmp_path / "lib", tmp_path / "bak"
    lib.mkdir()
    ours, theirs = lib / "a.en.srt", lib / "b.en.srt"
    old = srt((10.0, 250.0, "Here we go."))
    ours.write_text(old, encoding="utf-8")
    theirs.write_text(old.replace("[scriptorium]", ""), encoding="utf-8")
    assert retime.main([str(lib)]) == 0
    assert ours.read_text(encoding="utf-8") == old      # a dry run writes nothing
    assert retime.main([str(lib), "--write", "--backup", str(bak)]) == 0
    assert ours.read_text(encoding="utf-8") != old
    assert theirs.read_text(encoding="utf-8") == old.replace("[scriptorium]", "")
    assert (bak / "lib" / "a.en.srt").read_text(encoding="utf-8") == old
    assert not list(lib.glob(".*"))


def test_writing_needs_a_backup_outside_the_library(tmp_path):
    for extra in ([], ["--backup", str(tmp_path / "x")]):
        with pytest.raises(SystemExit):
            retime.main([str(tmp_path), "--write", *extra])
