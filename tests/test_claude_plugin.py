"""The plugin folder the Claude directory installs: complete, and as limited as its README says."""

import json
import re
from pathlib import Path

PLUGIN = Path(__file__).resolve().parent.parent / "plugin"
SKILL = PLUGIN / "skills" / "ondatrace-shared-memory"
TEXT = [p for p in PLUGIN.rglob("*") if p.suffix in (".md", ".json")]


def read(path):
    return path.read_text(encoding="utf-8")


def test_manifest():
    manifest = json.loads(read(PLUGIN / ".claude-plugin" / "plugin.json"))
    assert manifest["name"] == "ondatrace-delivery-agents"  # the directory treats the name as permanent
    for key in ("version", "description", "author", "license"):
        assert manifest[key]
    for name in ("README.md", "PRIVACY.md", "LICENSE"):
        assert (PLUGIN / name).is_file()


def test_every_file_the_skill_names_exists():
    for path in SKILL.rglob("*.md"):
        for name in re.findall(r"resources/[\w/-]+\.(?:md|html)", read(path)):
            assert (SKILL / name).is_file(), f"{path.name} names {name}"


def test_no_code_files():
    kinds = {p.suffix for p in PLUGIN.rglob("*") if p.is_file() and p.name not in ("LICENSE", "icon.png")}
    assert kinds == {".md", ".json"}


def test_nothing_installs_or_schedules():
    installs = re.compile(r"\b(npx|uvx|pipx|bunx|pip3? install|npm install|curl|wget|git clone)\b|@latest")
    for path in TEXT:
        assert not installs.search(read(path)), path
    instructions = "".join(read(p) for p in SKILL.rglob("*.md")).lower()
    assert "don't create scheduled tasks" in instructions
    assert instructions.count("scheduled task") == 1
    assert "scheduled run" not in instructions
