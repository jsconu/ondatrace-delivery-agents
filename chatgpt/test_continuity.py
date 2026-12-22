import json
import subprocess
import sys
import tempfile
from pathlib import Path


def check_continuity(root):
    with tempfile.TemporaryDirectory() as tmp:
        cwd = Path(tmp)
        cli = root.resolve() / "scripts/continuity.py"

        def execute(*args, ok=True):
            result = subprocess.run([sys.executable, "-I", str(cli), *args], cwd=cwd,
                                    capture_output=True, text=True)
            assert (result.returncode == 0) == ok, (args, result.stderr)
            return result.stdout

        def put(data):
            (cwd / "draft").write_text(json.dumps(data), encoding="utf-8")

        scope = ["--project", "portal"]
        data = {"format": "ondatrace-private-v1", "project": "portal", "revision": 1,
                "items": [{"id": "A", "basis": "promise", "summary": "May 14", "source": "PRIVATE-CANARY"}],
                "org": None}
        put(data)
        save = ["save", "draft", *scope, "--output"]
        execute(*save, "v1", ok=False)
        execute(*save, "v1", "--approved")
        assert json.loads(execute("read", "v1", *scope)) == data
        execute("read", "v1", "--project", "other", ok=False)
        execute(*save, "v1", "--approved", ok=False)
        update = [*save, "v2", "--approved", "--previous", "v1"]
        execute(*update, ok=False)
        data["revision"] = 2
        data["items"][0]["summary"] = "May 18"
        put(data)
        execute(*update, ok=False)
        data["items"][0]["summary"] = "May 14"
        data["items"].append({"id": "B", "basis": "forecast", "summary": "May 18", "source": "B1"})
        put(data)
        execute(*update)
        assert json.loads(execute("read", "v2", *scope)) == data
        packet = {"format": "ondatrace-handoff-v1", "project": "portal",
                  "audience": "Leads", "revision": 1, "summary": "Verify the delivery date"}
        dest = [*scope, "--revision", "1", "--audience", "Leads"]
        export = ["export", "draft", *dest, "--output", "share"]
        execute(*export, "--approved", ok=False)
        put(dict(packet, private="PRIVATE-CANARY"))
        execute(*export, "--approved", ok=False)
        put(packet)
        execute(*export, ok=False)
        execute(*export, "--approved")
        assert json.loads(execute("receive", "share", *dest)) == packet
        assert "PRIVATE-CANARY" not in (cwd / "share").read_text()
        execute("receive", "share", *dest[:-1], "Other", ok=False)
        execute("receive", "share", *scope, "--revision", "2", "--audience", "Leads", ok=False)
        execute("read", "share", *scope, ok=False)
