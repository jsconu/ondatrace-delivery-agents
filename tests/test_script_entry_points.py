"""Scripts the runbooks tell an operator to run as `python scripts/<name>.py` must at least start.

Running a file that way puts scripts/ -- not the repository root -- first on the import path, and
webapp/ is not part of the installed package, so a script that imports webapp crashes before doing
anything unless it adds the root itself. pilot_preflight.py (the gate before inviting any pilot user)
shipped with exactly that crash. Each script is started in a fresh interpreter with only its imports
executed, so nothing touches a database or a vendor API.
"""

import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]

_IMPORT_ONLY = """
import ast, sys
path = sys.argv[1]
tree = ast.parse(open(path, encoding="utf-8").read())
keep = [n for n in tree.body if isinstance(n, (ast.Import, ast.ImportFrom, ast.Assign, ast.If))
        and not (isinstance(n, ast.If) and "__main__" in ast.unparse(n.test))]
exec(compile(ast.Module(body=keep, type_ignores=[]), path, "exec"), {"__file__": path, "__name__": "check"})
"""


@pytest.mark.parametrize("script", [
    "demo_walkthrough.py", "pilot_preflight.py", "railway_predeploy.py", "seed_demo.py",
    "seed_discovery_demo.py",
])
def test_script_imports_when_run_from_the_scripts_directory(script):
    path = REPO_ROOT / "scripts" / script
    # `python -c` run from inside scripts/ puts scripts/ first on sys.path, as `python scripts/<name>.py` does.
    result = subprocess.run(
        [sys.executable, "-c", _IMPORT_ONLY, str(path)], cwd=path.parent, capture_output=True, text=True,
    )
    assert result.returncode == 0, result.stderr
