"""Measure AnyDI startup, resolution and FastAPI requests in isolated processes."""

import argparse
import asyncio
import gc
import json
import os
import platform
import subprocess
import sys
import tracemalloc
from importlib.metadata import version
from pathlib import Path
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter_ns
from zipfile import ZipFile

import anydi
from anydi import Container
from benchmarks.asgi import anydi_requests, comparisons
from benchmarks.graph import GRAPH, Application, provider_tree

ROOT = Path(__file__).resolve().parents[1]
SIZES = (100, 1_000, 10_000)
CALLS = 100_000
CACHED_CALLS = 1_000_000
FIRST_CALLS = 9
REQUESTS = 1_000


def register(graph: tuple[type, ...], scope: str = "singleton") -> Container:
    container = Container()
    for cls in graph:
        container.register(cls, scope=scope)
    return container


def startup(graph: tuple[type, ...]) -> dict[str, int]:
    gc.collect()
    start = perf_counter_ns()
    container = register(graph)
    registered = perf_counter_ns()
    container.build()
    built = perf_counter_ns()
    timings = {"register_ns": registered - start, "build_ns": built - registered}
    assert container.ready
    if hasattr(container, "check"):  # Added after 0.84.0.
        candidate = register(graph)
        start = perf_counter_ns()
        errors = candidate.check()
        timings["check_ns"] = perf_counter_ns() - start
        assert not errors
        assert not candidate.ready
        candidate.close()
    container.close()
    return timings


def peak_bytes(graph: tuple[type, ...]) -> int:
    # Tracing allocations changes execution time. Use a separate container.
    gc.collect()
    tracemalloc.start()
    try:
        container = register(graph)
        container.build()
        _, peak = tracemalloc.get_traced_memory()
        container.close()
        return peak
    finally:
        tracemalloc.stop()


def first_lookup() -> int:
    with register(GRAPH) as container:
        container.build()
        start = perf_counter_ns()
        app = container.resolve(Application)
        elapsed = perf_counter_ns() - start
        assert app.start() == "hello world"
        return elapsed


def resolve_tree(size: int) -> int:
    """Resolve all nodes once, including compilation but excluding build."""
    graph = provider_tree(size)
    with register(graph) as container:
        container.build()
        start = perf_counter_ns()
        for node in graph:
            container.resolve(node)
        elapsed = perf_counter_ns() - start
        assert container.resolve(graph[-1]).parent is container.resolve(
            graph[(size - 2) // 2]
        )
        return elapsed


async def lookups(calls: int, requests: int, cached_calls: int) -> dict[str, float]:
    # Avoid charging the first resolver for garbage left by framework imports.
    gc.collect()
    result: dict[str, float] = {
        "first_ns": first_lookup(),
        "next_container_ns": median(first_lookup() for _ in range(FIRST_CALLS)),
    }
    with register(GRAPH) as container:
        container.build()
        app = container.resolve(Application)
        # This graph has live singletons but no resources to start.
        start = perf_counter_ns()
        for _ in range(calls):
            container.start()
        result["start_no_resources_ns"] = (perf_counter_ns() - start) / calls
        start = perf_counter_ns()
        for _ in range(calls):
            await container.astart()
        result["astart_no_resources_ns"] = (perf_counter_ns() - start) / calls
        start = perf_counter_ns()
        for _ in range(cached_calls):
            cached = container.resolve(Application)
        result["cached_ns"] = (perf_counter_ns() - start) / cached_calls
        assert cached is app
        assert await container.aresolve(Application) is app
        start = perf_counter_ns()
        for _ in range(cached_calls):
            cached = await container.aresolve(Application)
        result["async_cached_ns"] = (perf_counter_ns() - start) / cached_calls
        assert cached is app
    with register(GRAPH, "transient") as container:
        container.build()
        first = container.resolve(Application)
        start = perf_counter_ns()
        for _ in range(calls):
            fresh = container.resolve(Application)
        result["transient_ns"] = (perf_counter_ns() - start) / calls
        assert first is not fresh
        assert fresh.start() == "hello world"
    async with register(GRAPH, "request") as container:
        container.build()
        async with container.arequest_context():
            first = await container.aresolve(Application)
            start = perf_counter_ns()
            for _ in range(calls):
                cached = await container.aresolve(Application)
            result["async_scoped_cached_ns"] = (perf_counter_ns() - start) / calls
            assert cached is first
        start = perf_counter_ns()
        for _ in range(calls):
            async with container.arequest_context():
                pass
        result["async_empty_request_ns"] = (perf_counter_ns() - start) / calls
        start = perf_counter_ns()
        for _ in range(requests):
            async with container.arequest_context():
                left = await container.aresolve(Application)
                right = await container.aresolve(Application)
        result["async_request_ns"] = (perf_counter_ns() - start) / requests
        assert left is right
        assert left is not first
        assert left.start() == "hello world"
    return result


async def sample(
    sizes=SIZES, calls=CALLS, requests=REQUESTS, cached_calls=CACHED_CALLS
):
    timings = await lookups(calls, requests, cached_calls)
    timings.update(await comparisons(requests))
    async with register(GRAPH, "request") as container:
        timings.update(await anydi_requests(container, requests))
    timings["tree_1000_ns"] = resolve_tree(1_000)
    graphs = {}
    for size in sizes:
        graph = provider_tree(size)
        graphs[str(size)] = {**startup(graph), "peak_bytes": peak_bytes(graph)}
    return {"lookups": timings, "graphs": graphs}


def test_runtime_cases():
    data = asyncio.run(sample((100,), 10, 2, 10))
    assert all(value > 0 for value in data["lookups"].values())
    assert data["graphs"]["100"]["check_ns"] > 0


def test_published_runtime_chart():
    from xml.etree import ElementTree

    from benchmarks.report import runtime_svg

    assets = ROOT / "docs" / "assets"
    data = json.loads((assets / "runtime.json").read_text(encoding="utf-8"))
    chart = (assets / "runtime.svg").read_text(encoding="utf-8")
    assert runtime_svg(data) + "\n" == chart
    labels = ElementTree.fromstring(chart).findall(".//{*}text")
    assert labels
    assert all(label.text for label in labels)
    assert {"First chain in process", "Starlette handler"} <= {
        label.text for label in labels
    }

    # A previous release snapshot lacks the later ASGI and tree measurements.
    for runs in data["samples"].values():
        for sample in runs:
            sample["lookups"].pop("next_container_ns")
    legacy = ElementTree.fromstring(runtime_svg(data))
    assert legacy.get("height") == "654"
    assert "Starlette handler" not in set(legacy.itertext())


def test_tree_links():
    graph = provider_tree(100)
    with register(graph) as container:
        container.build()
        for i in range(1, len(graph)):
            node = container.resolve(graph[i])
            assert node.parent is container.resolve(graph[(i - 1) // 2])


def sources(directory: Path, tags: list[str]) -> dict[str, Path]:
    paths = {}
    for tag in tags:
        if tag == "checkout":
            paths[tag] = ROOT
            continue
        archive = directory / "source.zip"
        subprocess.run(
            ["git", "archive", "-o", archive, f"refs/tags/{tag}", "anydi"],
            check=True,
            cwd=ROOT,
        )
        path = directory / str(len(paths))
        with ZipFile(archive) as source:
            source.extractall(path)
        paths[tag] = path
    return paths


def measure(tags: list[str], rounds: int, module: str = "benchmarks.runtime"):
    samples = {tag: [] for tag in tags}
    with TemporaryDirectory() as tmp:
        paths = sources(Path(tmp), tags)
        order = list(paths)
        for index in range(rounds):
            for tag in order:
                sys.stderr.write(f"Round {index + 1}/{rounds}  {tag}\n")
                output = subprocess.check_output(
                    [sys.executable, "-m", module, "--worker"],
                    cwd=paths[tag],
                    env={**os.environ, "PYTHONPATH": str(ROOT)},
                )
                samples[tag].append(json.loads(output))
            order = order[1:] + order[:1]
    return samples


def checkout_commit() -> str | None:
    if not subprocess.run(
        ["git", "status", "--porcelain", "--", "anydi"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout:
        return subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=ROOT, text=True
        ).strip()
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="*", help="Local release tags or checkout")
    parser.add_argument("--rounds", default=5, type=int)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        assert Path(anydi.__file__).resolve().parent == Path.cwd() / "anydi"
        json.dump(asyncio.run(sample()), sys.stdout)
        return
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    if len(set(args.tags)) != len(args.tags):
        parser.error("Provide each version only once")
    samples = measure(args.tags or ["checkout"], args.rounds)
    output = ROOT / ".benchmarks/runtime.json"
    output.parent.mkdir(exist_ok=True)
    data = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "versions": {
            name: version(name)
            for name in (
                "anyio",
                "typing-extensions",
                "wrapt",
                "fastapi",
                "starlette",
                "pydantic",
                "httpx",
                "dishka",
                "wireup",
            )
        },
        "calls": CALLS,
        "cached_calls": CACHED_CALLS,
        "first_calls": FIRST_CALLS,
        "requests": REQUESTS,
        "samples": samples,
    }
    if "checkout" in samples and (commit := checkout_commit()):
        data["anydi_commit"] = commit
    output.write_text(json.dumps(data, indent=2) + "\n")
    for tag, rows in samples.items():
        sys.stdout.write(f"{tag}\n")
        for group in ["lookups", *rows[0]["graphs"]]:
            records = [
                row[group] if group == "lookups" else row["graphs"][group]
                for row in rows
            ]
            sys.stdout.write(f"  {group} ")
            for key in records[0]:
                value = median(record[key] for record in records)
                sys.stdout.write(f" {key}={value:.1f}")
            sys.stdout.write("\n")


if __name__ == "__main__":
    main()
