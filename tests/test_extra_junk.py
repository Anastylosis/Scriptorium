"""EXTRA_JUNK: the user's own hallucinations, dropped as whole lines."""

import types

import pytest

from scriptorium import asr, config


def kept(phrases, *texts):
    segs = [types.SimpleNamespace(start=i * 5.0, end=i * 5.0 + 2, text=t)
            for i, t in enumerate(texts)]
    return [c[2] for c in asr.clean(segs, junk=asr.junk_patterns(phrases))]


def test_only_the_whole_line_is_dropped():
    assert kept(["see you next time"], "See you, next time!",
                "See you next time, Anna") == ["See you next time, Anna"]


def test_a_star_matches_any_text():
    assert kept(["subs * by *"], "Subs made by nobody", "Subs by me",
                "He subs for me") == ["He subs for me"]


def test_text_is_not_read_as_a_pattern():
    assert kept(["a.c", "(x"], "abc", "a c", "x") == ["abc"]


def test_unspaced_scripts_work():
    assert kept(["ご視聴ありがとう*"], "ご視聴ありがとうございました。", "はい") == ["はい"]


def test_a_phrase_that_would_drop_everything_is_refused():
    with pytest.raises(config.ConfigError):
        config.from_env({"EXTRA_JUNK": "fine,*"})


def test_the_setting_reaches_the_model():
    cfg = config.from_env({"EXTRA_JUNK": "bye now, so long*"})
    assert [p.pattern for p in asr.Models(cfg.model)._junk] == [
        r"bye\ now", r"so\ long\s*.*"]
