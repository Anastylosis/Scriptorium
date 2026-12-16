from itertools import pairwise
from types import SimpleNamespace

import pytest

from scriptorium import asr as s


def seg(start, end, text, no_speech_prob=0.0, compression_ratio=1.0):
    return SimpleNamespace(
        start=start, end=end, text=text,
        no_speech_prob=no_speech_prob, compression_ratio=compression_ratio,
    )


def texts(cues):
    return [c[2] for c in cues]


def test_keeps_ordinary_speech():
    out = s.clean([seg(0, 1, "hello"), seg(1, 2, "there")])
    assert texts(out) == ["hello", "there"]


def test_strips_whitespace_and_drops_empty():
    out = s.clean([seg(0, 1, "  padded  "), seg(1, 2, "   "), seg(2, 3, "")])
    assert texts(out) == ["padded"]


def test_drops_high_no_speech_probability():
    out = s.clean([seg(0, 1, "kept", no_speech_prob=0.85),
                   seg(1, 2, "dropped", no_speech_prob=0.86)])
    assert texts(out) == ["kept"]


def test_drops_absurd_compression_ratio():
    out = s.clean([seg(0, 1, "kept", compression_ratio=2.6),
                   seg(1, 2, "dropped", compression_ratio=2.61)])
    assert texts(out) == ["kept"]


def test_drops_known_junk_phrases():
    junk = [
        "Subtitles by the Amara.org community",
        "Subs by someone",
        "Thanks for watching!",
        "Thank you for watching",
        "Please subscribe",
        "www.example.com",
        "http://example.com",
        "[Music]",
        "Subtítulos por alguien",
        "¡Gracias por ver!",
    ]
    out = s.clean([seg(i, i + 1, t) for i, t in enumerate(junk)])
    assert out == [], f"survived the junk filter: {texts(out)}"


def test_junk_filter_is_anchored_and_does_not_eat_real_dialogue():
    keep = ["I was thanking her for watching the kids",
            "The music stopped"]
    out = s.clean([seg(i, i + 1, t) for i, t in enumerate(keep)])
    assert texts(out) == keep


def test_repeat_loop_is_truncated():
    # Same line four times running is a decoder loop; two survive.
    out = s.clean([seg(i, i + 1, "over and over") for i in range(4)])
    assert len(out) == 2


def test_repeat_counter_resets_on_a_different_line():
    out = s.clean([seg(0, 1, "a"), seg(1, 2, "a"), seg(2, 3, "b"),
                   seg(3, 4, "a"), seg(4, 5, "a")])
    assert texts(out) == ["a", "a", "b", "a", "a"]


def test_repeat_detection_ignores_punctuation_and_case():
    out = s.clean([seg(0, 1, "Stop!"), seg(1, 2, "stop"),
                   seg(2, 3, "STOP..."), seg(3, 4, "stop?")])
    assert len(out) == 2


def test_timings_are_preserved():
    out = s.clean([seg(1.25, 3.5, "a fair few words here")])
    assert out == [(1.25, 3.5, "a fair few words here")]


def test_progress_is_reported_for_dropped_segments_too():
    # The progress bar must not stall through a long run of filtered junk.
    seen = []
    s.clean([seg(0, 1, "Thanks for watching"), seg(1, 2, "real line")],
            on_progress=seen.append)
    assert seen == [1, 2]


def test_accepts_a_generator_and_reports_progress_as_it_goes():
    # faster-whisper yields segments lazily and clean() is what turns that
    # into the progress bar, so it must take an iterator, not a sequence,
    # and emit progress interleaved with consumption rather than at the end.
    events = []

    def stream():
        for i in range(3):
            events.append(("yield", i))
            yield seg(i, i + 1, f"line {i}")

    result = s.clean(stream(), on_progress=lambda p: events.append(("progress", p)))
    assert len(result) == 3
    assert events == [
        ("yield", 0), ("progress", 1),
        ("yield", 1), ("progress", 2),
        ("yield", 2), ("progress", 3),
    ]


def test_a_cue_may_not_hold_the_screen_past_the_ceiling():
    # The VAD timestamp-restore artefact: two words restored to the far side
    # of a removed silence, holding the screen for nine minutes.
    out = s.clean([seg(30.0, 570.0, "Daddy.")])
    assert out == [(30.0, 30.0 + s._reading_limit("Daddy."), "Daddy.")]


def test_a_short_cue_is_held_long_enough_to_read():
    out = s.clean([seg(10.0, 10.2, "oh")])
    assert out == [(10.0, 10.0 + s.MIN_CUE_SECONDS, "oh")]


def test_speech_inside_the_ceiling_is_left_alone():
    line = "a line that really does run five and a half seconds, said without any hurry"
    out = s.clean([seg(4.0, 9.5, line)])
    assert out == [(4.0, 9.5, line)]


def test_contiguous_cues_are_separated_not_stacked():
    # end[i] == start[i+1] is the artefact's signature. Neither cue may still
    # be on screen when the next one arrives.
    out = s.clean([seg(0.0, 100.0, "first"), seg(100.0, 200.0, "second")])
    assert out[0][1] < out[1][0], "cues still overlap"
    assert out[0][1] == s._reading_limit("first")


def test_a_clamped_cue_still_yields_to_one_that_starts_sooner():
    # Here the ceiling alone is not enough: the next line arrives 3s in, so
    # the trim has to pull the first cue back off the screen.
    first = "a line long enough to be allowed a few seconds"
    out = s.clean([seg(0.0, 100.0, first), seg(3.0, 4.0, "second")])
    assert out[0][1] == 3.0 - s.CUE_GAP_SECONDS
    assert out[0][1] < out[1][0], "cues still overlap"


def test_the_readability_floor_never_wins_against_the_next_cue():
    # A 0.1s segment followed 0.3s later: the floor would push the first cue
    # over the second, so the trim has to claw it back.
    out = s.clean([seg(0.0, 0.1, "a"), seg(0.3, 1.0, "b")])
    assert out[0][1] < out[1][0]
    assert out[0][1] > out[0][0], "cue must keep a positive duration"


def test_clamping_survives_a_dropped_segment_in_between():
    # The trim looks at the previous *kept* cue, not the previous segment.
    out = s.clean([seg(0.0, 90.0, "real"),
                   seg(10.0, 20.0, "Thanks for watching"),
                   seg(95.0, 96.0, "also real")])
    assert texts(out) == ["real", "also real"]
    assert out[0][1] == s._reading_limit("real")


def test_a_short_cue_with_a_stretched_end_does_not_hold_the_screen():
    out = s.clean([seg(10.0, 50.0, "Yes sir.")])
    assert out == [(10.0, 10.0 + 8 / s.READING_CPS + s.READING_PAD, "Yes sir.")]
    assert out[0][1] - out[0][0] < 3


def test_the_reading_limit_grows_with_the_text_up_to_the_ceiling():
    assert s._reading_limit("x" * 60) == pytest.approx(60 / s.READING_CPS + s.READING_PAD)
    assert s._reading_limit("x" * 100) == s.MAX_CUE_SECONDS


def test_cjk_text_is_given_longer_per_character():
    kana = "これはとても長い文章です"
    latin = "x" * len(kana)
    assert s._reading_limit(kana) > s._reading_limit(latin)
    out = s.clean([seg(0.0, 60.0, kana)])
    assert out[0][1] == pytest.approx(s._reading_limit(kana))


def test_word_timed_cues_keep_their_spoken_length():
    # Real word timings: a held note is not an artefact, so no reading cap.
    out = s.clean([wseg([word(10.0, 15.0, "Aaah")])], words=True)
    assert out == [(10.0, 15.0, "Aaah")]


def word(start, end, text):
    return SimpleNamespace(start=start, end=end, word=text, probability=0.9)


def wseg(words, start=None, end=None, text=None, **kw):
    text = text if text is not None else "".join(w.word for w in words)
    s_ = seg(words[0].start if start is None else start,
             words[-1].end if end is None else end, text, **kw)
    s_.words = words
    return s_


def spoken(text, start, step=0.4, gaps=None):
    """Space-led words, `step` seconds each, with optional extra pauses."""
    gaps, out, t = gaps or {}, [], start
    for i, tok in enumerate(text.split()):
        t += gaps.get(i, 0)
        out.append(word(t, t + step, ("" if i == 0 else " ") + tok))
        t += step
    return out


def test_words_are_ignored_unless_asked_for():
    w = [word(5.0, 5.5, " hi")]
    out = s.clean([wseg(w, start=0, end=1.5, text="hi there, you")])
    assert out == [(0, 1.5, "hi there, you")]


def test_end_comes_from_the_last_word():
    w = [word(10.0, 10.5, "Hello"), word(10.5, 11.5, " there")]
    out = s.clean([wseg(w, start=9.0, end=60.0)], words=True)
    assert out == [(10.0, 11.5, "Hello there")]


def test_word_end_still_floored_and_capped():
    short = wseg([word(0.0, 0.3, "Hi")])
    long = wseg([word(10.0, 30.0, "Aaah")])
    out = s.clean([short, long], words=True)
    assert out[0][1] == pytest.approx(s.MIN_CUE_SECONDS)
    assert out[1][1] == 10.0 + s.MAX_CUE_SECONDS


def test_segment_without_words_falls_back():
    out = s.clean([seg(0, 20, "plain")], words=True)
    assert out == [(0, s._reading_limit("plain"), "plain")]


def test_next_cue_still_trims_previous_word_timed_cue():
    a = wseg([word(0.0, 5.0, "One")])
    b = wseg([word(3.0, 4.0, "Two")])
    out = s.clean([a, b], words=True)
    assert out[0][1] == pytest.approx(3.0 - s.CUE_GAP_SECONDS)


LONG = ("This is the first sentence of it. And here is the second one that "
        "keeps going on")


def test_long_cue_splits_on_sentence_punctuation():
    text = LONG + " and on and on"
    w = spoken(text, 100.0)
    out = s.clean([wseg(w, end=140.0)], words=True)
    assert out[0][2] == "This is the first sentence of it."
    assert out[1][2].startswith("And here is the second")
    assert all(len(c[2]) <= s.MAX_CUE_CHARS for c in out)
    assert out[0][0] == 100.0
    assert out[0][1] == pytest.approx(100.0 + 7 * 0.4 - s.CUE_GAP_SECONDS)
    assert out[1][0] == pytest.approx(100.0 + 7 * 0.4)


def test_long_cue_without_punctuation_splits_at_largest_gap():
    text = " ".join(["word"] * 24)
    w = spoken(text, 0.0, gaps={10: 1.5})
    assert len(text) > s.MAX_CUE_CHARS
    out = s.clean([wseg(w)], words=True)
    assert [len(c[2].split()) for c in out] == [10, 14]
    assert out[1][0] == pytest.approx(10 * 0.4 + 1.5)


def test_unspaced_language_joins_pieces_verbatim():
    chars = "これは長い文章です。" * 10 + "そしてまだ続きます"
    w = [word(i * 0.2, i * 0.2 + 0.2, c) for i, c in enumerate(chars)]
    out = s.clean([wseg(w)], words=True)
    assert len(out) > 1
    assert "".join(c[2] for c in out) == chars
    assert all(" " not in c[2] for c in out)
    assert all(len(c[2]) <= s.MAX_CUE_CHARS for c in out)
    assert out[0][2].endswith("。")


def test_filters_see_the_whole_segment_before_splitting():
    junk = "Thanks for watching " + "and so on " * 12
    out = s.clean([wseg(spoken(junk, 0.0))], words=True)
    assert out == []


def test_repeat_filter_counts_segments_not_split_parts():
    text = "a b c d " * 14
    segs = [wseg(spoken(text, i * 60.0)) for i in range(3)]
    out = s.clean(segs, words=True)
    assert {c[0] // 60 for c in out} == {0, 1}


def test_progress_fires_once_per_segment_as_it_is_pulled():
    pulled, log = [], []

    def gen():
        for i in range(3):
            pulled.append(i)
            yield wseg(spoken("hello there", i * 10.0))

    s.clean(gen(), on_progress=lambda e: log.append((len(pulled), e)), words=True)
    assert [n for n, _ in log] == [1, 2, 3]


def test_models_pass_word_timestamps_only_when_enabled():
    from scriptorium.config import ModelCfg
    calls = []

    class FakeModel:
        def transcribe(self, path, **kw):
            calls.append(kw)
            return iter([]), SimpleNamespace(language="en")

    for flag in (False, True):
        m = s.Models(ModelCfg(word_timestamps=flag))
        m._cache["large-v3-turbo"] = FakeModel()
        m.transcribe("x.mp4", "en")
    assert "word_timestamps" not in calls[0]
    assert calls[1]["word_timestamps"] is True
    assert calls[1]["condition_on_previous_text"] is False


SENTENCES = ("The first thing he said was quite long. And then she answered him back! "
             "Nobody really knew why it happened at all, but it did. Then the room went quiet.")


def test_a_long_segment_without_word_timings_is_split_at_sentence_ends():
    assert len(SENTENCES) > s.MAX_CUE_CHARS
    out = s.clean([seg(0.0, 25.0, SENTENCES)])
    assert len(out) > 1
    assert " ".join(texts(out)) == SENTENCES
    assert all(len(t) <= s.MAX_CUE_CHARS for t in texts(out))
    assert all(t.rstrip()[-1] in ".!?" for t in texts(out))


def test_split_parts_share_the_segment_span_by_length():
    out = s.clean([seg(100.0, 118.0, SENTENCES)])
    assert out[0][0] == 100.0
    assert out[-1][1] <= 118.0
    starts = [c[0] for c in out]
    assert starts == sorted(starts) and len(set(starts)) == len(starts)
    # Proportional: the longest piece starts no earlier than its length implies.
    n = len(out[0][2])
    total = sum(len(t) for t in texts(out))
    assert out[1][0] == pytest.approx(100.0 + 18.0 * n / total)
    # And the whole segment is covered, not just its first 7 seconds.
    assert out[-1][0] > 100.0 + s.MAX_CUE_SECONDS


def test_a_stretched_long_segment_does_not_push_its_parts_away():
    out = s.clean([seg(0.0, 600.0, SENTENCES)])
    assert out[-1][0] < 2 * s._reading_seconds(SENTENCES)


def test_long_text_with_no_sentence_ends_splits_at_clauses_then_spaces():
    clauses = ", ".join(["a fairly ordinary stretch of talking"] * 4)
    out = s.clean([seg(0.0, 20.0, clauses)])
    assert len(out) > 1 and all(len(t) <= s.MAX_CUE_CHARS for t in texts(out))
    assert all(t.endswith(",") for t in texts(out)[:-1])
    spaced = " ".join(["word"] * 40)
    out = s.clean([seg(0.0, 20.0, spaced)])
    assert len(out) > 1 and all(len(t) <= s.MAX_CUE_CHARS for t in texts(out))
    assert " ".join(texts(out)) == spaced


def test_decimals_are_not_sentence_ends():
    text = "the price went from 3.5 to 4.5 " + "and then it kept on rising " * 4
    assert all(not t.endswith(("3.", "4.")) for t in texts(s.clean([seg(0, 20, text)])))


def test_unspaced_text_is_split_by_sentence_mark_then_by_character():
    jp = "これは最初の文です。" * 5 + "続きです。" * 4
    out = s.clean([seg(0.0, 20.0, jp)])
    assert "".join(texts(out)) == jp
    assert all(len(t) <= s.MAX_CUE_CHARS and t.endswith("。") for t in texts(out))
    blob = "あ" * 200
    out = s.clean([seg(0.0, 20.0, blob)])
    assert "".join(texts(out)) == blob
    assert all(len(t) <= s.MAX_CUE_CHARS for t in texts(out))
    assert max(map(len, texts(out))) - min(map(len, texts(out))) <= 1


def test_the_filters_see_the_whole_segment_before_it_is_split():
    junk = "Thanks for watching. " + "and so on and so forth " * 6
    assert s.clean([seg(0.0, 20.0, junk)]) == []


def test_splitting_stays_lazy():
    pulled, log = [], []

    def gen():
        for i in range(3):
            pulled.append(i)
            yield seg(i * 30.0, i * 30.0 + 25.0, SENTENCES)

    s.clean(gen(), on_progress=lambda e: log.append((len(pulled), e)))
    assert log == [(1, 25.0), (2, 55.0), (3, 85.0)]


def test_a_segment_with_unusable_words_still_splits():
    w = [word(None, None, "x")]
    out = s.clean([wseg(w, start=0.0, end=25.0, text=SENTENCES)], words=True)
    assert len(out) > 1


# -- full-width text is counted in columns ---------------------------------

def cols(text):
    return s._cols(text)


def test_columns_count_wide_characters_twice_and_latin_once():
    assert cols("abc") == 3 and cols("あいう") == 6 and cols("aあ") == 3
    assert cols("ｱｲｳ") == 3          # half-width katakana is one column each


def test_a_54_character_japanese_segment_is_split_not_cut_to_seven_seconds():
    # 108 columns: over two lines, though only 54 characters.
    jp = "これは短い文です。" * 6
    assert len(jp) < s.MAX_CUE_CHARS < cols(jp)
    out = s.clean([seg(0.0, 20.0, jp)])
    assert len(out) > 1
    assert "".join(texts(out)) == jp
    assert all(cols(t) <= s.MAX_CUE_CHARS for t in texts(out))


def test_unbroken_wide_text_is_split_in_even_column_widths():
    blob = "あ" * 100
    out = s.clean([seg(0.0, 20.0, blob)])
    assert "".join(texts(out)) == blob
    assert all(cols(t) <= s.MAX_CUE_CHARS for t in texts(out))
    assert max(map(len, texts(out))) - min(map(len, texts(out))) <= 1


def test_word_timed_wide_text_is_split_by_columns_too():
    ws = [word(i * 0.3, i * 0.3 + 0.3, "これは短い文です。") for i in range(6)]
    out = s.clean([wseg(ws)], words=True)
    assert len(out) > 1
    assert all(cols(t) <= s.MAX_CUE_CHARS for t in texts(out))


def test_latin_text_splits_exactly_as_before():
    text = "word " * 17 + "word"
    assert len(text) == cols(text) == 89
    assert s._split_text(text) == ([" ".join(["word"] * 9)] * 2, [" "])


@pytest.mark.parametrize("end", [10.0, 10.2])
def test_a_collapsed_span_still_gives_readable_parts(end):
    # Split parts sharing a zero or tiny span used to come out 0.05 s each; a
    # span with no room for two readable parts stays one cue.
    out = s.clean([seg(10.0, end, SENTENCES)])
    assert " ".join(texts(out)) == SENTENCES
    assert min(e - st for st, e, _ in out) >= 0.5


def test_collapsed_span_split_keeps_cues_in_order():
    long = " ".join(["the quick brown fox jumps over the lazy dog and then"] * 7)
    out = s.clean([seg(10.0, 10.0, long), seg(10.5, 13.0, "Next line."),
                   seg(13.2, 15.0, "Then more.")])
    starts = [c[0] for c in out]
    assert starts == sorted(starts)
    assert all(a[1] <= b[0] for a, b in pairwise(out))
    assert texts(out)[-2:] == ["Next line.", "Then more."]
    assert " ".join(texts(out)[:-2]).split() == long.split()


def test_split_pieces_each_keep_the_minimum_within_the_span():
    long = " ".join(["the quick brown fox jumps over the lazy dog and then"] * 7)
    parts = s._split_segment(0.0, 5.0, long)
    assert len(parts) > 1
    assert parts[-1][1] <= 5.0 + 1e-9
    assert all(e - st >= s.MIN_CUE_SECONDS - 1e-9 for st, e, _ in parts)


@pytest.mark.parametrize("end", [2.0, 4.0, 6.0, 12.0])
def test_merged_unspaced_pieces_gain_no_space(end):
    # Pieces too short for the span are merged back together; a space between
    # them would land mid-sentence in text that has none.
    text = "あいうえおかきくけこさしすせそたちつてとなにぬねのはひふへほまみむめもやゆよらりるれろわをん" * 3
    out = s.clean([seg(0.0, end, text)])
    assert "".join(texts(out)) == text
    assert not any(" " in t for t in texts(out))


def test_a_cue_starting_with_the_next_is_merged_not_left_as_a_sliver():
    # A zero-length segment followed at the same timestamp used to be trimmed
    # to 0.05 s, overlapping the cue it came with.
    out = s.clean([seg(5.0, 5.0, "Hi"), seg(5.0, 8.0, "there friend")])
    assert texts(out) == ["Hi there friend"]
    assert out[0][0] == 5.0 and out[0][1] > 5.5


def test_cues_never_overlap_when_segments_share_a_start():
    out = s.clean([seg(1.0, 1.0, "A"), seg(1.0, 1.02, "B"), seg(1.0, 4.0, "C"),
                   seg(4.5, 6.0, "D")])
    assert all(a[1] <= b[0] for a, b in pairwise(out))
    assert " ".join(texts(out)).split() == ["A", "B", "C", "D"]


def test_a_segment_starting_before_the_previous_one_does_not_end_before_it_starts():
    # A start 2 s behind the previous cue's gave a merged cue (10, 9.2).
    out = s.clean([seg(10, 12, "First line here."), seg(8.0, 8.5, "Second.")])
    assert texts(out) == ["First line here. Second."]
    start, end, _ = out[0]
    assert start == 10 and end >= start + s.MIN_CUE_SECONDS


@pytest.mark.parametrize("left, right", [
    ("今日は", "いい天気"), ("天気", "カタカナ"), ("今日は。", "「はい」"),
])
def test_han_and_kana_segments_join_without_a_space(left, right):
    assert s._join(left, right) == left + right


@pytest.mark.parametrize("left, right", [
    ("今日は", "okay"), ("okay", "今日は"), ("สวัสดี", "hello"),
    ("hello", "สวัสดี"), ("hello", "world"),
    # These scripts put a space between phrases, so a segment boundary is one.
    ("สวัสดีครับ", "วันนี้อากาศดี"), ("ສະບາຍດີ", "ທຸກຄົນ"),
    ("សួស្តី", "អ្នកទាំងអស់"), ("안녕하세요", "여러분"),
])
def test_a_join_of_segments_otherwise_keeps_one_space(left, right):
    assert s._join(left, right) == f"{left} {right}"


def test_a_split_records_which_cuts_took_a_space():
    phrase = "สวัสดีครับวันนี้อากาศดีมากเลยนะครับ"
    pieces, gaps = s._split_text(" ".join([phrase] * 4))
    assert pieces == [phrase + " " + phrase] * 2 and gaps == [" "]
    pieces, gaps = s._split_text(phrase * 4)
    assert "".join(pieces) == phrase * 4 and set(gaps) == {""}


@pytest.mark.parametrize("end", [2.0, 4.0, 6.0, 12.0, 30.0])
@pytest.mark.parametrize("sep", [" ", ""])
def test_merged_thai_pieces_keep_exactly_the_text_between_them(end, sep):
    # Thai separates phrases with a space: merging the pieces of a split
    # segment dropped them, and inserted none where a cut fell mid-phrase.
    phrases = ["สวัสดีครับ", "วันนี้อากาศดีมาก", "ผมอยากไปเที่ยวทะเล",
               "แล้วคุณล่ะครับ", "ไปด้วยกันไหม", "ขอบคุณมากครับ"]
    text = sep.join(phrases * 3)
    out = texts(s.clean([seg(0.0, end, text)]))
    assert all(t in text for t in out)
    assert "".join(out).replace(" ", "") == text.replace(" ", "")


@pytest.mark.parametrize("end", [2.0, 4.0, 6.0, 12.0])
def test_merged_thai_pieces_gain_no_space(end):
    text = "สวัสดีครับวันนี้อากาศดีมากเลยนะครับผมอยากไปเที่ยวทะเล" * 4
    out = s.clean([seg(0.0, end, text)])
    assert "".join(texts(out)) == text


def same_start_run(n, start=5.0, text="the quick brown fox jumps over a lazy dog"):
    return [seg(start, start + 0.5, f"{text} {i}") for i in range(n)]


def assert_sane(cues):
    assert all(e > st for st, e, _ in cues)
    assert all(a[0] <= b[0] and a[1] <= b[0] for a, b in pairwise(cues))


@pytest.mark.parametrize("words", [False, True])
def test_segments_sharing_a_start_do_not_merge_into_one_enormous_cue(words):
    segments = same_start_run(30)
    out = s.clean(segments, words=words)
    assert_sane(out)
    assert max(s._cols(t) for _, _, t in out) <= 2 * s.MAX_CUE_CHARS
    assert " ".join(texts(out)).split() == " ".join(
        g.text for g in segments).split()


def test_a_segment_after_a_capped_run_is_neither_lost_nor_overlapped():
    segments = same_start_run(30) + [seg(5.5, 8.0, "and then it ended.")]
    out = s.clean(segments)
    assert_sane(out)
    assert " ".join(texts(out)).split() == " ".join(
        g.text for g in segments).split()
    assert max(s._cols(t) for _, _, t in out) <= 2 * s.MAX_CUE_CHARS


def test_a_run_of_wide_segments_sharing_a_start_is_capped_in_columns():
    segments = [seg(1.0, 1.0, "今日はいい天気ですね" * 2 + str(i)) for i in range(20)]
    out = s.clean(segments)
    assert_sane(out)
    assert max(s._cols(t) for _, _, t in out) <= 2 * s.MAX_CUE_CHARS
    assert "".join(texts(out)).replace(" ", "") == "".join(
        g.text for g in segments)


def test_short_same_start_segments_still_merge_as_before():
    out = s.clean([seg(1.0, 1.0, "A"), seg(1.0, 1.02, "B"), seg(1.0, 4.0, "C")])
    assert texts(out) == ["A B C"]
