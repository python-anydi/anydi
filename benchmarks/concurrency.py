"""Race first singleton lookups and measure cached reads on a shared container."""

import argparse
import json
import platform
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from time import perf_counter

from anydi import Container


class Service: ...


def run(workers: int, rounds: int) -> dict[str, int | float]:
    calls: list[Service] = []
    containers: list[Container] = []

    def factory() -> Service:
        instance = Service()
        calls.append(instance)
        return instance

    for _ in range(rounds):
        container = Container()
        container.register(Service, factory, scope="singleton")
        container.build()
        containers.append(container)

    start = threading.Barrier(workers, timeout=30)
    reads = 1_000_000 // workers

    def worker() -> tuple[list[Service], float, float]:
        values = []
        for container in containers:
            start.wait()
            values.append(container.resolve(Service))

        resolve = containers[-1].resolve
        start.wait()
        before = perf_counter()
        for _ in range(reads):
            resolve(Service)
        return values, before, perf_counter()

    with ThreadPoolExecutor(workers) as pool:
        futures = [pool.submit(worker) for _ in range(workers)]
        results = [future.result() for future in futures]

    values, starts, ends = zip(*results, strict=True)
    mismatches = sum(
        any(value is not group[0] for value in group)
        for group in zip(*values, strict=True)
    )
    return {
        "threads": workers,
        "containers": rounds,
        "extra_factory_calls": len(calls) - rounds,
        "inconsistent_containers": mismatches,
        "cached_reads_per_second": round(workers * reads / (max(ends) - min(starts))),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--threads", type=int, default=6)
    parser.add_argument("--rounds", type=int, default=1000)
    args = parser.parse_args()
    if args.rounds < 1 or args.threads < 1:
        parser.error("--rounds and --threads must be positive")
    result = run(args.threads, args.rounds)
    report = {
        "python": platform.python_version(),
        "gil_enabled": getattr(sys, "_is_gil_enabled", lambda: True)(),
        **result,
    }
    json.dump(report, sys.stdout, indent=2)
    sys.stdout.write("\n")
    if result["extra_factory_calls"] or result["inconsistent_containers"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
