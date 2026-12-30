"""Measure overlapping requests, retained memory and lazy references."""

import argparse
import asyncio
import gc
import json
import platform
import sys
import tracemalloc
from dataclasses import dataclass
from importlib.metadata import version
from math import ceil
from time import perf_counter_ns
from weakref import WeakSet

import httpx
from fastapi import FastAPI

from anydi import Container, Provide
from anydi.ext.fastapi import RequestScopedMiddleware, install
from benchmarks.graph import GRAPH, Application, Config
from benchmarks.runtime import checkout_commit


@dataclass
class Traffic:
    completed: int = 0
    peak_active: int = 0


def create_app(container: Container, traffic: Traffic, live: WeakSet[Application]):
    container.register(Config, scope="singleton")
    for cls in GRAPH[1:]:
        container.register(cls, scope="request")
    config = container.ref(Config)
    current = container.ref(Application)
    active: set[Application] = set()
    app = FastAPI()
    app.add_middleware(RequestScopedMiddleware, container=container)

    @app.get("/")
    async def route(service: Provide[Application]) -> str:
        assert service not in active
        active.add(service)
        live.add(service)
        traffic.peak_active = max(len(active), traffic.peak_active)
        try:
            # Always let another request enter before reading the scoped ref.
            await asyncio.sleep(0)
            assert current.start == service.start
            result = service.start()
            assert result == config.message
            traffic.completed += 1
            return result
        finally:
            active.remove(service)

    install(app, container)
    container.build()
    return app


async def request(client: httpx.AsyncClient) -> int:
    start = perf_counter_ns()
    response = await client.get("/")
    elapsed = perf_counter_ns() - start
    assert response.status_code == 200
    assert response.json() == "hello world"
    return elapsed


async def load(client: httpx.AsyncClient, workers: int, count: int) -> dict:
    if not 1 <= workers <= count:
        raise ValueError("Request count must cover all workers")
    durations = []

    async def run(share: int) -> None:
        for _ in range(share):
            durations.append(await request(client))

    batch, extra = divmod(count, workers)
    start = perf_counter_ns()
    await asyncio.gather(*(run(batch + (i < extra)) for i in range(workers)))
    elapsed = perf_counter_ns() - start
    assert len(durations) == count
    durations.sort()
    return {
        "workers": workers,
        "requests": count,
        "requests_per_second": round(count * 1e9 / elapsed, 1),
        **{
            f"p{p}_ms": round(durations[ceil(count * p / 100) - 1] / 1e6, 3)
            for p in (50, 95, 99)
        },
    }


async def retained(client, live, count, workers):
    # Keep tracing and forced collections out of latency measurements.
    if tracemalloc.is_tracing():
        raise RuntimeError("Run the memory measurement without an existing trace")
    samples = []
    step = max(workers, count // 10)
    tracemalloc.start()
    try:
        for offset in range(0, count, step):
            size = min(step, count - offset)
            await load(client, min(workers, size), size)
            # Let gather release completed tasks before checking object lifetimes.
            await asyncio.sleep(0)
            gc.collect()
            current, peak = tracemalloc.get_traced_memory()
            samples.append(
                {
                    "requests": offset + size,
                    "live_roots": len(live),
                    "traced_bytes": current,
                    "peak_bytes": peak,
                }
            )
            assert not live, "A request root survived collection"
    finally:
        tracemalloc.stop()
    return samples


async def measure(levels, count, memory):
    traffic = Traffic()
    live: WeakSet[Application] = WeakSet()
    container = Container()
    app = create_app(container, traffic, live)
    rows = []
    async with (
        container,
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://bench"
        ) as client,
    ):
        for workers in levels:
            await load(client, workers, max(20, workers))
            traffic.peak_active = 0
            before = traffic.completed
            rows.append(await load(client, workers, count))
            assert traffic.peak_active == workers
            assert traffic.completed - before == count
        memory_workers = min(100, max(levels))
        samples = await retained(client, live, memory, memory_workers) if memory else []
    return {"latency": rows, "memory_workers": memory_workers, "memory": samples}


def test_load():
    data = asyncio.run(measure([1, 4], 13, 40))
    assert [row["workers"] for row in data["latency"]] == [1, 4]
    for row in data["latency"]:
        assert row["requests"] == 13
        assert row["requests_per_second"] > 0
        assert 0 < row["p50_ms"] <= row["p95_ms"] <= row["p99_ms"]
    assert data["memory"][-1]["requests"] == 40
    assert all(sample["live_roots"] == 0 for sample in data["memory"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", nargs="+", type=int, default=[1, 10, 100, 500])
    parser.add_argument("--requests", type=int, default=10_000)
    parser.add_argument("--memory", type=int, default=100_000)
    args = parser.parse_args()
    if min(args.workers) < 1 or max(args.workers) > args.requests or args.memory < 0:
        parser.error(
            "Use positive worker counts up to --requests and nonnegative --memory"
        )
    result = {
        "anydi_commit": checkout_commit(),
        "python": platform.python_version(),
        "platform": platform.platform(),
        "versions": {
            name: version(name) for name in ("fastapi", "starlette", "httpx", "anyio")
        },
        **asyncio.run(measure(args.workers, args.requests, args.memory)),
    }
    json.dump(result, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
