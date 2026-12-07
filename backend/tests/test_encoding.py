"""Project files are UTF-8 whatever the system's default encoding (cp1252 on Windows)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[2] / "examples" / "home"

SCRIPT = """
import asyncio, sys
from pathlib import Path
from wirefly.project import Project
from wirefly.registry import default_registry
assert sys.getfilesystemencoding() and __import__("locale").getpreferredencoding(False).lower() in ("ascii", "ansi_x3.4-1968"), __import__("locale").getpreferredencoding(False)
p = Project(Path(sys.argv[1]), default_registry())
tabs = p.load_flows()
assert any("\\u00b0" in str(t) or "\\u2014" in str(t) for t in tabs), "the example has non-ASCII text"
p.save_flows(tabs)
print("ok", len(tabs))
"""


def test_project_loads_and_saves_with_an_ascii_default_encoding(tmp_path: Path) -> None:
    project = tmp_path / "home"
    shutil.copytree(EXAMPLE, project)
    env = {**os.environ, "LC_ALL": "C", "LANG": "C", "PYTHONCOERCECLOCALE": "0", "PYTHONUTF8": "0"}
    r = subprocess.run([sys.executable, "-X", "utf8=0", "-c", SCRIPT, str(project)], env=env, capture_output=True, text=True, encoding="utf-8")
    assert r.returncode == 0, r.stderr[-2000:]
    assert r.stdout.startswith("ok")
