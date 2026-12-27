"""scripts/retime.py: old files get today's timing, and nothing else changes."""
import importlib.util
import sys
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
    # Nor may the library be inside it: a copy could land on the original.
    lib = tmp_path / "lib"
    lib.mkdir()
    with pytest.raises(SystemExit):
        retime.main([str(lib), "--write", "--backup", str(tmp_path)])


def _library(folder, text="Here we go."):
    folder.mkdir(parents=True)
    f = folder / "a.en.srt"
    f.write_text(srt((10.0, 250.0, text)), encoding="utf-8")
    return f, f.read_bytes()


def _backups(bak):
    return sorted(p.read_bytes() for p in bak.rglob("*") if p.is_file())


def test_two_folders_of_one_name_keep_both_originals(tmp_path):
    (a, old_a), (b, old_b) = (_library(tmp_path / "1" / "media"),
                              _library(tmp_path / "2" / "media", "Off we go."))
    bak = tmp_path / "bak"
    args = ["--write", "--backup", str(bak)]
    assert retime.main([str(a.parent), str(b.parent), *args]) == 0
    assert _backups(bak) == sorted([old_a, old_b])
    # One made again since is kept as well, and one already kept is not twice.
    a.write_bytes(old_a.replace(b"Here", b"Then"))
    b.write_bytes(old_b)
    assert retime.main([str(a.parent), str(b.parent), *args]) == 0
    assert _backups(bak) == sorted([old_a, old_b, old_a.replace(b"Here", b"Then")])


def test_a_cut_short_copy_does_not_pass_for_a_backup(tmp_path):
    f, old = _library(tmp_path / "lib")
    keep = tmp_path / "bak" / "lib" / "a.en.srt"
    keep.parent.mkdir(parents=True)
    keep.write_bytes(old[:20])
    assert retime.main([str(f.parent), "--write", "--backup", str(tmp_path / "bak")]) == 0
    assert old in _backups(tmp_path / "bak")


def test_a_failed_copy_leaves_the_original(tmp_path, monkeypatch):
    f, old = _library(tmp_path / "lib")

    def full(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(retime.os, "fsync", full)
    assert retime.main([str(f.parent), "--write", "--backup", str(tmp_path / "bak")]) == 1
    assert f.read_bytes() == old and _backups(tmp_path / "bak") == []


def test_a_mistyped_path_is_an_error(tmp_path):
    with pytest.raises(SystemExit):
        retime.main([str(tmp_path / "nope")])


def test_a_byte_order_mark_does_not_restart_the_numbers():
    new, _, split = retime.retime("\ufeff" + srt((10.0, 100.0, LONG), (100.0, 101.0, "Yes.")))
    assert split == 1 and new.startswith("\ufeff1\n")
    assert new[1:] == subtitles.render_srt(subtitles.parse(new))


def test_a_split_across_the_hour_gains_the_hours():
    old = f"WEBVTT\n\n59:58.000 --> 63:00.000\n{LONG}\n\n64:00.000 --> 64:03.000\n{MARK}\n"
    old = old.replace("63:00", "01:03:00").replace("64:0", "01:04:0")
    cues = subtitles.parse(retime.retime(old)[0])
    assert [c[0] for c in cues] == sorted(c[0] for c in cues) and cues[1][0] >= 3600


def test_cues_without_a_blank_line_between_them_stay_apart():
    old = ("1\n00:00:10,000 --> 00:04:10,000\nHere we go.\n"
           "2\n00:04:10,000 --> 00:04:11,000\nYes.\n\n"
           f"3\n00:15:00,000 --> 00:15:03,000\n{MARK}\n\n")
    assert retime.retime(old)[0] == old.replace("00:04:10,000\nHere", "00:00:11,733\nHere")


@pytest.mark.skipif(sys.platform in ("win32", "darwin"), reason="file names are text there")
def test_the_list_takes_any_file_name(tmp_path):
    import os
    f, _ = _library(tmp_path / "lib")
    f.rename(os.fsdecode(os.fsencode(f.parent) + b"/\xff.en.srt"))
    assert retime.main([str(f.parent), "--list", str(tmp_path / "l.txt")]) == 0
    assert b"\xff" in (tmp_path / "l.txt").read_bytes()
