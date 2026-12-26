"""Measure batches of one million transient resolutions in fresh Python processes."""

import argparse
import json
import platform
import random
import subprocess
import sys
from contextlib import ExitStack
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

from benchmarks.frameworks import BUILDERS
from benchmarks.graph import (
    GRAPH,
    Application,
    Config,
    Controller,
    Facade,
    Gateway,
    Handler,
    Middleware,
    Repository,
    Service,
    UseCase,
)

BATCH = 1_000_000
WARMUP = 20_000
PROCESSES = 9
SERIES = 2
COMPARISON = Path(__file__).parents[1] / "docs" / "assets" / "frameworks.json"


def manual_application():
    handler = Handler(Controller(UseCase(Service(Repository(Config())))))
    return Application(Facade(Gateway(Middleware(handler))))


# Explicit constructors keep reflection and loops out of the Python baseline.
MANUAL = {
    1: lambda: Config(),
    2: lambda: Repository(Config()),
    4: lambda: UseCase(Service(Repository(Config()))),
    6: lambda: Handler(Controller(UseCase(Service(Repository(Config()))))),
    8: lambda: Gateway(
        Middleware(Handler(Controller(UseCase(Service(Repository(Config()))))))
    ),
    10: manual_application,
}


def selected_frameworks():
    """Use the five lowest transient medians from the published comparison."""
    comparison = json.loads(COMPARISON.read_text(encoding="utf-8"))
    rows = [
        row for row in comparison["rows"] if row["name"].startswith("test_transient[")
    ]
    times = {row["param"]: row["median"] for row in rows}
    if len(rows) != len(BUILDERS) or times.keys() != BUILDERS.keys():
        raise ValueError("Expected one transient result for every framework")
    return sorted(times, key=times.__getitem__)[:5]


def resolvers(depth, stack, frameworks):
    graph = GRAPH[:depth]
    return {
        "manual": MANUAL[depth],
        **{name: BUILDERS[name]("transient", stack, graph) for name in frameworks},
    }


def check_graph(resolve, depth):
    left, right = resolve(), resolve()
    for cls in reversed(GRAPH[:depth]):
        assert type(left) is cls
        assert type(right) is cls
        assert left is not right
        if cls is not Config:
            (left,) = vars(left).values()
            (right,) = vars(right).values()
    assert left.message == right.message == "hello world"


def worker(seed):
    frameworks = selected_frameworks()
    with ExitStack() as stack:
        cases = [
            (depth, name, resolve)
            for depth in MANUAL
            for name, resolve in resolvers(depth, stack, frameworks).items()
        ]
        random.Random(seed).shuffle(cases)
        measurements = []
        for depth, name, resolve in cases:
            check_graph(resolve, depth)
            for _ in range(WARMUP):
                resolve()
            start = perf_counter_ns()
            for _ in range(BATCH):
                resolve()
            elapsed = perf_counter_ns() - start
            measurements.append({"depth": depth, "name": name, "ns": elapsed})
        return measurements


def measure():
    samples = []
    for index in range(SERIES * PROCESSES):
        seed = index % PROCESSES
        sys.stderr.write(f"Measuring process {index + 1}/{SERIES * PROCESSES}\n")
        result = subprocess.check_output(
            [sys.executable, "-m", "benchmarks.scaling", "--worker", str(seed)],
            text=True,
        )
        samples.append(json.loads(result))
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "versions": {name: version(name) for name in selected_frameworks()},
        "batch": BATCH,
        "warmup": WARMUP,
        "processes_per_series": PROCESSES,
        "samples": samples,
    }


def test_scaling_cases():
    """Smoke-test the same constructor chains in CI without running the timer."""
    frameworks = selected_frameworks()
    with ExitStack() as stack:
        for depth in MANUAL:
            for resolve in resolvers(depth, stack, frameworks).values():
                check_graph(resolve, depth)


def test_published_scaling_results():
    """Keep the published selection in sync with the ten-object comparison."""
    data = json.loads(COMPARISON.with_name("scaling.json").read_text(encoding="utf-8"))
    selected = selected_frameworks()
    assert len(selected) == 5
    assert set(data["versions"]) == set(selected)
    expected = {(name, depth) for name in ["manual", *selected] for depth in MANUAL}
    assert data["samples"]
    for sample in data["samples"]:
        assert len(sample) == len(expected)
        assert {(row["name"], row["depth"]) for row in sample} == expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--worker", type=int, help=argparse.SUPPRESS)
    source.add_argument("--render", type=Path, help="Render an existing JSON run")
    args = parser.parse_args()
    if args.worker is not None:
        json.dump(worker(args.worker), sys.stdout)
        return

    from benchmarks.report import write_scaling_chart

    directory = Path(".benchmarks")
    directory.mkdir(exist_ok=True)
    if args.render:
        data = json.loads(args.render.read_text(encoding="utf-8"))
    else:
        data = measure()
        (directory / "scaling.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )
    write_scaling_chart(data, directory / "scaling.svg")
    sys.stderr.write("Chart saved to .benchmarks/scaling.svg\n")


if __name__ == "__main__":
    main()
