"""llm/ is read by models that act on it, so what it names must exist."""

import json
import re
from pathlib import Path

from scriptorium import cli

ROOT = Path(__file__).parent.parent
SKILL = ROOT / "llm" / "skills" / "scriptorium" / "SKILL.md"
FILES = [p for p in (ROOT / "llm").rglob("*") if p.suffix in (".md", ".json")]


def code(path):
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".json":
        json.loads(text)
        return text
    fences = re.findall(r"```[a-z]*\n(.*?)```", text, re.DOTALL)
    rest = re.sub(r"```.*?```", "", text, flags=re.DOTALL)
    return "\n".join(fences + re.findall(r"`([^`\n]+)`", rest))


def test_flags_exist():
    known = set(cli.parser()._option_string_actions)
    used = {f for p in FILES for f in re.findall(r"(?<![\w-])--[a-z][a-z-]*", code(p))}
    assert {"--once", "--lang", "--init"} <= used
    assert used <= known


def test_settings_exist():
    documented = "".join((ROOT / "docs" / name).read_text(encoding="utf-8")
                         for name in ("configuration.md", "mcp.md"))
    used = {s for p in FILES for s in re.findall(r"\b[A-Z]{3,}(?:_[A-Z]+)*\b", code(p))}
    used -= {"SKILL", "HOST", "POST"}
    assert "HTTP_PORT" in used
    assert [s for s in sorted(used) if f"`{s}`" not in documented] == []


def test_tools_exist():
    from scriptorium import mcp_server
    tools = {*mcp_server.TOOLS, *(t for g in mcp_server.GROUPS.values() for t in g)}
    used = set(re.findall(r"`([a-z]+_[a-z_]+)`", SKILL.read_text(encoding="utf-8")))
    used -= {"preview_id", "by_hand", "worker_too_old"}
    assert {"find_videos", "request_many"} <= used <= tools


def test_pages_exist():
    status = (ROOT / "scriptorium" / "status.py").read_text(encoding="utf-8")
    for page in ("/json", "/history", "/healthz"):
        assert f"`{page}`" in SKILL.read_text(encoding="utf-8")
        assert f'"{page}"' in status


def test_links_lead_somewhere():
    prefix = "https://github.com/Anastylosis/Scriptorium/blob/master/"
    for p in FILES:
        text = p.read_text(encoding="utf-8")
        for path in re.findall(re.escape(prefix) + r"([\w./-]+\.md)", text):
            assert (ROOT / path).is_file(), path
        if p.suffix == ".md":
            for path in re.findall(r"\]\((?!https?:)([^)#]+)\)", text):
                assert (p.parent / path).exists(), path


def test_header():
    lines = SKILL.read_text(encoding="utf-8").split("\n")
    assert (lines[0], lines[1], lines[3]) == ("---", f"name: {SKILL.parent.name}", "---")
    assert lines[2].startswith("description: ")
    assert len(lines[2]) <= 1024
    assert not set("<>") & set(lines[2])
