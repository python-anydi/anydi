"""Measure reference creation and resolver cache reuse in fresh processes."""

import argparse
import gc
import json
import platform
import sys
from dataclasses import make_dataclass
from pathlib import Path
from time import perf_counter_ns

import anydi
from anydi._resolver import _compile_source
from benchmarks.graph import Config
from benchmarks.runtime import checkout_commit, measure, register


def references(size: int) -> int:
    services = tuple(type(f"Service{i}", (), {}) for i in range(size))
    with register(services) as container:
        gc.collect()
        start = perf_counter_ns()
        refs = [container.ref(cls) for cls in services]
        elapsed = perf_counter_ns() - start
        assert len(refs) == size
        container.build()
        assert isinstance(refs[-1], services[-1])
        return elapsed


def cache_passes(size: int, *, unique: bool) -> list[dict[str, int]]:
    names = [f"value_{i}" if unique else "value" for i in range(size)]
    nodes = tuple(
        make_dataclass(f"Node{i}", [(name, Config)], kw_only=True)
        for i, name in enumerate(names)
    )
    rows = []
    _compile_source.cache_clear()
    try:
        for _ in range(2):
            with register((Config, *nodes)) as container:
                container.build()
                gc.collect()
                before = _compile_source.cache_info()
                start = perf_counter_ns()
                instances = [container.resolve(node) for node in nodes]
                elapsed = perf_counter_ns() - start
                after = _compile_source.cache_info()
                config = container.resolve(Config)
                for obj, node, name in zip(instances, nodes, names, strict=True):
                    assert type(obj) is node
                    assert getattr(obj, name) is config
                rows.append(
                    {
                        "elapsed_ns": elapsed,
                        "hits": after.hits - before.hits,
                        "misses": after.misses - before.misses,
                        "entries": after.currsize,
                    }
                )
        return rows
    finally:
        _compile_source.cache_clear()


def test_pressure():
    assert references(10) > 0
    first, second = cache_passes(8, unique=False)
    assert first["hits"] > 0
    assert second["misses"] == 0
    limit = _compile_source.cache_info().maxsize
    assert limit is not None
    for row in cache_passes(limit + 1, unique=True):
        assert 0 < row["entries"] <= limit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="*", default=["checkout"])
    parser.add_argument("--rounds", default=7, type=int)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        assert Path(anydi.__file__).resolve().parent == Path.cwd() / "anydi"
        data = {
            "references_ns": {n: references(n) for n in (6, 100, 1000, 5000)},
            "cache_capacity": _compile_source.cache_info().maxsize,
            "nodes": 256,
            "shared": cache_passes(256, unique=False),
            "unique": cache_passes(256, unique=True),
        }
    else:
        if args.rounds < 1 or len(set(args.tags)) != len(args.tags):
            parser.error("Use positive rounds and distinct tags")
        data = {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "anydi_commit": checkout_commit() if "checkout" in args.tags else None,
            "samples": measure(args.tags, args.rounds, "benchmarks.pressure"),
        }
    json.dump(data, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
