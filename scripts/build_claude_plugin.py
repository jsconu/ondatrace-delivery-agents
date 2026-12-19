"""Rebuild plugin/skills from the shared-memory skill: python scripts/build_claude_plugin.py <path to skill>

The skill's source is ai-skills/shared-memory/ondatrace-shared-memory in jsconu/Ondatrace-Overview. The Claude
directory installs only the plugin folder, so a copy is committed here. The copy differs from the source on purpose:

- It never mentions setting up scheduled tasks, and tells Claude not to create them.
- resources/setup.md is written for people who installed from the directory (scripts/claude_plugin_setup.md).
- FEEDBACK.md is left out.
- resources/dashboard.html is left out, because the directory accepts code files only from Verified organizations.
  Dashboards are snapshots in the chat instead (scripts/claude_plugin_views.md).

Each edit must match the source exactly once, so a change there stops the build instead of slipping through.
plugin.json, README.md and PRIVACY.md in plugin/ are written by hand.
"""

from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PLUGIN = ROOT / "plugin"
NAME = "ondatrace-shared-memory"
LEFT_OUT = ("FEEDBACK.md", "resources/dashboard.html")

ON_REQUEST = """- **Work only when asked.** Don't create scheduled tasks or other automations. Don't contact Ondatrace, write to
  source systems, send messages or delete files.
"""

A8 = """### A8. Agree the weekly rhythm

Suggest a regular time before the leadership meeting when the leader opens a chat and says "Collect what my PMs shared
and update the portfolio graph."
"""

VIEWS = (ROOT / "scripts" / "claude_plugin_views.md").read_text(encoding="utf-8").replace("\r\n", "\n")

# (file, pattern, replacement)
EDITS = [
    ("SKILL.md", r"- Installing the skill: resources/setup\.md\.", "- Getting started: resources/setup.md."),
    ("SKILL.md", r"- Before building a dashboard or portfolio view: resources/views\.md.*?\n",
     "- Before building a dashboard or portfolio view, or changing an item from one: resources/views.md. Apply saved\n"
     "  dispositions on every review.\n"),
    ("SKILL.md", r"- \*\*Scheduled runs read and draft; people approve\.\*\*.*?(?=- \*\*Be honest about coverage)", ON_REQUEST),
    ("SKILL.md", r"## Scheduled runs\n.*?(?=## For a project manager\n)", ""),
    ("resources/views.md", r"as an artifact in the chat \(an HTML page\)", "in the chat"),
    ("resources/views.md", r"## Dashboard protocol\n.*\Z", VIEWS),
    ("resources/onboarding.md", r"### A8\. Schedule the weekly collection\n.*?(?=\n### A9\.)", A8),
    ("resources/onboarding.md", r"how to install the skill from\nresources/setup\.md, and to start with",
     "that they use this same plugin, and to start\nwith"),
    ("resources/onboarding.md", r"6\. Help them set up their weekday morning scheduled task.*?filled in\.",
     '6. Suggest they start the day by saying "Run my morning review" with their folder link.'),
]


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def build(source: Path, out: Path = PLUGIN) -> Path:
    skill = out / "skills" / NAME
    shutil.rmtree(skill, ignore_errors=True)
    for path in sorted(source.rglob("*")):
        name = path.relative_to(source).as_posix()
        if not path.is_file() or name in LEFT_OUT:
            continue
        body = text(path)
        if name == "resources/setup.md":
            body = text(ROOT / "scripts" / "claude_plugin_setup.md")
        for target, pattern, replacement in EDITS:
            if target == name:
                body, count = re.subn(pattern, lambda _: replacement, body, flags=re.S)
                if count != 1:
                    raise SystemExit(f"{name}: expected one match, found {count}: {pattern[:60]}")
        (skill / name).parent.mkdir(parents=True, exist_ok=True)
        (skill / name).write_text(body, encoding="utf-8", newline="\n")
    shutil.copyfile(skill / "LICENSE", out / "LICENSE")
    return skill


if __name__ == "__main__":
    if len(sys.argv) != 2 or not (Path(sys.argv[1]) / "SKILL.md").is_file():
        raise SystemExit(__doc__)
    print(f"updated {build(Path(sys.argv[1]))}")
