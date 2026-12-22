"""The MoanSubs lookup, against a small server that answers as it does."""

import json
import struct
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from test_cove import EN, FakeCove
from test_cove import video as cove_video
from test_write_faults import Models, Stash, folder_worker, scene, stash_worker

from scriptorium import config, moansubs, status, subtitles
from scriptorium.worker import Worker

SRT = "1\n00:00:01,000 --> 00:00:03,000\nby hand\n\n"
PHASH = 0xFF00454C6E3F1333


class Server:
    def __init__(self):
        self.releases, self.bodies, self.asked = [], {}, []
        self.fail = 0
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def answer(self, obj):
                raw = json.dumps(obj).encode()
                self.send_response(outer.fail or 200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self):
                body = json.loads(self.rfile.read(
                    int(self.headers["Content-Length"])))
                outer.asked.append((self.path, body))
                self.answer({"results": outer.lookup(body)})

            def do_GET(self):
                outer.asked.append((self.path, None))
                self.answer({"body": outer.bodies[int(self.path.split("/")[-1])]})

            def log_message(self, *a):
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.http.serve_forever, args=(0.02,),
                         daemon=True).start()
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}"

    def lookup(self, body):
        """Buckets as documented in MoanSubs' API.md, bit ranges included."""
        out = {}
        for p in body.get("oshash_prefixes", ()):
            out[f"oshash:{p}"] = [r for r in self.releases
                                  if r["oshash"].startswith(p)]
        widths = [(51, 13), (38, 13), (25, 13), (12, 13), (0, 12)]
        for q in body.get("phash_blocks", ()):
            shift, bits = widths[q["block"]]
            out[f"phash:{q['block']}:{q['val']}"] = [
                r for r in self.releases if r["phash"]
                and (int(r["phash"], 16) >> shift) % (1 << bits) == int(q["val"], 16)]
        return out

    def add(self, rid, oshash="0" * 16, phash=None, duration_ms=60000, tracks=()):
        self.releases.append({
            "id": rid, "oshash": oshash, "phash": phash,
            "duration_ms": duration_ms, "tracks": [
                {"lang": "en", "generated": False, "kind": "default", **t}
                for t in tracks]})
        for t in tracks:
            self.bodies.setdefault(t["id"], SRT)

    @property
    def downloads(self):
        return [p for p, body in self.asked if body is None]


@pytest.fixture
def server():
    s = Server()
    yield s
    s.http.shutdown()
    s.http.server_close()


def big(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(struct.pack("<Q", 7) * 20000)
    return path


def env(server, mode="human", **kw):
    return {"MOANSUBS": mode, "MOANSUBS_URL": server.url, **kw}


def test_the_hash_is_opensubtitles():
    # The value its reference algorithm gives: size plus the sum of the words
    # of the first and last 64 KiB.
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as d:
        p = big(Path(d) / "a")
        assert moansubs.oshash(p) == f"{160000 + 7 * 16384:016x}"
        small = Path(d) / "b"
        small.write_bytes(b"x")
        assert moansubs.oshash(small) is None


def test_off_by_default_asks_nothing(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    w = stash_worker(Stash([scene("1", v)]), MOANSUBS_URL=server.url)
    w.run()
    assert server.asked == [] and w.models.transcribed == ["a.mp4"]


def test_the_same_file_is_not_transcribed(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5, "lang": "en-GB"}])
    client = Stash([scene("1", v)])
    w = stash_worker(client, **env(server, OUTPUT_FORMATS="srt,vtt",
                                   ANNOTATE_SIDECAR="1"))
    w.run()
    assert w.models.transcribed == []
    text = (tmp_path / "a.en.srt").read_text()
    assert "by hand" in text and subtitles.MARKER not in text
    assert "NOTE" not in (tmp_path / "a.en.vtt").read_text()
    assert not list(tmp_path.glob("*.json"))
    assert client.updates == [("1", ["d"])] and client.scans
    assert "MoanSubs track 5" in w.history.recent()[0]["summary"]


def test_the_server_is_sent_a_prefix_only(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    stash_worker(Stash([scene("1", v)]), **env(server)).run()
    assert server.asked == [("/api/v1/lookup/batch",
                             {"oshash_prefixes": [moansubs.oshash(v)[:5]]})]


def with_prints(sid, path, oshash, phash):
    s = scene(sid, path)
    s["files"][0]["fingerprints"] = [{"type": "oshash", "value": oshash},
                                     {"type": "phash", "value": phash}]
    return s


@pytest.mark.parametrize("theirs, ms, hit", [
    (PHASH ^ 0b1111, 60900, True),
    (PHASH ^ 0b11111, 60000, False),
    (PHASH, 61100, False),
])
def test_another_encode_needs_a_close_phash_and_length(tmp_path, server,
                                                       theirs, ms, hit):
    v = big(tmp_path / "a.mp4")
    server.add(1, phash=f"{theirs:016x}", duration_ms=ms, tracks=[{"id": 5}])
    w = stash_worker(Stash([with_prints("1", v, moansubs.oshash(v),
                                        f"{PHASH:x}")]), **env(server))
    w.run()
    assert bool(server.downloads) is hit
    assert bool(w.models.transcribed) is not hit


def test_a_phash_of_the_file_that_was_replaced_is_not_used(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, phash=f"{PHASH:x}", tracks=[{"id": 5}])
    w = stash_worker(Stash([with_prints("1", v, "f" * 16, f"{PHASH:x}")]),
                     **env(server))
    w.run()
    assert w.models.transcribed == ["a.mp4"]


def test_cove_fingerprints_are_used(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, phash=f"{PHASH:x}", tracks=[{"id": 5}])
    cv = cove_video(1, str(v), [EN])
    cv["files"][0]["fingerprints"] = [
        {"type": "oshash", "value": moansubs.oshash(v)},
        {"type": "phash", "value": f"{PHASH:x}"}]
    w = Worker(config.from_env({"COVE_URL": "http://cove", "COVE_API_TOKEN": "tok",
                                "RUN_ONCE": "1", "PATH_FROM": "/", "PATH_TO": "/",
                                **env(server)}),
               status.Store(), client=FakeCove([cv]))
    w.models = Models()
    w.bootstrap()
    w.run()
    assert server.downloads == ["/api/v1/subtitles/5"]


def test_folder_mode_matches_the_same_file(tmp_path, server):
    v = big(tmp_path / "m" / "a.mkv")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    w = folder_worker(tmp_path / "m", tmp_path / "s", **env(server))
    w.run()
    assert w.models.transcribed == []
    assert v.with_name("a.en.srt").exists()
    assert w.library.poll() == []


@pytest.mark.parametrize("mode, taken", [("human", 2), ("any", 2)])
def test_a_human_track_comes_first(tmp_path, server, mode, taken):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[
        {"id": 1, "generated": True}, {"id": 2}, {"id": 3, "kind": "forced"},
        {"id": 4, "up": 0, "down": 2}, {"id": 5, "lang": "fr"}])
    stash_worker(Stash([scene("1", v)]), **env(server, mode)).run()
    assert server.downloads == [f"/api/v1/subtitles/{taken}"]


@pytest.mark.parametrize("mode, transcribed", [("human", True), ("any", False)])
def test_machine_made_tracks_are_opt_in(tmp_path, server, mode, transcribed):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 1, "generated": True}])
    w = stash_worker(Stash([scene("1", v)]), **env(server, mode))
    w.run()
    assert bool(w.models.transcribed) is transcribed


@pytest.mark.parametrize("body", ["", "not a subtitle",
                                  SRT.replace("00:00:0", "00:09:0")])
def test_an_unusable_track_falls_back_to_transcribing(tmp_path, server, body):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    server.bodies[5] = body
    w = stash_worker(Stash([scene("1", v)]), **env(server))
    w.run()
    assert w.models.transcribed == ["a.mp4"]


def test_a_server_in_trouble_is_asked_once_and_everything_is_transcribed(
        tmp_path, server):
    server.fail = 503
    client = Stash([scene(str(i), big(tmp_path / f"{i}.mp4")) for i in range(3)])
    w = stash_worker(client, **env(server))
    w.run()
    assert len(server.asked) == 1
    assert len(w.models.transcribed) == 3


def test_a_reply_of_the_wrong_shape_is_survived(tmp_path, server, monkeypatch):
    monkeypatch.setattr(server, "lookup", lambda body: {"x": ["nonsense"]})
    w = stash_worker(Stash([scene("1", big(tmp_path / "a.mp4"))]), **env(server))
    w.run()
    assert w.models.transcribed == ["a.mp4"]


def test_a_dry_run_downloads_nothing(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    stash_worker(Stash([scene("1", v)]), **env(server, DRY_RUN="1")).run()
    assert server.downloads == []
    assert [p.name for p in tmp_path.iterdir()] == ["a.mp4"]


def test_an_unknown_mode_is_refused():
    with pytest.raises(config.ConfigError):
        config.from_env({"MOANSUBS": "yes"})


@pytest.mark.parametrize("tracks", [{"a": 1}, "abc", 5, ["x", None], None])
def test_odd_tracks_do_not_fail_the_scene(tmp_path, server, tracks):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v))
    server.releases[0]["tracks"] = tracks
    client = Stash([scene("1", v)])
    w = stash_worker(client, **env(server))
    w.run()
    assert w.models.transcribed == ["a.mp4"] and client.updates == [("1", ["d"])]


@pytest.mark.parametrize("ms", [None, "x", 10 ** 400])
def test_one_odd_release_does_not_hide_the_exact_one(tmp_path, server, ms):
    v = big(tmp_path / "a.mp4")
    server.add(1, phash=f"{PHASH:x}", duration_ms=ms, tracks=[{"id": 4}])
    server.add(2, moansubs.oshash(v), tracks=[{"id": 5}])
    stash_worker(Stash([with_prints("1", v, moansubs.oshash(v), f"{PHASH:x}")]),
                 **env(server)).run()
    assert server.downloads == ["/api/v1/subtitles/5"]


def _error(code, headers=None):
    import io
    import urllib.error
    return urllib.error.HTTPError("u", code, "no", headers or {}, io.BytesIO())


@pytest.mark.parametrize("code, headers, quiet", [
    (410, None, 0), (404, None, 0), (429, {"Retry-After": "7"}, 7),
    (429, {"Retry-After": "999999"}, moansubs.MAX_PAUSE), (500, None, 600)])
def test_a_withdrawn_track_is_not_an_outage(monkeypatch, code, headers, quiet):
    m = moansubs.MoanSubs(config.from_env({"MOANSUBS": "any"}).moansubs,
                          now=lambda: 100.0)

    def fail(path, body=None):
        raise _error(code, headers)
    monkeypatch.setattr(m, "_request", fail)
    assert m.fetch({"id": 5}, 60.0) is None
    assert max(0, m._quiet_until - 100) == quiet


def test_a_reply_that_only_trickles_is_given_up_on(server, monkeypatch):
    monkeypatch.setattr(moansubs, "DEADLINE", -1)
    m = moansubs.MoanSubs(config.from_env(env(server)).moansubs)
    with pytest.raises(TimeoutError):
        m._request("/api/v1/lookup/batch", {})


@pytest.mark.parametrize("regenerate", ["never", "if-ours", "always"])
def test_other_languages_are_translated_from_the_human_transcript(
        tmp_path, server, regenerate):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    w = stash_worker(Stash([scene("1", v, "t-ja", "t-en")]),
                     **env(server, OLLAMA_URL="http://x", REGENERATE=regenerate))
    sent = []

    def translate(cues, src, dst, **kw):
        sent.extend(c[2] for c in cues)
        return cues
    w.ollama.translate = translate
    w.run()
    assert sent == ["by hand"] and w.models.transcribed == []
    assert subtitles.MARKER not in (tmp_path / "a.en.srt").read_text()


def test_an_old_sidecar_does_not_outlive_its_text(tmp_path, server):
    v = big(tmp_path / "a.mp4")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    old = tmp_path / "a.en.srt"
    old.write_text(f"1\n00:00:01,000 --> 00:00:02,000\n{subtitles.MARKER}\n")
    subtitles.sidecar_for(old).write_text("{}")
    stash_worker(Stash([scene("1", v)]),
                 **env(server, REGENERATE="if-ours")).run()
    assert "by hand" in old.read_text()
    assert not subtitles.sidecar_for(old).exists()


@pytest.mark.parametrize("edited", [False, True])
def test_a_replaced_video_loses_the_fetched_subtitle(tmp_path, server, edited):
    v = big(tmp_path / "m" / "a.mkv")
    server.add(1, moansubs.oshash(v), tracks=[{"id": 5}])
    folder_worker(tmp_path / "m", tmp_path / "s", **env(server)).run()
    sub = v.with_name("a.en.srt")
    if edited:
        sub.write_text(sub.read_text() + "2\n00:00:05,000 --> 00:00:06,000\nmine\n")
    v.write_bytes(b"another video entirely" * 9000)
    w = folder_worker(tmp_path / "m", tmp_path / "s", **env(server))
    w.run()
    assert ("by hand" in sub.read_text()) is edited
    assert w.library.poll() == []
