"""Decoding, against real media files synthesised with PyAV."""

import numpy as np
import pytest

from scriptorium import audio

av = pytest.importorskip("av")


def make_media(path, seconds=8.0, rate=44100, layout="stereo", codec=None,
               freq=440.0):
    """A file with a sine tone whose frequency rises each second, so a decoded
    window can be identified by what it contains."""
    codec = codec or ("pcm_s16le" if str(path).endswith(".wav") else "aac")
    container = av.open(str(path), mode="w")
    stream = container.add_stream(codec, rate=rate)
    stream.layout = layout
    n_ch = len(stream.layout.channels)

    total = int(seconds * rate)
    t = np.arange(total, dtype=np.float32) / rate
    # Frequency steps every second: second k is at freq * (k + 1).
    steps = (t.astype(np.int32) + 1).astype(np.float32)
    wave = 0.4 * np.sin(2 * np.pi * freq * steps * t)
    pcm = (wave * 32767).astype(np.int16)
    # Packed s16 wants L,R,L,R. Stacking on axis 0 and flattening would give
    # LLLL...RRRR, which decodes as the tone at double speed played twice --
    # so two different offsets would hold identical audio and a seeking bug
    # would pass unnoticed.
    interleaved = np.stack([pcm] * n_ch, axis=1).reshape(1, -1)

    frame = av.AudioFrame.from_ndarray(interleaved, format="s16", layout=layout)
    frame.rate = rate
    for packet in stream.encode(frame):
        container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)
    container.close()
    return path


@pytest.fixture
def wav(tmp_path):
    return make_media(tmp_path / "tone.wav", seconds=8.0)


def dominant_hz(samples, rate=audio.SAMPLE_RATE):
    spectrum = np.abs(np.fft.rfft(samples * np.hanning(len(samples))))
    return float(np.fft.rfftfreq(len(samples), 1 / rate)[int(np.argmax(spectrum))])


# -- shape and format ------------------------------------------------------

def test_decode_returns_mono_float32_at_16k(wav):
    got = audio.decode_window(wav, 0.0, 2.0)
    assert got.dtype == np.float32
    assert got.ndim == 1
    assert abs(len(got) - 2 * audio.SAMPLE_RATE) < audio.SAMPLE_RATE * 0.1


def test_decode_never_returns_more_than_asked_for(wav):
    assert len(audio.decode_window(wav, 0.0, 1.0)) <= audio.SAMPLE_RATE


def test_asking_past_the_end_yields_little_or_nothing(wav):
    got = audio.decode_window(wav, 30.0, 2.0)
    assert len(got) < audio.SAMPLE_RATE


def test_samples_are_in_range(wav):
    got = audio.decode_window(wav, 0.0, 2.0)
    assert got.size and np.abs(got).max() <= 1.0


def test_stereo_is_downmixed_to_one_channel(tmp_path):
    got = audio.decode_window(make_media(tmp_path / "s.wav", layout="stereo"), 0.0, 1.0)
    assert got.ndim == 1


def test_mono_input_works_too(tmp_path):
    got = audio.decode_window(make_media(tmp_path / "m.wav", layout="mono"), 0.0, 1.0)
    assert got.ndim == 1


def test_a_compressed_container_decodes(tmp_path):
    # Real libraries are not wav; this exercises an actual codec.
    got = audio.decode_window(make_media(tmp_path / "a.m4a", codec="aac"), 0.0, 2.0)
    assert got.size > audio.SAMPLE_RATE


# -- seeking to the right place -------------------------------------------

def test_seeking_lands_on_the_requested_audio(wav):
    # The tone steps every second, so the content identifies the offset.
    first = dominant_hz(audio.decode_window(wav, 0.0, 0.9))
    sixth = dominant_hz(audio.decode_window(wav, 6.0, 0.9))
    assert sixth > first * 2, f"expected a much higher tone at 6s ({first} -> {sixth})"


def test_two_different_offsets_give_different_audio(wav):
    a = audio.decode_window(wav, 1.0, 0.8)
    b = audio.decode_window(wav, 5.0, 0.8)
    n = min(len(a), len(b))
    assert n and not np.allclose(a[:n], b[:n])


# -- duration --------------------------------------------------------------

def test_probe_duration(wav):
    assert abs(audio.probe_duration(wav) - 8.0) < 0.5


def test_probe_duration_of_a_missing_file_is_zero(tmp_path):
    assert audio.probe_duration(tmp_path / "nope.mp4") == 0.0


def test_probe_duration_of_a_non_media_file_is_zero(tmp_path):
    junk = tmp_path / "notmedia.mp4"
    junk.write_bytes(b"this is not a video")
    assert audio.probe_duration(junk) == 0.0


# -- the language sample ---------------------------------------------------

def test_a_short_file_is_sampled_from_the_start(tmp_path):
    path = make_media(tmp_path / "short.wav", seconds=8.0)
    got = audio.language_sample(path, duration=8.0, seconds=2.0)
    assert abs(len(got) - 2 * audio.SAMPLE_RATE) < audio.SAMPLE_RATE * 0.2


def test_a_long_file_is_sampled_at_three_points(tmp_path):
    # Intros, music and silence at the start fool language detection, so a
    # long file must be sampled from the middle, not the first minute.
    path = make_media(tmp_path / "long.wav", seconds=360.0)
    got = audio.language_sample(path, duration=360.0, seconds=5.0)
    assert abs(len(got) - 15 * audio.SAMPLE_RATE) < audio.SAMPLE_RATE * 0.5


def test_the_three_windows_are_actually_different(tmp_path):
    path = make_media(tmp_path / "long.wav", seconds=360.0)
    got = audio.language_sample(path, duration=360.0, seconds=5.0)
    third = len(got) // 3
    assert not np.allclose(got[:third], got[third:2 * third])


def test_sampling_an_unreadable_file_raises_rather_than_returning_silence(
        tmp_path, monkeypatch):
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    junk = tmp_path / "junk.mp4"
    junk.write_bytes(b"not media")
    with pytest.raises(audio.AudioError):
        audio.language_sample(junk, duration=100.0)


def test_no_ffmpeg_binary_is_required(monkeypatch, wav):
    # The image no longer ships one; decoding must not depend on it.
    monkeypatch.setattr(audio.shutil, "which", lambda name: None)
    assert audio.decode_window(wav, 0.0, 1.0).size
    assert audio.probe_duration(wav) > 0


# -- choosing a stream -----------------------------------------------------

def make_dual(path, tones=((440.0, "eng"), (880.0, "jpn")), seconds=4.0):
    rate = 16000
    container = av.open(str(path), mode="w")
    streams = []
    for freq, lang in tones:
        s = container.add_stream("pcm_s16le", rate=rate)
        s.layout = "mono"
        if lang:
            s.metadata["language"] = lang
        streams.append((s, freq))
    t = np.arange(int(seconds * rate), dtype=np.float32) / rate
    for s, freq in streams:
        pcm = (0.4 * np.sin(2 * np.pi * freq * t) * 32767).astype(np.int16)
        frame = av.AudioFrame.from_ndarray(pcm.reshape(1, -1), format="s16",
                                           layout="mono")
        frame.rate = rate
        for packet in s.encode(frame):
            container.mux(packet)
        for packet in s.encode(None):
            container.mux(packet)
    container.close()
    return path


@pytest.fixture
def dual(tmp_path):
    return make_dual(tmp_path / "dual.mkv")


def hz_of(path, stream):
    return dominant_hz(audio.decode_window(path, 0.0, 2.0, stream))


def test_default_stream_is_the_first(dual):
    assert abs(hz_of(dual, 0) - 440) < 10


def test_a_chosen_index_decodes_that_stream(dual):
    assert abs(hz_of(dual, 1) - 880) < 10
    assert abs(dominant_hz(audio.language_sample(dual, 4.0, 2.0, stream=1)) - 880) < 10


@pytest.mark.parametrize("want,index", [
    (0, 0), (1, 1), (5, 0), ("ja", 1), ("en", 0), ("fr", 0),
])
def test_resolve_stream(dual, want, index):
    assert audio.resolve_stream(dual, want) == index


def test_language_codes_match_across_spellings(tmp_path):
    path = make_dual(tmp_path / "two.mkv", tones=((440.0, "jpn"), (880.0, "eng")))
    assert audio.resolve_stream(path, "ja") == 0
    assert audio.resolve_stream(path, "en") == 1


def test_untagged_streams_never_match_a_language(tmp_path):
    path = make_dual(tmp_path / "u.mkv", tones=((440.0, None), (880.0, None)))
    assert audio.resolve_stream(path, "ja") == 0


def test_a_fallback_is_logged(dual, caplog):
    with caplog.at_level("INFO", logger="scriptorium.audio"):
        audio.resolve_stream(dual, 7)
        audio.resolve_stream(dual, "fr")
    assert len(caplog.records) == 2


def test_decode_all_returns_the_whole_chosen_stream(dual):
    got = audio.decode_all(dual, 1)
    assert got.dtype == np.float32
    assert abs(len(got) - 4 * audio.SAMPLE_RATE) < audio.SAMPLE_RATE * 0.1
    assert abs(dominant_hz(got) - 880) < 10


@pytest.mark.parametrize("stream,mapped", [(0, False), (1, True)])
def test_ffmpeg_fallback_maps_a_non_default_stream(monkeypatch, stream, mapped):
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        with audio.wave.open(cmd[-1], "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(audio.SAMPLE_RATE)
            w.writeframes(b"\0\0" * 100)

    monkeypatch.setattr(audio.subprocess, "run", fake_run)
    audio._decode_ffmpeg("x.mkv", 0.0, 1.0, stream)
    assert ("0:a:1" in seen[0]) is mapped
