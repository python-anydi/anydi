"""Run the CLI guide against the package under test, including the rendered examples."""

import json
import re
import shlex
import subprocess
import sys
from pathlib import Path


def test_cli_guide(tmp_path: Path) -> None:
    guide = (Path(__file__).parents[2] / "docs/usage/cli.md").read_text()
    section = guide.split("## Check a container in CI")[1]
    examples = section.split("## Output formats")[0]
    app, check = re.findall(r"```python\n(.*?)\n```", examples, re.DOTALL)
    (tmp_path / "myapp.py").write_text(app)
    (tmp_path / "check.py").write_text(check)
    subprocess.run([sys.executable, "check.py"], cwd=tmp_path, check=True)

    for command in re.findall(r"^anydi (.+)$", examples, re.MULTILINE):
        args = shlex.split(command.split(" > ")[0])
        result = subprocess.run(
            [sys.executable, "-m", "anydi._cli", *args],
            cwd=tmp_path,
            text=True,
            capture_output=True,
            check=True,
        )
        if "json" in args or "--snapshot" in args:
            assert json.loads(result.stdout)["ok"] is True
        else:
            assert result.stdout.strip()
