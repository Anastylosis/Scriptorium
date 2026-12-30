"""Fixtures of the tests of `scriptorium mcp`."""

import pytest
from mcp_fakes import SECRET, FakeLibrary, Web, load, state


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


@pytest.fixture(params=["stash", "cove"])
def library(request, tmp_path, web):
    def make(worker=None, error=None, env=None, routes=None, **kw):
        kind = request.param
        lib = FakeLibrary(error=error, **kw)
        lib.kind = kind
        mine = {"/graphql": lib.stash} if kind == "stash" else lib.cove()
        mine |= {"/json": state(**{"library": kind} | (worker or {}))} | (routes or {})
        w = web(mine)
        s = load(tmp_path, MCP_WORKER_URL=w.url, **{
            f"{kind.upper()}_URL": w.url,
            "STASH_API_KEY" if kind == "stash" else "COVE_API_TOKEN": SECRET},
            **(env or {}))
        return s, lib, w
    return make
