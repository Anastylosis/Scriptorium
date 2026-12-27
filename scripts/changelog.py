"""Print a release's section of CHANGELOG.md, for release.yml.

    python scripts/changelog.py v1.2.3
    python scripts/changelog.py --links README.md v1.2.3

Fails when the tag has no section or an empty one, so that a release cannot go
out without saying what changed. With --links it instead rewrites a file's links
into the repository, for a page that cannot resolve them.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REPO = "https://github.com/Anastylosis/Scriptorium"


def section(text, tag):
    """The text under "## <tag>", or "" without one."""
    m = re.search(rf"^## {re.escape(tag)}(?: [^\n]*)?$(.*?)(?=^## |\Z)", text, re.MULTILINE | re.DOTALL)
    return m[1].strip() if m else ""


def links(text, tag):
    """Links into the repository, which a release page cannot resolve."""
    return re.sub(r"\]\((?!https?:|#)([^)\s]+)\)", rf"]({REPO}/blob/{tag}/\1)", text)


def unwrap(text):
    """GitHub shows every line break of a release page, so wrapped lines are joined."""
    out = []
    fenced = False
    for line in text.splitlines():
        fence = line.lstrip().startswith("```")
        starts = re.match(r"\s*([-*] |\d+\. |#|\||>)", line)
        if out and line.strip() and out[-1].strip() and not (
                fenced or fence or starts or re.match(r"\s*(#|\||```)", out[-1])):
            out[-1] += " " + line.strip()
        else:
            out.append(line)
        fenced ^= fence
    return "\n".join(out)


def main(argv):
    if len(argv) == 4 and argv[1] == "--links":
        path = Path(argv[2])
        path.write_text(links(path.read_text(encoding="utf-8"), argv[3]), encoding="utf-8")
        return 0
    if len(argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    tag = argv[1]
    notes = section((ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), tag)
    if not notes:
        print(f"::error::CHANGELOG.md has no section for {tag}: rename Unreleased before tagging", file=sys.stderr)
        return 1
    sys.stdout.reconfigure(encoding="utf-8")
    print(unwrap(links(notes, tag)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
