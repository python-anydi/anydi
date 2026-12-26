import json
import platform
from datetime import datetime
from importlib.metadata import version

import pytest

from benchmarks.report import (
    NAMES,
    REQUEST_NOTE,
    SCENARIOS,
    rank_scenarios,
    write_report,
)

REPORT = pytest.StashKey[list[str]]()


@pytest.hookimpl(tryfirst=True, optionalhook=True)
def pytest_benchmark_group_stats(config, benchmarks, group_by):
    """Keep summary statistics for the framework comparison."""
    if group_by != "scenario":
        return None

    directory = config.rootpath / ".benchmarks"
    directory.mkdir(exist_ok=True)
    python = platform.python_version()
    system = "macOS" if platform.system() == "Darwin" else platform.system()
    snapshot = {
        "python": python,
        "system": f"{system} {platform.machine()}",
        "date": datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %Z"),
        "versions": {name: version(name) for name in NAMES},
        "rows": [
            {key: row[key] for key in ("name", "param", "median", "q1", "q3", "rounds")}
            for row in benchmarks
        ],
    }
    output = directory / "frameworks.json"
    output.write_text(json.dumps(snapshot, indent=2) + "\n", encoding="utf-8")
    write_report(directory, snapshot)
    config.stash[REPORT] = ["Charts: .benchmarks/frameworks.html"]
    groups = []
    for scenario, summary, rows in rank_scenarios(benchmarks):
        title = SCENARIOS[scenario][0]
        if summary:
            median = next(row["median"] for row in rows if row["param"] == "anydi")
            title += f" | {summary} | est. {median * 1_000_000:.3f} s/1M"
        groups.append((title, rows))
        if scenario == "request" and any(
            r["param"] == "dependency-injector" for r in rows
        ):
            config.stash[REPORT].insert(0, REQUEST_NOTE)
    return groups


@pytest.hookimpl(trylast=True)
def pytest_terminal_summary(terminalreporter, config):
    for message in config.stash.get(REPORT, []):
        terminalreporter.write_line(message)
