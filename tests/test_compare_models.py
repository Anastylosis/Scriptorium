"""scripts/compare_models.py: other people's numbers must mean the same as ours."""

import argparse
import importlib.util
import zipfile
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "compare_models", Path(__file__).parent.parent / "scripts" / "compare_models.py")
tool = importlib.util.module_from_spec(spec)
spec.loader.exec_module(tool)


@pytest.mark.parametrize("got,want,words,score", [
    # From sacrebleu 2.6.0, corpus_chrf with word_order 2 and 0.
    (["Turn off the light, please.", "I know him."],
     ["Switch off the light, please.", "I've known him for years."], True, 51.7),
    (["彼は寒さに慣れた。"], ["彼は寒い気候にすぐ慣れた。"], False, 25.1),
    (["same words here"], ["same words here"], True, 100.0),
    (["abc"], ["xyz"], True, 0.0),
    ([""], ["xyz"], True, 0.0),
])
def test_the_score_is_sacrebleus(got, want, words, score):
    assert round(tool.chrf(got, want, words), 1) == score


def test_everybody_gets_the_same_lines(tmp_path):
    english = [f"I think number {n} is the right one." for n in range(200)] + ["Too short."]
    with zipfile.ZipFile(tmp_path / "tatoeba-en-pl.zip", "w") as z:
        z.writestr("Tatoeba.en-pl.en", "\n".join(english))
        z.writestr("Tatoeba.en-pl.pl", "\n".join(f"zdanie {n}" for n in range(201)))
    rows = tool.human_pairs("pl", tmp_path)
    assert len(rows) == 40 and rows == tool.human_pairs("pl", tmp_path)
    # A different choice would make new results incomparable with the page's.
    assert [o for _, o in rows[:3]] == ["zdanie 28", "zdanie 4", "zdanie 41"]


def result(model, **tests):
    return {"model": model, "mode": "json", "size_gb": 3.3, "on_gpu": 0, "tests": tests}


def test_the_report_shows_failures_and_not_your_own_lines(monkeypatch):
    monkeypatch.setattr(tool, "ask", lambda *a: {})
    good = {"lines": ["a|b"] * 24, "seconds": 60.0, "again": 1}
    text = tool.report(
        [result("m", **{"en-pl": good | {"score": 61.2}, "pl-en": {"error": "refused"},
                        "dialogue-pl": good, "own-pl": good | {"lines": ["private"]}})],
        argparse.Namespace(lang=["pl"], url="http://llm.test"))
    assert "| `m` | json | 61.2 | failed | 16 |" in text
    assert "a\\|b" in text and "Dialogue in Polish" in text and "private" not in text
