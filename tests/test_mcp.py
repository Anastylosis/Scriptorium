"""`scriptorium mcp`: what an AI app can see and do, and what it cannot."""

import asyncio
import base64
import json
import os
import re
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from mcp import Client, StdioServerParameters

from scriptorium import cli, config, folder, mcp_server, settings, status
from scriptorium.history import History
from scriptorium.outcomes import Scene, Target

ROOT = Path(__file__).parent.parent
SECRET = "marker-secret-7f3a"


# -- fakes ------------------------------------------------------------------

class Web(ThreadingHTTPServer):
    """Answers from `routes`: path -> value, bytes, HTTP status or function."""

    daemon_threads = True

    def __init__(self, routes):
        self.routes, self.seen = routes, []
        web = self

        class Handler(BaseHTTPRequestHandler):
            def _do(self):
                size = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(size).decode()
                path = self.path.split("?")[0]
                web.seen.append((self.command, path, body, dict(self.headers)))
                answer = web.routes.get(path, 404)
                if callable(answer):
                    answer = answer(json.loads(body) if body else None)
                code = answer if type(answer) is int else 200
                raw = (answer if isinstance(answer, bytes)
                       else json.dumps(answer).encode())
                try:
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(raw)))
                    self.end_headers()
                    self.wfile.write(raw)
                except OSError:
                    pass

            do_GET = do_POST = _do

            def log_message(self, *args):
                pass

        super().__init__(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server_port}"
        threading.Thread(target=self.serve_forever, args=(0.02,), daemon=True).start()


@pytest.fixture
def web():
    made = []

    def make(routes):
        made.append(Web(routes))
        return made[-1]
    yield make
    for w in made:
        w.shutdown()
        w.server_close()


def state(library="folder", **more):
    return {"status": "idle", "paused": False, "library": library,
            "version": "1.2.0", "started": 1.7e9, "next_poll": 1.7e9 + 60,
            "queue": 0, "upcoming": [], "held_count": 0, "held": [],
            "request_tags": [], "health": {}, "update": None, "scene": None} | more


def entry(n, ok=True, **more):
    return {"at": "2026-01-01T10:00:00+0000", "id": str(n), "title": f"clip {n}",
            "path": f"/media/clip{n}.mkv", "ok": ok, "summary": "en: made",
            "library": "folder", "asked": []} | more


def load(tmp_path, **env):
    return mcp_server.load(env=env, path=tmp_path / "none.env")


def drive(settings, *calls):
    """Results of calls [(tool, arguments)], in order."""
    async def go():
        async with Client(mcp_server.new_server(settings)) as c:
            return [await c.call_tool(name, args) for name, args in calls]
    return asyncio.run(go())


def call(settings, name, **args):
    r = drive(settings, (name, args))[0]
    data = r.structured_content
    assert json.loads(r.content[0].text) == data
    assert r.is_error == ("error" in data)
    return data["error"] if r.is_error else data


def tree(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
            for p in Path(root).rglob("*")}


@pytest.fixture
def films(tmp_path):
    root = tmp_path / "films"
    (root / "noir").mkdir(parents=True)
    (root / "noir" / "clip.mkv").write_bytes(b"video")
    return root


@pytest.fixture
def folder_settings(films, tmp_path, web):
    def make(worker=None, **env):
        w = web(worker or {"/json": state()})
        s = load(tmp_path, MCP_WORKER_URL=w.url, MCP_FOLDERS=f"films={films}", **env)
        return s, w
    return make


# -- settings ---------------------------------------------------------------

def test_the_worker_accepts_the_mcp_settings_in_the_shared_file(tmp_path):
    f = tmp_path / "s.env"
    f.write_text("".join(f"{n}=\n" for n in settings.MCP) + "WATCH_LANGS=en\n")
    assert cli.load_config([], env={}, path=f).watch.langs == ["en"]


def test_on_the_workers_own_computer_its_settings_are_enough(tmp_path):
    a, b = tmp_path / "a" / "films", tmp_path / "b" / "films"
    s = load(tmp_path, WATCH_DIRS=f"{a},{b}", HTTP_PASSWORD=SECRET, HTTP_PORT="9000",
             WATCH_LANGS="en")
    assert s.worker_url == "http://127.0.0.1:9000"
    assert s.worker_password == SECRET
    assert s.folders == {"films": a, "films 2": b}
    assert s.default_langs == ["en"]
    # The worker may have been started with --lang.
    assert load(tmp_path, WATCH_DIRS=str(a)).default_langs is None
    assert SECRET not in repr(s)


def test_a_worker_elsewhere_does_not_get_this_computers_password(tmp_path):
    s = load(tmp_path, MCP_WORKER_URL="http://nas.test:8088/", HTTP_PASSWORD=SECRET,
             WATCH_DIRS=str(tmp_path), WATCH_LANGS="en")
    assert (s.worker_url, s.worker_password, s.default_langs) == (
        "http://nas.test:8088", "", None)


@pytest.mark.parametrize("host,url", [
    ("0.0.0.0", "http://127.0.0.1:8088"), ("::", "http://127.0.0.1:8088"),
    ("192.0.2.4", "http://192.0.2.4:8088"), ("fd00::1", "http://[fd00::1]:8088"),
    ("nas.test", "http://nas.test:8088")])
def test_where_a_local_page_listens(tmp_path, host, url):
    assert load(tmp_path, HTTP_HOST=host).worker_url == url


@pytest.mark.parametrize("env,why", [
    ({"MCP_WORKER_URL": "ftp://nas.test"}, "MCP_WORKER_URL"),
    ({"MCP_WORKER_URL": "http://nas.test/?key=1"}, "MCP_WORKER_URL"),
    ({"MCP_WORKER_URL": "http://me:pw@nas.test"}, "user name"),
    ({"MCP_FOLDERS": "/srv/films"}, "name=folder"),
    ({"MCP_FOLDERS": "a=films"}, "full path"),
    ({"MCP_FOLDERS": f"a={ROOT},A={ROOT}"}, "twice"),
    ({"MCP_FOLDERS": f"a={ROOT}", "STASH_URL": "http://stash.test"}, "folder mode"),
    ({"MCP_FOLDERS": f"a={ROOT}", "COVE_URL": "http://cove.test"}, "folder mode"),
    ({"MCP_DISABLED_TOOLS": "delete_all"}, "no tool"),
])
def test_settings_that_cannot_work_are_refused(tmp_path, env, why):
    with pytest.raises(config.ConfigError, match=why):
        load(tmp_path, **env)


# -- the tools --------------------------------------------------------------

def list_tools(s):
    async def go():
        async with Client(mcp_server.new_server(s)) as c:
            return (await c.list_tools()).tools
    return asyncio.run(go())


@pytest.mark.parametrize("env,args", [
    ({"MCP_FOLDERS": f"films={ROOT}"}, {"path", "language", "folder"}),
    ({"STASH_URL": "http://stash.test"}, {"id", "language"}),
    ({"COVE_URL": "http://cove.test"}, {"id", "language"}),
])
def test_the_tools_and_what_they_say_of_themselves(tmp_path, env, args):
    tools = {t.name: t for t in list_tools(load(tmp_path, **env))}
    assert tuple(tools) == mcp_server.TOOLS
    for name, t in tools.items():
        a = t.annotations
        assert a.read_only_hint == (name != "request_subtitles")
        assert (a.destructive_hint, a.open_world_hint) == (False, True)
        assert t.input_schema["additionalProperties"] is False
    assert set(tools["request_subtitles"].input_schema["properties"]) == args


def test_without_a_library_nothing_can_be_asked_for(tmp_path):
    assert [t.name for t in list_tools(load(tmp_path))] == [
        "worker_status", "recent_results"]


def test_disabled_tools_are_gone(tmp_path):
    s = load(tmp_path, STASH_URL="http://stash.test",
             MCP_DISABLED_TOOLS="request_subtitles, recent_results")
    assert [t.name for t in list_tools(s)] == ["worker_status"]
    assert call(s, "request_subtitles", id=1, language="en")["code"] == "unknown_tool"


def test_the_docs_list_the_same_tools():
    text = (ROOT / "docs" / "mcp.md").read_text(encoding="utf-8")
    assert tuple(re.findall(r"^\| `([a-z_]+)` \|", text.split("## Setup")[0],
                            re.MULTILINE)) == mcp_server.TOOLS
    code = (ROOT / "scriptorium" / "mcp_server.py").read_text(encoding="utf-8")
    codes = set(re.findall(r'(?:Failure|_error)\(\s*"(\w+)"', code))
    listed = text.split("## Errors")[1]
    assert {c for c in codes if f"`{c}`" not in listed} == set()
    for name in settings.MCP:
        assert f"`{name}`" in text


def test_only_promised_fields_are_used():
    """docs/stability.md: the listed fields keep their names, others do not."""
    text = (ROOT / "docs" / "how-it-works.md").read_text(encoding="utf-8")
    table = text.split("| Field of `/json` |")[1].split("\n\n")[0]
    promised = set(re.findall(r"`(\w+)`", table))
    code = (ROOT / "scriptorium" / "mcp_server.py").read_text(encoding="utf-8")
    body = code.split("def worker_status")[1].split("def recent_results")[0]
    used = set(re.findall(r's(?:\.get\(|\[)"(\w+)"', body)) | set(re.findall(
        r'"(\w+)"', " ".join(re.findall(r"for k in \(([^)]*)\)", body))))
    assert {"status", "queue", "scene", "position", "health"} <= used <= promised
    assert set(mcp_server.SCENE_FIELDS + mcp_server.HELD_FIELDS) <= promised
    line = text.split("/history` returns")[1].split("\n\n")[0]
    assert set(mcp_server.RESULT_FIELDS) <= set(re.findall(r"`(\w+)`", line))


def test_a_real_status_page_answers_them(tmp_path):
    store, history = status.Store(), History(None, library="folder")
    store.update(library="folder", status="working", scene="clip.mkv", scene_id="/m/clip.mkv",
                 duration=60.0, position=6.0, targets=["en"], queue=1,
                 upcoming=[{"id": "/m/b.mkv", "title": "b.mkv", "targets": ["pl"]}])
    history.record({"id": "/m/a.mkv", "title": "a.mkv", "files": [{"path": "/m/a.mkv"}]},
                   Scene((Target("en", "transcribed"),)), asked=["en"])
    cfg = config.from_env({"HTTP_PASSWORD": SECRET})

    class Ring:
        def lines(self):
            return []

    from scriptorium.worker import Control
    httpd = status.serve(store, Ring(), Control(), "127.0.0.1", 0, history=history, cfg=cfg)
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        s = load(tmp_path, MCP_WORKER_URL=url, MCP_WORKER_PASSWORD=SECRET)
        out = call(s, "worker_status")
        assert (out["status"], out["paused"], out["waiting"]) == ("working", False, 1)
        assert out["working_on"]["position"] == 6.0
        assert out["next"] == [{"id": "/m/b.mkv", "title": "b.mkv", "targets": ["pl"]}]
        assert call(s, "recent_results")["results"][0]["id"] == "/m/a.mkv"
        bad = load(tmp_path, MCP_WORKER_URL=url)
        assert call(bad, "worker_status")["code"] == "wrong_password"
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_results_come_in_parts(tmp_path, web):
    rows = [entry(n, ok=n % 10 != 0) for n in range(100)]
    s = load(tmp_path, MCP_WORKER_URL=web({"/history": rows}).url)
    out = call(s, "recent_results")
    assert (out["made"], out["failed"], len(out["results"])) == (90, 10, 50)
    assert out["next_offset"] == 50
    out = call(s, "recent_results", limit=10**9, offset=50)
    assert len(out["results"]) == 50 and "next_offset" not in out
    out = call(s, "recent_results", only_failed=True, limit=4, offset=8)
    assert [r["id"] for r in out["results"]] == ["80", "90"]
    assert call(s, "recent_results", offset=10**9)["results"] == []


def test_held_videos_say_why_and_when(tmp_path, web):
    held = {"id": "7", "title": "t", "why": "the LLM is away", "tries": 1,
            "budget": 5, "due": 1.7e9, "key": "private to the page"}
    s = load(tmp_path, MCP_WORKER_URL=web({"/json": state(
        held_count=1, held=[held, "junk"],
        health={"LLM": {"ok": False, "detail": "refused", "at": 1.7e9}})}).url)
    out = call(s, "worker_status")
    assert out["held"][0]["why"] == "the LLM is away"
    assert "key" not in out["held"][0] and out["held"][0]["due"].startswith("2023-11-1")
    assert out["servers"]["LLM"]["ok"] is False
    assert None not in (out["started"], out["next_poll"], out["servers"]["LLM"]["at"])


@pytest.mark.parametrize("answer,code", [
    (b"<html>", "bad_answer"), ([], "bad_answer"), ({"a": 1}, "bad_answer"),
    (500, "bad_answer"), (404, "bad_answer"), (401, "wrong_password"),
    (b"[" * 100_000, "bad_answer"),
    (state(started="x", upcoming=3, held={"a": 1}, health=[1], scene=5), None),
    (state(position=float("nan"), scene="x", title="\ud800"), None),
])
def test_a_strange_answer_is_an_error_with_a_code(tmp_path, web, answer, code):
    s = load(tmp_path, MCP_WORKER_URL=web({"/json": answer}).url)
    assert call(s, "worker_status").get("code") == code


def test_a_worker_that_is_off(tmp_path):
    s = load(tmp_path, MCP_WORKER_URL="http://127.0.0.1:1")
    assert call(s, "worker_status")["code"] == "worker_unreachable"


def test_the_password_does_not_follow_a_redirect(tmp_path, web):
    other = web({"/json": state()})

    class Elsewhere(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(302)
            self.send_header("Location", other.url + "/json")
            self.end_headers()

        def log_message(self, *args):
            pass
    first = ThreadingHTTPServer(("127.0.0.1", 0), Elsewhere)
    threading.Thread(target=first.serve_forever, args=(0.02,), daemon=True).start()
    s = load(tmp_path, MCP_WORKER_URL=f"http://127.0.0.1:{first.server_port}",
             MCP_WORKER_PASSWORD=SECRET)
    assert call(s, "worker_status")["code"] == "bad_answer"
    assert other.seen == []
    first.shutdown()
    first.server_close()


# -- requests in folder mode ------------------------------------------------

def wanted(root, **watch):
    """{video: languages} as the worker itself reads the folder."""
    import dataclasses
    cfg = config.from_env({"WATCH_DIRS": str(root), "WATCH_MIN_AGE": "0", **watch})
    cfg = dataclasses.replace(cfg, watch=dataclasses.replace(cfg.watch, state_dir=str(root)))
    return {s["title"]: s["targets"] for s in folder.FolderLibrary(cfg).poll()}


def test_a_request_is_an_empty_file_the_worker_reads(folder_settings, films):
    s, _ = folder_settings()
    before = tree(films)
    out = call(s, "request_subtitles", folder="films", path="noir/clip.mkv", language="PL")
    assert out["added"] and out["files"] == ["clip.mkv.subs.pl"]
    assert out["worker"] == "running" and "no longer apply" in out["note"]
    assert tree(films) == before | {str(Path("noir/clip.mkv.subs.pl")): b""}
    assert wanted(films) == {"clip.mkv": ["pl"]}


@pytest.mark.parametrize("marker", ["subs.en", "noir/subs.en", "noir/clip.subs.en",
                                    "noir/clip.mkv.subs.eng"])
def test_the_languages_asked_for_before_stay(folder_settings, films, marker):
    (films / marker).touch()
    s, _ = folder_settings()
    out = call(s, "request_subtitles", path="noir/clip.mkv", language="pl")
    assert out["asks_for"] == ["en", "pl"]
    assert sorted(wanted(films)["clip.mkv"]) == ["en", "pl"]
    assert "note" not in out


def test_the_workers_own_default_stays_when_known(films, tmp_path, web):
    s = load(tmp_path, WATCH_DIRS=str(films), WATCH_LANGS="de")
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="pl")["asks_for"] == ["de", "pl"]
    assert sorted(wanted(films, WATCH_LANGS="de")["clip.mkv"]) == ["de", "pl"]


def test_a_marker_above_a_folder_inside_another_counts(films, tmp_path):
    (films / "subs.en").touch()
    s = load(tmp_path, MCP_WORKER_URL="http://127.0.0.1:1",
             MCP_FOLDERS=f"noir={films / 'noir'},all={films}")
    out = call(s, "request_subtitles", folder="noir", path="clip.mkv", language="pl")
    assert out["asks_for"] == ["en", "pl"]
    assert out["worker"].startswith("not reachable")


def test_asking_twice_changes_nothing(folder_settings, films):
    s, _ = folder_settings()
    args = {"path": "noir/clip.mkv", "language": "en"}
    assert call(s, "request_subtitles", **args)["added"]
    before = tree(films)
    assert not call(s, "request_subtitles", **args | {"language": "eng"})["added"]
    assert tree(films) == before


def test_a_set_of_requests_is_written_whole(folder_settings, films, monkeypatch):
    for n in ("subs.en", "subs.es"):
        (films / n).touch()
    s, _ = folder_settings()
    stop, real = threading.Event(), os.open

    def stopping(path, flags, *args, **kw):
        if flags & os.O_CREAT:
            stop.set()
        return real(path, flags, *args, **kw)
    monkeypatch.setattr(mcp_server.os, "open", stopping)
    # os.open itself is looked up in os.supports_dir_fd.
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, stopping}
                        if real in os.supports_dir_fd else set())
    mcp_server.request_marker(s, "", "noir/clip.mkv", "pl", stop)
    assert stop.is_set()
    assert sorted(wanted(films)["clip.mkv"]) == ["en", "es", "pl"]


def test_half_a_set_is_owned_up_to(folder_settings, films, monkeypatch):
    (films / "subs.en").touch()
    s, _ = folder_settings()
    real, writes = os.open, []

    def full(path, flags, *args, **kw):
        if flags & os.O_CREAT:
            writes.append(path)
            if len(writes) == 2:
                raise OSError(28, "No space left on device")
        return real(path, flags, *args, **kw)
    monkeypatch.setattr(mcp_server.os, "open", full)
    monkeypatch.setattr(os, "supports_dir_fd", {*os.supports_dir_fd, full}
                        if real in os.supports_dir_fd else set())
    out = call(s, "request_subtitles", path="noir/clip.mkv", language="pl")
    assert out["code"] == "cannot_write"
    assert "No space" in out["message"] and "each of: pl" in out["message"]


def test_a_name_too_long_for_one_request_writes_none(folder_settings, films):
    name = "x" * (255 - len(".mkv.subs.en")) + ".mkv"
    try:
        (films / name).touch()
        (films / (name + ".subs.en")).touch()
        (films / (name + ".subs.en")).unlink()
    except OSError:
        pytest.skip("this system takes no such name")
    (films / "subs.en").touch()
    before = tree(films)
    s, _ = folder_settings()
    out = call(s, "request_subtitles", path=name, language="auto")
    if "code" not in out:
        pytest.skip("this system takes longer names")
    assert out["code"] == "cannot_write" and tree(films) == before


def test_a_marker_above_counts_when_the_worker_watches_there(films, tmp_path):
    (films / "subs.en").touch()
    s = load(tmp_path, WATCH_DIRS=str(films), MCP_FOLDERS=f"noir={films / 'noir'}",
             HTTP_PORT="1")
    assert call(s, "request_subtitles", path="clip.mkv",
                language="pl")["asks_for"] == ["en", "pl"]


def test_a_folder_the_worker_does_not_watch(films, tmp_path):
    (tmp_path / "other").mkdir()
    s = load(tmp_path, WATCH_DIRS=str(tmp_path / "other"), MCP_FOLDERS=f"films={films}",
             HTTP_PORT="1")
    before = tree(films)
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="pl")["code"] == "unknown_folder"
    assert tree(films) == before


def test_a_video_the_worker_cannot_be_asked_for_alone(folder_settings, films):
    (films / "subs.story.mkv").touch()
    before = tree(films)
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path="subs.story.mkv",
                language="pl")["code"] == "unsupported_name"
    assert tree(films) == before


def test_a_folder_named_like_a_request_is_none(folder_settings, films, monkeypatch):
    (films / "subs.en").mkdir()
    # Some systems give a folder no size.
    monkeypatch.setattr(folder, "is_empty", lambda p: True)
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="en")["added"]


def test_a_folder_that_dies_on_the_way_up(folder_settings, monkeypatch):
    real = os.listdir

    def dead(path):
        if Path(path).name == "films":
            raise OSError(116, "Stale file handle")
        return real(path)
    monkeypatch.setattr(mcp_server.os, "listdir", dead)
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="en")["code"] == "folder_unavailable"


@pytest.mark.skipif(os.name == "nt", reason="needs rights on Windows")
def test_a_folder_swapped_for_a_link_is_not_followed(
        folder_settings, films, tmp_path, monkeypatch):
    out = tmp_path / "outside"
    out.mkdir()
    real = mcp_server._in_force

    def swapped(settings, here, *args):
        found = real(settings, here, *args)
        here.rename(tmp_path / "moved")
        here.symlink_to(out)
        return found
    monkeypatch.setattr(mcp_server, "_in_force", swapped)
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="en")["code"] == "cannot_write"
    assert list(out.iterdir()) == []


def test_a_worker_that_is_starting(folder_settings):
    s, _ = folder_settings({"/json": state("", status="starting")})
    out = call(s, "request_subtitles", path="noir/clip.mkv", language="en")
    assert out["added"] and out["worker"] == "still starting"


def test_a_file_with_content_is_never_touched(folder_settings, films):
    (films / "subs.en").touch()
    (films / "noir" / "clip.mkv.subs.pl").write_text("somebody's notes, kept")
    before = tree(films)
    s, _ = folder_settings()
    out = call(s, "request_subtitles", path="noir/clip.mkv", language="pl")
    assert out["code"] == "name_taken" and tree(films) == before


def test_a_file_that_appears_meanwhile_is_not_touched_either(
        folder_settings, films, monkeypatch):
    (films / "noir" / "clip.mkv.subs.pl").write_text("somebody's notes, kept")
    monkeypatch.setattr(mcp_server.os.path, "lexists", lambda p: False)
    s, _ = folder_settings()
    before = tree(films)
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="pl")["code"] == "name_taken"
    assert tree(films) == before


@pytest.mark.skipif(os.name == "nt", reason="needs rights on Windows")
def test_a_link_in_place_of_the_request_is_not_followed(folder_settings, films, tmp_path):
    os.symlink(tmp_path / "created-elsewhere", films / "noir" / "clip.mkv.subs.pl")
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="pl")["code"] == "name_taken"
    assert not (tmp_path / "created-elsewhere").exists()


@pytest.mark.parametrize("path,code", [
    ("../outside.mkv", "outside_folder"), ("noir/../../outside.mkv", "outside_folder"),
    ("/etc/clip.mkv", "outside_folder"), ("", "outside_folder"), (".", "outside_folder"),
    (" ", "outside_folder"), ("a\0b.mkv", "outside_folder"),
    ("noir/none.mkv", "not_found"), ("none/clip.mkv", "not_found"),
    ("noir/clip.mkv/x.mkv", "not_found"), ("noir/notes.txt", "not_a_video"),
    ("noir", "not_a_video"), (".hidden/clip.mkv", "not_a_video"),
    ("noir/folder.mkv", "not_a_video"), ("x" * 100_000 + ".mkv", "not_found"),
])
def test_only_videos_inside_the_folder(folder_settings, films, path, code):
    (films.parent / "outside.mkv").touch()
    (films / "noir" / "notes.txt").touch()
    (films / "noir" / "folder.mkv").mkdir()
    (films / ".hidden").mkdir()
    (films / ".hidden" / "clip.mkv").touch()
    before = tree(films.parent)
    s, _ = folder_settings()
    assert call(s, "request_subtitles", path=path, language="en")["code"] == code
    assert tree(films.parent) == before


@pytest.mark.skipif(os.name == "nt", reason="needs rights on Windows")
@pytest.mark.parametrize("path", ["linked/clip.mkv", "inside/clip.mkv", "linked.mkv"])
def test_links_do_not_lead_out(folder_settings, films, tmp_path, path):
    out = tmp_path / "outside"
    out.mkdir()
    (out / "clip.mkv").touch()
    (films / "linked").symlink_to(out)
    (films / "inside").symlink_to(films / "noir")
    (films / "linked.mkv").symlink_to(out / "clip.mkv")
    s, _ = folder_settings()
    before = tree(tmp_path)
    assert call(s, "request_subtitles", path=path, language="en")["code"] == "outside_folder"
    assert tree(tmp_path) == before


def test_accents_spelled_the_other_way(folder_settings, films):
    (films / "cafe\u0301.mkv").touch()
    s, _ = folder_settings()
    out = call(s, "request_subtitles", path="caf\u00e9.mkv", language="en")
    assert out["added"] and wanted(films)[out["video"]] == ["en"]


@pytest.mark.parametrize("lang", ["pt-BR", "xx1", "", "names", "../en", "en,pl", "z" * 9999])
def test_a_language_that_is_none(folder_settings, films, lang):
    s, _ = folder_settings()
    before = tree(films)
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language=lang)["code"] == "bad_language"
    assert tree(films) == before


def test_a_folder_of_a_library_server_is_left_alone(folder_settings, films):
    s, _ = folder_settings({"/json": state("stash")})
    before = tree(films)
    assert call(s, "request_subtitles", path="noir/clip.mkv",
                language="en")["code"] == "other_library"
    assert tree(films) == before


def test_several_folders_must_be_named_and_may_be_offline(films, tmp_path):
    s = load(tmp_path, MCP_WORKER_URL="http://127.0.0.1:1",
             MCP_FOLDERS=f"films={films},nas={tmp_path / 'gone'}")
    args = {"path": "noir/clip.mkv", "language": "en"}
    assert call(s, "request_subtitles", **args)["code"] == "unknown_folder"
    assert call(s, "request_subtitles", folder="nas", **args)["code"] == "folder_unavailable"


# -- requests in Stash and Cove ---------------------------------------------

class FakeLibrary:
    """Stash and Cove with one video, 5, and its tags."""

    def __init__(self, tags=(), on=(), error=None):
        self.tags = {str(i): n for i, n in enumerate(tags, 1)}
        self.on, self.error, self.writes = set(on), error, []

    def _named(self, ids):
        return [{"id": i, "name": self.tags[i]} for i in sorted(ids)]

    def stash(self, body):
        if self.error:
            return {"errors": [self.error]}
        q, v = body["query"], body["variables"]
        if "tagCreate" in q:
            self.writes.append(v["i"])
            new = str(len(self.tags) + 1)
            self.tags[new] = v["i"]["name"]
            return {"data": {"tagCreate": {"id": new, "name": v["i"]["name"]}}}
        if "bulkSceneUpdate" in q:
            self.writes.append(v["i"])
            assert v["i"]["ids"] == ["5"] and v["i"]["tag_ids"]["mode"] == "ADD"
            self.on |= set(v["i"]["tag_ids"]["ids"])
            return {"data": {"bulkSceneUpdate": [{"id": "5"}]}}
        if "findScene(" in q:
            scene = {"id": "5", "title": "", "files": [{"path": "/data/clip.mkv"}],
                     "tags": self._named(self.on)} if v["id"] == "5" else None
            return {"data": {"findScene": scene}}
        assert q.startswith("query")
        return {"data": {"findTags": {"tags": self._named(self.tags)}}}

    def cove(self):
        def tags_find(body):
            items = [{"id": int(i), "name": n} for i, n in self.tags.items()]
            return {"items": items, "totalCount": len(items)}

        def create(body):
            self.writes.append(body)
            new = str(len(self.tags) + 1)
            self.tags[new] = body["name"]
            return {"id": int(new)}

        def bulk(body):
            self.writes.append(body)
            assert (body["ids"], body["tagMode"]) == ([5], "add")
            self.on |= {str(i) for i in body["tagIds"]}
            return {"updated": 1}

        def video(body):
            return {"id": 5, "title": None, "primaryFileId": 1,
                    "files": [{"id": 1, "path": "/data/clip.mkv"}],
                    "tags": [{"id": int(t["id"]), "name": t["name"]}
                             for t in self._named(self.on)]}
        return {"/api/videos/5": self.error or video, "/api/tags/find": tags_find,
                "/api/tags": create, "/api/videos/bulk": bulk}


@pytest.fixture(params=["stash", "cove"])
def library(request, tmp_path, web):
    def make(worker=None, error=None, env=None, **kw):
        kind = request.param
        lib = FakeLibrary(error=error, **kw)
        w = web(({"/graphql": lib.stash} if kind == "stash" else lib.cove())
                | {"/json": state(**{"library": kind} | (worker or {}))})
        s = load(tmp_path, MCP_WORKER_URL=w.url, **{
            f"{kind.upper()}_URL": w.url,
            "STASH_API_KEY" if kind == "stash" else "COVE_API_TOKEN": SECRET},
            **(env or {}))
        return s, lib, w
    return make


def names_on(lib):
    return sorted(lib.tags[i] for i in lib.on)


def test_a_request_adds_a_tag_and_keeps_the_others(library):
    s, lib, _ = library(tags=["blue", "subs:pl", "subs:failed"], on=["1", "3"])
    out = call(s, "request_subtitles", id="5", language="pl")
    assert (out["added"], out["tag"], out["title"]) == (True, "subs:pl", "clip.mkv")
    assert names_on(lib) == ["blue", "subs:failed", "subs:pl"]
    assert len(lib.writes) == 1


def test_a_tag_that_is_missing_is_created(library):
    s, lib, _ = library(tags=["blue"], on=["1"])
    assert call(s, "request_subtitles", id=5, language="auto")["tag"] == "subs:auto"
    out = call(s, "request_subtitles", id=5, language="fr")
    assert "new tag" in out["note"]
    lib.on.discard(max(lib.on))
    assert names_on(lib) == ["blue", "subs:auto"]


def test_another_spelling_of_the_same_language_is_used(library):
    s, lib, _ = library(tags=["Subs:eng"])
    assert call(s, "request_subtitles", id=5, language="en")["tag"] == "Subs:eng"
    assert not call(s, "request_subtitles", id=5, language="en")["added"]
    assert len(lib.tags) == 1 and len(lib.writes) == 1


def test_a_limited_worker_is_respected(library):
    s, lib, _ = library(tags=["subs:de"], env={"REQUEST_TAGS": "subs:en,subs:eng"})
    assert call(s, "request_subtitles", id=5, language="de")["code"] == "not_accepted"
    assert lib.writes == []
    assert call(s, "request_subtitles", id=5, language="en")["tag"] == "subs:en"
    s, lib, _ = library(tags=["subs:de"], env={"IGNORE_TAGS": "subs:de,subs:fr"})
    for lang in ("de", "fr"):
        assert call(s, "request_subtitles", id=5, language=lang)["code"] == "not_accepted"
    assert lib.writes == []


def test_a_tag_the_worker_does_not_list_is_said(library):
    s, _, _ = library(tags=["subs:de"], worker={"request_tags": ["subs:en"]})
    assert "does not list subs:de" in call(s, "request_subtitles", id=5, language="de")["note"]


@pytest.mark.parametrize("video,code", [
    ("6", "not_found"), ("abc", "bad_id"), ("5/../6", "bad_id"), ("", "bad_id"),
    ("-5", "bad_id"), ("9" * 5000, "bad_id"), ("٥", "bad_id")])
def test_a_video_that_is_none(library, video, code):
    s, lib, _ = library(tags=["subs:en"])
    assert call(s, "request_subtitles", id=video, language="en")["code"] == code
    assert lib.writes == []


def test_a_worker_for_another_library(library, web, tmp_path):
    s, lib, _ = library(tags=["subs:en"], worker={"library": "folder"})
    assert call(s, "request_subtitles", id=5, language="en")["code"] == "other_library"
    assert lib.writes == []


def test_a_paused_worker_is_said(library):
    s, _, _ = library(tags=["subs:en"], worker={"paused": True})
    assert call(s, "request_subtitles", id=5, language="en")["worker"].startswith("paused")


def test_a_library_that_is_off(tmp_path):
    for kind in ("STASH_URL", "COVE_URL"):
        s = load(tmp_path, MCP_WORKER_URL="http://127.0.0.1:1", **{kind: "http://127.0.0.1:1"})
        assert call(s, "request_subtitles", id=5,
                    language="en")["code"] == "library_unreachable"


# -- all of them ------------------------------------------------------------

def test_looking_changes_nothing(folder_settings, films):
    s, w = folder_settings({"/json": state(), "/history": [entry(1)]})
    before = tree(films)
    drive(s, ("worker_status", {}), ("recent_results", {}))
    assert tree(films) == before
    assert {(m, p) for m, p, *_ in w.seen} == {("GET", "/json"), ("GET", "/history")}


def test_no_secret_comes_back(tmp_path, web):
    basic = base64.b64encode(f"mcp:{SECRET}".encode()).decode()
    leak = f"key {SECRET} at http://user:{SECRET}@llm.test/?key={SECRET}"
    s = load(tmp_path, MCP_WORKER_PASSWORD=SECRET, STASH_API_KEY=SECRET,
             LLM_API_KEY=SECRET, **dict.fromkeys(("MCP_WORKER_URL", "STASH_URL"), web({
                 "/json": state("stash", held=[{"why": leak}], health={
                     "LLM": {"ok": False, "detail": leak}}),
                 "/history": [entry(1, summary=leak)],
                 "/graphql": {"errors": [leak]}}).url))
    results = drive(s, ("worker_status", {}), ("recent_results", {}),
                    ("request_subtitles", {"id": 5, "language": "en"}))
    assert results[2].structured_content["error"]["code"] == "library_refused"
    for r in results:
        assert SECRET not in r.model_dump_json() and basic not in r.model_dump_json()


def test_a_short_password_does_not_garble_answers(tmp_path, web):
    w = web({"/history": [entry(1, title="a banana")]})
    s = load(tmp_path, MCP_WORKER_URL=w.url, MCP_WORKER_PASSWORD="a")
    assert call(s, "recent_results")["results"][0]["title"] == "a banana"


def test_endless_and_broken_text_is_cut(tmp_path, web):
    w = web({"/history": [entry(1, title="x" * 10**6, summary="bad \ud800 name")]})
    row = call(load(tmp_path, MCP_WORKER_URL=w.url), "recent_results")["results"][0]
    assert len(row["title"]) < 5000 and row["summary"] == "bad \\ud800 name"


@pytest.mark.parametrize("args", [
    {"limit": 0}, {"offset": -1}, {"limit": "many"}, {"dry_run": True}, {"limit": None}])
def test_wrong_arguments_have_a_code_too(tmp_path, args):
    assert call(load(tmp_path), "recent_results", **args)["code"] == "bad_arguments"


def test_a_crash_is_an_answer_without_its_text(tmp_path, monkeypatch):
    def boom(settings):
        raise RuntimeError(SECRET)
    monkeypatch.setattr(mcp_server, "worker_status", boom)
    out = call(load(tmp_path), "worker_status")
    assert out["code"] == "internal" and SECRET not in out["message"]


def test_two_calls_at_once(tmp_path, web):
    both = threading.Barrier(2, timeout=20)

    def answer(body):
        both.wait()         # Broken unless the two are in flight together.
        return state()
    s = load(tmp_path, MCP_WORKER_URL=web({"/json": answer}).url)

    async def go():
        async with Client(mcp_server.new_server(s)) as c:
            return await asyncio.gather(*(c.call_tool("worker_status", {})
                                          for _ in range(2)))
    assert [r.is_error for r in asyncio.run(go())] == [False, False]


def test_a_call_given_up_on_writes_nothing_later(folder_settings, films, monkeypatch):
    entered, release, done = (threading.Event() for _ in range(3))
    find, request = mcp_server.find_video, mcp_server.request_marker

    def slow(*args):
        entered.set()
        release.wait(20)
        return find(*args)

    def noted(*args):
        try:
            return request(*args)
        finally:
            done.set()
    monkeypatch.setattr(mcp_server, "find_video", slow)
    monkeypatch.setattr(mcp_server, "request_marker", noted)
    monkeypatch.setattr(mcp_server, "_worker_note", lambda s: (None, "running"))
    monkeypatch.setattr(mcp_server, "CALL_TIMEOUT", 2)
    s, _ = folder_settings()
    before = tree(films)
    out = call(s, "request_subtitles", path="noir/clip.mkv", language="en")
    assert out["code"] == "timeout" and entered.is_set()
    release.set()
    assert done.wait(20)
    assert tree(films) == before


def test_a_client_that_cancels_gets_no_later_write(folder_settings, films, monkeypatch):
    entered, release, done = (threading.Event() for _ in range(3))
    find = mcp_server.find_video

    def slow(*args):
        entered.set()
        release.wait(20)
        try:
            return find(*args)
        finally:
            done.set()
    monkeypatch.setattr(mcp_server, "find_video", slow)
    s, _ = folder_settings()
    before = tree(films)

    async def go():
        async with Client(mcp_server.new_server(s)) as c:
            t = asyncio.create_task(c.call_tool(
                "request_subtitles", {"path": "noir/clip.mkv", "language": "en"}))
            assert await asyncio.to_thread(entered.wait, 20)
            t.cancel()
            await asyncio.gather(t, return_exceptions=True)
            # The server goes on.
            assert not (await c.call_tool("worker_status", {})).is_error
            release.set()
            assert await asyncio.to_thread(done.wait, 20)
    asyncio.run(go())
    assert tree(films) == before


@pytest.mark.parametrize("when", ["looking", "creating"])
def test_a_stopped_call_does_not_tag(tmp_path, when):
    s = load(tmp_path, STASH_URL="http://stash.test", MCP_WORKER_URL="http://127.0.0.1:1")
    stop, tagged, created = threading.Event(), [], []

    class Stash:
        def find_scene(self, scene_id):
            if when == "looking":
                stop.set()
            return {"id": "5", "title": "t", "files": [], "tags": []}

        def find_tags_matching(self, pattern):
            return []

        def find_or_create_tag(self, name):
            created.append(name)
            stop.set()
            return "9"

        def add_scene_tags(self, *args):
            tagged.append(args)
    with pytest.raises(mcp_server.Failure) as e:
        mcp_server.request_tag(s, 5, "en", stop, client=Stash())
    assert (e.value.code, tagged) == ("cancelled", [])
    assert created == ([] if when == "looking" else ["subs:en"])


def test_requests_go_one_at_a_time_within_one_time_limit(
        folder_settings, monkeypatch):
    inside, most = [], []

    def slow(settings, *args):
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.1)
        inside.pop()
        return {}
    monkeypatch.setattr(mcp_server, "request_marker", slow)
    s, _ = folder_settings()
    args = {"path": "noir/clip.mkv", "language": "en"}

    async def go(n):
        async with Client(mcp_server.new_server(s)) as c:
            return await asyncio.gather(*(c.call_tool("request_subtitles", args)
                                          for _ in range(n)))
    asyncio.run(go(4))
    assert most == [1] * 4
    stuck = threading.Event()
    monkeypatch.setattr(mcp_server, "request_marker", lambda *a: stuck.wait(30))
    monkeypatch.setattr(mcp_server, "CALL_TIMEOUT", 1)
    start = time.monotonic()
    out = asyncio.run(go(6))
    # In turn they would take six seconds.
    assert time.monotonic() - start < 4
    assert {r.structured_content["error"]["code"] for r in out} == {"timeout"}
    stuck.set()


def test_an_error_code_survives_any_password(tmp_path, web):
    w = web({"/json": 401})
    for pw in ("password", "r"):
        s = load(tmp_path, MCP_WORKER_URL=w.url, MCP_WORKER_PASSWORD=pw)
        assert call(s, "worker_status")["code"] == "wrong_password"


@pytest.mark.parametrize("kind", ["stash", "cove"])
def test_a_key_is_not_cut_in_half_before_it_is_hidden(tmp_path, web, kind):
    key = "KEYSTART" + "k" * 80
    routes = {}
    w = web(routes)
    s = load(tmp_path, MCP_WORKER_URL="http://127.0.0.1:1",
             **{f"{kind.upper()}_URL": w.url,
                "STASH_API_KEY" if kind == "stash" else "COVE_API_TOKEN": key})
    for pad in range(200, 620, 20):
        text = "x" * pad + key
        routes["/graphql"] = {"errors": [text]}

        def refuse(body, text=text):
            return text.encode()
        routes["/api/videos/5"] = refuse
        r = drive(s, ("request_subtitles", {"id": 5, "language": "en"}))[0]
        assert "KEYSTART" not in r.model_dump_json()


def test_an_error_is_cut_after_its_secrets_are_hidden():
    r = mcp_server._error("x", "x" * 580 + SECRET + "y" * 600, [SECRET])
    assert SECRET[:6] not in r.model_dump_json()


@pytest.mark.parametrize("make", ["stash", "cove"])
def test_the_clients_hide_the_key_before_they_cut(monkeypatch, make):
    import io
    import urllib.error

    from scriptorium import cove, stash
    from scriptorium.opener import OPENER
    key = "KEYSTART" + "k" * 80

    def fail(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 500, "no", {},
                                     io.BytesIO(b"x" * 380 + key.encode()))
    monkeypatch.setattr(OPENER, "open", fail)
    with pytest.raises((stash.StashError, cove.CoveError)) as e:
        if make == "stash":
            stash.Client("http://s.test", key).execute("{ x }")
        else:
            cove.Client("http://c.test", key).request("GET", "/x")
    assert "KEYSTART" not in str(e.value)


# -- the real command -------------------------------------------------------

def command(tmp_path, *args, **env):
    keep = {k: v for k, v in os.environ.items() if k.upper() in (
        "PATH", "SYSTEMROOT", "TEMP", "TMP", "COMSPEC", "LD_LIBRARY_PATH")}
    home = {k: str(tmp_path) for k in (
        "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME")}
    return ([sys.executable, "-m", "scriptorium", *args], keep | home | env)


def test_over_stdio(tmp_path, web, films):
    w = web({"/json": state(), "/history": []})
    argv, env = command(tmp_path, "mcp", MCP_WORKER_URL=w.url, MCP_FOLDERS=f"films={films}")

    async def go():
        params = StdioServerParameters(command=argv[0], args=argv[1:], env=env, cwd=ROOT)
        async with Client(params) as c:
            assert [t.name for t in (await c.list_tools()).tools] == list(mcp_server.TOOLS)
            r = await c.call_tool("request_subtitles",
                                  {"path": "noir/clip.mkv", "language": "en"})
            assert not r.is_error
    asyncio.run(go())
    assert (films / "noir" / "clip.mkv.subs.en").exists()


HELLO = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
        "protocolVersion": "2025-06-18", "capabilities": {},
        "clientInfo": {"name": "t", "version": "1"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"}]


def test_stdout_is_only_protocol_and_closing_stops_it_even_when_stuck(tmp_path, web):
    asked, release = threading.Event(), threading.Event()

    def never(body):
        asked.set()
        release.wait(60)
        return state()
    argv, env = command(tmp_path, "mcp", MCP_WORKER_URL=web({"/json": never}).url)
    p = subprocess.Popen(argv, env=env, cwd=ROOT, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        for m in (*HELLO, {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                "name": "worker_status", "arguments": {}}}):
            p.stdin.write(json.dumps(m) + "\n")
        p.stdin.write("not json\n")
        p.stdin.flush()
        assert asked.wait(30)
        start = time.monotonic()
        out, _ = p.communicate(timeout=30)
        # The worker's own timeout would be ten seconds.
        assert time.monotonic() - start < 8
        assert p.returncode == 0
        lines = [json.loads(line) for line in out.splitlines()]
        assert lines and all(m["jsonrpc"] == "2.0" for m in lines)
    finally:
        release.set()
        p.kill()


@pytest.mark.skipif(os.name == "nt", reason="no Ctrl-C for one process there")
def test_one_ctrl_c_is_enough(tmp_path):
    argv, env = command(tmp_path, "mcp")
    p = subprocess.Popen(argv, env=env, cwd=ROOT, stdin=subprocess.PIPE,
                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        p.stdin.write(json.dumps(HELLO[0]) + "\n")
        p.stdin.flush()
        assert json.loads(p.stdout.readline())["id"] == 1
        p.send_signal(2)
        assert p.wait(20) == 130
    finally:
        p.kill()
        p.communicate()


def test_bad_settings_stop_it_with_a_reason_on_stderr(tmp_path):
    argv, env = command(tmp_path, "mcp", MCP_FOLDERS="films")
    r = subprocess.run(argv, env=env, cwd=ROOT, capture_output=True, text=True,
                       stdin=subprocess.DEVNULL, timeout=60, check=False)
    assert (r.returncode, r.stdout) == (2, "") and "MCP_FOLDERS" in r.stderr


def test_without_the_extra_it_says_how_to_get_it(monkeypatch, capsys):
    from scriptorium import __main__ as entry_point
    monkeypatch.setitem(sys.modules, "scriptorium.mcp_server", None)
    monkeypatch.delattr("scriptorium.mcp_server")
    monkeypatch.delenv("SCRIPTORIUM_CONTAINER", raising=False)
    assert entry_point.main(["mcp"]) == 2
    out = capsys.readouterr()
    assert out.out == "" and "anastylosis-scriptorium[mcp]" in out.err
