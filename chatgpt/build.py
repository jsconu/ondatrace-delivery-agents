"""Build a reproducible ChatGPT preview with Python 3.10+."""
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
NAME = "ondatrace-delivery-agents"
DESCRIPTION = "Review supplied project records and approved portfolio summaries for cross-project dependencies, delivery risk, conflicting forecasts, decision requests and evidence-backed status reports."


def build(out):
    body = (HERE / "instructions.md").read_text(encoding="utf-8")
    files = {"LICENSE": (ROOT / "LICENSE").read_bytes()}
    base = ROOT / "plugin/skills/ondatrace-shared-memory/resources/agents"
    files["references/files.md"] = (HERE / "files.md").read_bytes()
    for method in "contract capture discover risk decisions status insights follow-ups reports".split():
        text = (base / f"{method}.md").read_text(encoding="utf-8")
        text = text.replace("resources/files.md", "references/files.md")
        text = text.replace("the leader's Claude", "the authorized portfolio reviewer")
        if "Claude" in text or f"{method}.md" not in body:
            raise ValueError(f"Check routing for {method}")
        files[f"references/agents/{method}.md"] = text.encode()

    files["scripts/continuity.py"] = (HERE / "continuity.py").read_bytes()
    files["references/continuity.md"] = (HERE / "continuity.md").read_bytes()
    files["SKILL.md"] = f"---\nname: {NAME}\ndescription: {DESCRIPTION}\n---\n\n{body}".encode()
    out.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(out, "w") as archive:
        for path, data in sorted(files.items()):
            entry = ZipInfo(f"{NAME}/{path}")
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, data, compress_type=ZIP_DEFLATED)
    return out


if __name__ == "__main__":
    print(build(HERE / f"{NAME}.zip"))

