"""Run with python chatgpt/check.py from the repository root."""
from pathlib import Path
import tempfile
from zipfile import ZipFile

from test_continuity import check_continuity
from build import HERE, NAME, build


def check():
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        package = build(out / "test.zip")
        with ZipFile(HERE / f"{NAME}.zip") as shipped, ZipFile(package) as rebuilt:
            assert shipped.namelist() == rebuilt.namelist()
            for name in shipped.namelist():
                assert shipped.read(name) == rebuilt.read(name), name
        with ZipFile(package) as archive:
            assert archive.testzip() is None
            paths = archive.namelist()
            assert len(paths) == len(set(paths))
            assert all(p.startswith(NAME + "/") and ".." not in Path(p).parts for p in paths)
            assert [p for p in paths if p.endswith("/SKILL.md")] == [f"{NAME}/SKILL.md"]
            assert f"{NAME}/LICENSE" in paths
            archive.extractall(out)
        root = out / NAME
        check_continuity(root)
        instructions = (root / "SKILL.md").read_text(encoding="utf-8")
        assert instructions.startswith(f"---\nname: {NAME}\ndescription: ")
        assert "Claude" not in instructions
        agents = list((root / "references/agents").glob("*.md"))
        assert len(agents) == 9
        for agent in agents:
            assert agent.name in instructions
            text = agent.read_text(encoding="utf-8")
            assert "Claude" not in text
        assert (root / "references/files.md").is_file()
        assert "Silence" in (root / "references/agents/contract.md").read_text()
        assert "insufficient data" in (root / "references/agents/status.md").read_text()


if __name__ == "__main__":
    check()
    print(NAME, "passed")
