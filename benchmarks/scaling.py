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

import dishka

from anydi import Container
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


def resolvers(depth, stack):
    container = Container()
    provider = dishka.Provider(scope=dishka.Scope.APP)
    for cls in GRAPH[:depth]:
        container.register(cls, scope="transient")
        provider.provide(cls, cache=False)
    stack.enter_context(container)
    other = dishka.make_container(provider)
    stack.callback(other.close)
    root = GRAPH[depth - 1]
    return {
        "manual": MANUAL[depth],
        "anydi": lambda: container.resolve(root),
        "dishka": lambda: other.get(root),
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
    with ExitStack() as stack:
        cases = [
            (depth, name, resolve)
            for depth in MANUAL
            for name, resolve in resolvers(depth, stack).items()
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
        "versions": {name: version(name) for name in ("anydi", "dishka")},
        "batch": BATCH,
        "warmup": WARMUP,
        "processes_per_series": PROCESSES,
        "samples": samples,
    }


def test_scaling_cases():
    """Smoke-test the same constructor chains in CI without running the timer."""
    with ExitStack() as stack:
        for depth in MANUAL:
            for resolve in resolvers(depth, stack).values():
                check_graph(resolve, depth)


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
