"""Compare closed registrations, open providers and open aliases on 0.101.0+."""

import argparse
import gc
import json
import platform
import sys
import tracemalloc
from pathlib import Path
from time import perf_counter_ns
from typing import Any, Generic, TypeVar, cast

import anydi
from anydi import Container

T = TypeVar("T")


class Store(Generic[T]): ...


class SQLStore(Store[T]): ...


class Database: ...


class DatabaseStore(Store[T]):
    def __init__(self, database: Database) -> None:
        self.database = database


MODES = ("explicit", "explicit_with_dependency", "open", "alias")


def generic_pair() -> tuple[type, type]:
    """Each call creates a distinct origin on both sides of the alias."""

    class Port(Generic[T]): ...

    class Adapter(Port[T]): ...

    return Port, Adapter


def registrations(size: int) -> dict[str, int]:
    pairs = [generic_pair() for _ in range(size)]
    plain = [type(f"Service{i}", (), {}) for i in range(1000)]
    container = Container()
    gc.collect()
    start = perf_counter_ns()
    for port, adapter in pairs:
        container.register(adapter, alias=port)
    registered = perf_counter_ns()
    for cls in plain:
        container.register(cls)
    end = perf_counter_ns()
    assert len(container.aliases) == size
    container.close()
    return {"aliases_ns": registered - start, "next_1000_plain_ns": end - registered}


def prepare(mode: str, keys: list[Any]) -> Container:
    container = Container()
    if mode in ("explicit", "explicit_with_dependency"):
        factory = SQLStore
        if mode == "explicit_with_dependency":
            container.register(Database)
            factory = DatabaseStore
        for key in keys:
            container.register(key, factory)
    elif mode == "open":
        container.register(Store, SQLStore)
    else:
        container.register(SQLStore, alias=Store)
    container.build()
    return container


def specializations(size: int, mode: str, calls: int) -> dict[str, int]:
    models = [type(f"Model{i}", (), {}) for i in range(size)]
    keys = [cast(Any, Store)[model] for model in models]

    gc.collect()
    start = perf_counter_ns()
    container = prepare(mode, keys)
    built = perf_counter_ns()
    for key in keys:
        container.resolve(key)
    resolved = perf_counter_ns()
    assert len({id(container.resolve(key)) for key in keys}) == size
    if mode == "alias":
        for key, model in zip(keys, models, strict=True):
            assert container.resolve(key) is container.resolve(
                cast(Any, SQLStore)[model]
            )
    if mode == "explicit_with_dependency":
        db = container.resolve(Database)
        assert all(container.resolve(key).database is db for key in keys)
    first = keys[0]
    start_cached = perf_counter_ns()
    for _ in range(calls):
        container.resolve(first)
    elapsed = perf_counter_ns() - start_cached
    container.close()
    del container

    # Trace a separate pass so allocation tracking doesn't affect the timings.
    gc.collect()
    tracemalloc.start()
    try:
        container = prepare(mode, keys)
        for key in keys:
            container.resolve(key)
        gc.collect()
        warm = tracemalloc.get_traced_memory()[0]
        container.close()
    finally:
        tracemalloc.stop()
    return {
        "setup_ns": built - start,
        "cold_ns": resolved - built,
        "cached_ns": elapsed // calls,
        "warm_bytes": warm,
    }


def test_generics() -> None:
    assert registrations(4)["aliases_ns"] > 0
    for mode in MODES:
        assert specializations(8, mode, 100)["warm_bytes"] > 0


def main() -> None:
    from benchmarks.runtime import checkout_commit, measure

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tags", nargs="*", default=["checkout"])
    parser.add_argument("--rounds", default=6, type=int)
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        assert Path(anydi.__file__).resolve().parent == Path.cwd() / "anydi"
        data = {
            "registrations": {n: registrations(n) for n in (10, 100, 500, 1000)},
            "specializations_1000": {
                mode: specializations(1000, mode, 250_000) for mode in MODES
            },
        }
    else:
        if args.rounds < 1 or len(set(args.tags)) != len(args.tags):
            parser.error("Use positive rounds and distinct tags")
        data = {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "anydi_commit": checkout_commit() if "checkout" in args.tags else None,
            "samples": measure(args.tags, args.rounds, "benchmarks.generics"),
        }
    json.dump(data, sys.stdout, indent=2)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()
