"""Check what a coding agent receives from a versioned documentation build."""

import os
import re
import subprocess
import sys
from importlib.util import find_spec
from pathlib import Path
from urllib.parse import urljoin

import pytest

import anydi

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://anydi.readthedocs.io/en/latest/"


@pytest.mark.skipif(
    find_spec("mkdocs_llmstxt") is None, reason="requires the docs group"
)
def test_llms_exports(tmp_path: Path) -> None:
    subprocess.run(
        [sys.executable, "-m", "mkdocs", "build", "--strict", "-d", str(tmp_path)],
        cwd=ROOT,
        env={**os.environ, "READTHEDOCS_CANONICAL_URL": BASE},
        check=True,
    )
    index = (tmp_path / "llms.txt").read_text()
    full = (tmp_path / "llms-full.txt").read_text()
    links = re.findall(r"^- \[.*?\]\((.*?)\)", index, re.MULTILINE)
    assert index.startswith("# AnyDI\n")
    intro = index.split("\n## ", 1)[0]
    assert "anydi myapp:container --dependents UserService" in intro
    assert "anydi myapp:container --explain UserService" in intro
    assert "anydi myapp:container --snapshot" in intro
    assert "anydi myapp:container --check --format json" in intro
    assert "schema_version" in intro
    assert "deprecation" in intro
    assert set(links) == {
        BASE + path.relative_to(tmp_path).with_suffix(".md").as_posix()
        for path in tmp_path.rglob("index.html")
    }
    for link in links:
        path = tmp_path / link.removeprefix(BASE)
        page = path.read_text().strip()
        assert page
        assert page in full
        html = path.with_suffix(".html").read_text()
        discovery = re.search(r'rel="describedby" href="([^"]+)"', html)
        assert discovery
        assert urljoin(link, discovery[1]) == BASE + "llms.txt"
        assert 'rel="alternate" type="text/markdown" href="index.md"' in html

    assert "::: anydi." not in full
    reference = (tmp_path / "reference/index.md").read_text()
    exports = re.findall(r"^## anydi\.(\w+)", reference, re.MULTILINE)
    assert set(exports) == set(anydi.__all__)
    for name in ("Container", "Diagnostic", "Provider"):
        assert f"\n{name}(" in reference
    container = reference.split("## anydi.Container\n", 1)[1].split("\n## ", 1)[0]
    members = re.findall(r"^### (\w+)", container, re.MULTILINE)
    assert set(members) == {
        name for name in vars(anydi.Container) if not name.startswith("_")
    }
    assert "aresolve (async)" in reference
    assert "aresolve(dependency_type: TypeForm[T]) -> T" in reference
    cli = (tmp_path / "usage/cli/index.md").read_text()
    schema = "schemas/inspection-v1.json"
    assert BASE + schema in cli
    assert (tmp_path / schema).read_bytes() == (ROOT / "docs" / schema).read_bytes()
    assert "```mermaid\n" in cli
    assert "Ubuntu/Debian\n\n```shell\napt install graphviz" in cli
