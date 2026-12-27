import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Dependabot's own rule for the file names it reads (docker_compose/file_fetcher.rb).
DEPENDABOT = re.compile(r"(docker-)?compose(-\w+)?(\.[\w-]+)?\.ya?ml", re.IGNORECASE)


def test_dependabot_sees_every_compose_example():
    files = sorted(ROOT.glob("*compose*.y*ml"))
    assert len(files) >= 3
    assert [f.name for f in files if not DEPENDABOT.search(f.name)] == []


def test_compose_examples_agree_on_the_ollama_version():
    tags = {tag for f in ROOT.glob("*compose*.y*ml")
            for tag in re.findall(r"ollama/ollama:(\S+)", f.read_text(encoding="utf-8"))}
    assert len(tags) == 1
