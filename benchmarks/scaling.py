"""Measure transient resolution at six chain lengths in fresh Python processes."""

import argparse
import json
import platform
import random
import subprocess
import sys
from contextlib import ExitStack
from dataclasses import dataclass
from importlib.metadata import version
from pathlib import Path
from time import perf_counter_ns

import pytest

from benchmarks import BATCH_SIZE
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

PROCESSES = 9
WARMUP = 2_000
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


@dataclass(frozen=True)
class Experiment:
    frameworks: list[str]
    series: int


def experiment(overhead: bool) -> Experiment:
    if overhead:
        # AnyDI and the four other projects with the most GitHub stars on 2026-12-26.
        return Experiment(
            ["anydi", "dishka", "dependency-injector", "inject", "injector"],
            series=1,
        )
    return Experiment(selected_frameworks(), series=2)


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


def worker(seed: int, config: Experiment):
    with ExitStack() as stack:
        cases = [
            (depth, name, resolve)
            for depth in MANUAL
            for name, resolve in resolvers(depth, stack, config.frameworks).items()
        ]
        random.Random(seed).shuffle(cases)
        measurements = []
        for depth, name, resolve in cases:
            check_graph(resolve, depth)
            for _ in range(WARMUP):
                resolve()
            start = perf_counter_ns()
            for _ in range(BATCH_SIZE):
                resolve()
            elapsed = perf_counter_ns() - start
            measurements.append({"depth": depth, "name": name, "ns": elapsed})
        return measurements


def measure(overhead: bool):
    config = experiment(overhead)
    worker_cmd = [sys.executable, "-m", "benchmarks.scaling"]
    if overhead:
        worker_cmd.append("--overhead")
    samples = []
    count = config.series * PROCESSES
    for index in range(count):
        seed = index % PROCESSES
        sys.stderr.write(f"Measuring process {index + 1}/{count}\n")
        result = subprocess.check_output(
            [*worker_cmd, "--worker", str(seed)], text=True
        )
        samples.append(json.loads(result))
    return {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "versions": {name: version(name) for name in config.frameworks},
        "batch": BATCH_SIZE,
        "warmup": WARMUP,
        "processes_per_series": PROCESSES,
        "samples": samples,
    }


@pytest.mark.parametrize("overhead", [False, True])
def test_scaling_cases(overhead):
    """Smoke-test the same constructor chains in CI without running the timer."""
    frameworks = experiment(overhead).frameworks
    with ExitStack() as stack:
        for depth in MANUAL:
            for resolve in resolvers(depth, stack, frameworks).values():
                check_graph(resolve, depth)


@pytest.mark.parametrize("overhead", [False, True])
def test_published_scaling_results(overhead):
    """Keep each dataset in sync with its experiment."""
    config = experiment(overhead)
    filename = "scaling-overhead.json" if overhead else "scaling.json"
    data = json.loads(COMPARISON.with_name(filename).read_text(encoding="utf-8"))
    assert len(config.frameworks) == 5
    assert list(data["versions"]) == config.frameworks
    assert data["batch"] == BATCH_SIZE
    assert data["warmup"] == WARMUP
    assert data["processes_per_series"] == PROCESSES
    assert len(data["samples"]) == config.series * PROCESSES
    expected = {
        (name, depth) for name in ["manual", *config.frameworks] for depth in MANUAL
    }
    for sample in data["samples"]:
        assert len(sample) == len(expected)
        assert {(row["name"], row["depth"]) for row in sample} == expected
        assert all(row["ns"] > 0 for row in sample)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--overhead",
        action="store_true",
        help="Compare overhead with popular libraries",
    )
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--worker", type=int, help=argparse.SUPPRESS)
    source.add_argument("--render", type=Path, help="Render an existing JSON run")
    args = parser.parse_args()
    if args.worker is not None:
        json.dump(worker(args.worker, experiment(args.overhead)), sys.stdout)
        return

    from benchmarks.report import write_scaling_charts

    directory = Path(".benchmarks")
    directory.mkdir(exist_ok=True)
    if args.render:
        data = json.loads(args.render.read_text(encoding="utf-8"))
        if data["batch"] != BATCH_SIZE:
            parser.error(f"Expected {BATCH_SIZE:,} calls per batch.")
        if set(data["versions"]) != set(experiment(args.overhead).frameworks):
            parser.error(
                "Libraries do not match the selected experiment. Check --overhead."
            )
    else:
        data = measure(args.overhead)
        filename = "scaling-overhead.json" if args.overhead else "scaling.json"
        (directory / filename).write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8"
        )
    write_scaling_charts(data, directory, overhead=args.overhead)
    sys.stderr.write("Charts saved to .benchmarks/\n")


if __name__ == "__main__":
    main()
