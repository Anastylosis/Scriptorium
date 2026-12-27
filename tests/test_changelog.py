"""The release page is a section of CHANGELOG.md, cut out by scripts/changelog.py."""

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("changelog", ROOT / "scripts" / "changelog.py")
changelog = importlib.util.module_from_spec(spec)
spec.loader.exec_module(changelog)

TEXT = """# Changelog

## Unreleased

- soon

## v1.10.0 (2027-01-02)

- ten

## v1.1.0 (2027-01-01)

One line
and its rest.

### New

- a point
  that wraps
- another

```sh
a
b
```
"""


def test_a_section_ends_at_the_next_and_is_not_another_versions():
    assert changelog.section(TEXT, "v1.10.0") == "- ten"
    assert changelog.section(TEXT, "v1.1.0").startswith("One line")
    assert changelog.section(TEXT, "v1.1") == ""
    assert changelog.section(TEXT, "v2.0.0") == ""


def test_wrapped_lines_are_joined_but_lists_and_code_are_kept():
    assert changelog.unwrap(changelog.section(TEXT, "v1.1.0")) == (
        "One line and its rest.\n\n### New\n\n- a point that wraps\n- another\n\n```sh\na\nb\n```")


def test_links_into_the_repository_name_the_tag():
    assert changelog.links("[a](docs/a.md#b) [c](https://c.test) [d](#d)", "v1.1.0") == (
        "[a](https://github.com/Anastylosis/Scriptorium/blob/v1.1.0/docs/a.md#b) [c](https://c.test) [d](#d)")


def test_a_tag_without_a_section_stops_the_release(capsys):
    assert changelog.main(["changelog.py", "v0.0.1"]) == 1
    assert "no section for v0.0.1" in capsys.readouterr().err


def test_the_real_changelog_has_the_first_stable_release(capsys):
    assert changelog.main(["changelog.py", "v1.0.0"]) == 0
    assert "### Before you upgrade" in capsys.readouterr().out


def test_links_of_a_file_are_rewritten_in_place(tmp_path):
    f = tmp_path / "README.md"
    f.write_text("[a](docs/a.md#b) [c](https://x.test/) [d](#here) – é\n", encoding="utf-8")
    assert changelog.main(["changelog.py", "--links", str(f), "v1.2.3"]) == 0
    assert f.read_text(encoding="utf-8") == (
        f"[a]({changelog.REPO}/blob/v1.2.3/docs/a.md#b) [c](https://x.test/) [d](#here) – é\n")
