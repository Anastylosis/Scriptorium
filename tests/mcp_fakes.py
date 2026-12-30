"""A worker, a Stash and a Cove for the tests of `scriptorium mcp`."""

import asyncio
import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl

from mcp import Client

from scriptorium import mcp_server

SECRET = "marker-secret-7f3a"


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
                    answer = answer(dict(parse_qsl(body)) if "urlencoded" in (
                        self.headers.get("Content-Type") or "")
                        else json.loads(body) if body else None)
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


def state(library="folder", **more):
    return {"status": "idle", "paused": False, "library": library,
            "version": "1.2.0", "started": 1.7e9, "next_poll": 1.7e9 + 60,
            "queue": 0, "upcoming": [], "held_count": 0, "held": [],
            "request_tags": [], "health": {}, "update": None, "scene": None} | more


def entry(n, ok=True, **more):
    return {"at": "2026-01-01T10:00:00+0000", "id": str(n), "title": f"clip {n}",
            "path": f"/media/clip{n}.mkv", "ok": ok, "summary": "en: made",
            "library": "folder", "asked": []} | more


def worker_says(**values):
    """/settings.json of a worker with these settings."""
    values = {"WATCH_LANGS": "auto", "REGENERATE": "never", "DRY_RUN": "off",
              "LLM_URL": "http://llm.test", "MODEL": "large-v3-turbo",
              "TRANSLATE_MODEL": "not set"} | values
    return {"settings": [{"group": "g", "name": n, "value": v, "changed": False}
                         for n, v in values.items()]}


def load(tmp_path, **env):
    return mcp_server.load(env=env, path=tmp_path / "none.env")


def drive(settings, *calls):
    """Results of calls [(tool, arguments)], in order. An argument may be a
    function of the results so far."""
    async def go():
        out = []
        async with Client(mcp_server.new_server(settings)) as c:
            for name, args in calls:
                out.append(await c.call_tool(name, {
                    k: v(*out) if callable(v) else v for k, v in args.items()}))
        return out
    return asyncio.run(go())


def answer(result):
    data = result.structured_content
    assert json.loads(result.content[0].text) == data
    assert result.is_error == ("error" in data)
    return data["error"] if result.is_error else data


def call(settings, name, **args):
    return answer(drive(settings, (name, args))[0])


def tree(root):
    return {str(p.relative_to(root)): (p.read_bytes() if p.is_file() else None)
            for p in Path(root).rglob("*")}


class FakeLibrary:
    """Stash and Cove. Without `videos`, one video, 5, with the tags in `on`."""

    def __init__(self, tags=(), on=(), error=None, videos=None):
        self.tags = {str(i): n for i, n in enumerate(tags, 1)}
        self.error, self.writes = error, []
        self.videos = {str(i): {"title": "", "path": f"/data/clip{i}.mkv", "on": (),
                                "captions": ()} | v
                       for i, v in (videos or {5: {"path": "/data/clip.mkv",
                                                   "on": on}}).items()}
        for v in self.videos.values():
            v["on"] = {self._id(t) for t in v["on"]}

    def _id(self, tag):
        return next((i for i, n in self.tags.items() if n == tag), tag)

    @property
    def on(self):
        return self.videos["5"]["on"]

    def names(self, video):
        return sorted(self.tags[i] for i in self.videos[str(video)]["on"])

    def _named(self, ids):
        return [{"id": i, "name": self.tags[i]} for i in sorted(ids)]

    def _new_tag(self, name):
        new = str(len(self.tags) + 1)
        self.tags[new] = name
        return new

    def _change(self, ids, tag_ids, mode):
        there = [self.videos[str(i)] for i in ids if str(i) in self.videos]
        for v in there:
            v["on"] = (v["on"] | tag_ids if mode.lower() == "add" else v["on"] - tag_ids)
        return len(there)

    def _scene(self, i):
        v = self.videos.get(i)
        return v and {"id": i, "title": v["title"],
                      "files": [{"path": v["path"], "duration": 600.0}],
                      "tags": self._named(v["on"]),
                      "captions": [{"language_code": c, "caption_type": "srt"}
                                   for c in v["captions"]] or None}

    def _found(self, text, path, tag_ids):
        return [i for i, v in self.videos.items()
                if text.lower() in (v["title"] + v["path"]).lower() and path(v["path"])
                and (not tag_ids or v["on"] & tag_ids)]

    def stash(self, body):
        if self.error:
            return {"errors": [self.error]}
        q, v = body["query"], body["variables"]
        if "tagCreate" in q:
            self.writes.append(v["i"])
            return {"data": {"tagCreate": {"id": self._new_tag(v["i"]["name"]),
                                           "name": v["i"]["name"]}}}
        if "bulkSceneUpdate" in q:
            self.writes.append(v["i"])
            self._change(v["i"]["ids"], set(v["i"]["tag_ids"]["ids"]),
                         v["i"]["tag_ids"]["mode"])
            return {"data": {"bulkSceneUpdate": [{"id": i} for i in v["i"]["ids"]]}}
        assert q.startswith("query")
        if "findScene(id: $id)" in q:
            return {"data": {"findScene": self._scene(v["id"])}}
        if ": findScene(" in q:
            return {"data": {f"s{i}": self._scene(i)
                             for i in re.findall(r's\d+: findScene\(id: "(\d+)"\)', q)}}
        if "findScenes(" in q:
            if "s" not in v:
                return {"data": {"findScenes": {"scenes": []}}}
            path = v["s"].get("path", {"value": ""})["value"]
            found = self._found(v["f"]["q"], lambda p: re.search(path, p),
                                set(v["s"].get("tags", {}).get("value", ())))
            size, page = v["f"]["per_page"], v["f"]["page"]
            return {"data": {"findScenes": {"count": len(found), "scenes": [
                self._scene(i) for i in found[size * (page - 1):size * page]]}}}
        return {"data": {"findTags": {"tags": self._named(self.tags)}}}

    def _video(self, i, full=True):
        v = self.videos[i]
        out = {"id": int(i), "title": v["title"] or None, "primaryFileId": 1,
               "files": [{"id": 1, "path": v["path"], "duration": 600.0}],
               "tags": [], "tagIds": [int(t) for t in v["on"]]}
        if full:
            out["tags"] = [{"id": int(t["id"]), "name": t["name"]}
                           for t in self._named(v["on"])]
            out["files"][0]["captions"] = [{"languageCode": c, "captionType": "srt"}
                                           for c in v["captions"]]
        return out

    def cove(self):
        def tags_find(body):
            items = [{"id": int(i), "name": n} for i, n in self.tags.items()]
            return {"items": items, "totalCount": len(items)}

        def create(body):
            self.writes.append(body)
            return {"id": int(self._new_tag(body["name"]))}

        def bulk(body):
            self.writes.append(body)
            return {"updated": self._change(body["ids"], {str(i) for i in body["tagIds"]},
                                            body["tagMode"])}

        def find(body):
            f, o = body["findFilter"], body["objectFilter"]
            path = o.get("pathCriterion", {"value": ""})["value"]
            found = self._found(
                f.get("q", ""), lambda p: path in p,
                {str(t) for t in o.get("tagsCriterion", {}).get("value", ())})
            size, page = f["perPage"], f["page"]
            return {"totalCount": len(found), "items": [
                self._video(i, full=False) for i in found[size * (page - 1):size * page]]}

        class Routes(dict):
            def get(routes, path, default=None):
                i = path.removeprefix("/api/videos/")
                if i in self.videos:
                    return self.error or self._video(i)
                return super().get(path, default)
        return Routes({"/api/tags/find": tags_find, "/api/tags": create,
                       "/api/videos/bulk": bulk, "/api/videos/find": find})
