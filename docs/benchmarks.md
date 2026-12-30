# Performance benchmarks

## Resolving a chain of ten objects

The comparison measures one chain of dependencies across ten Python
libraries. The tests use synchronous calls and lightweight constructors.
Application code, I/O and async resource management are outside the timed work.

![Singleton, transient and scoped resolution times for ten Python DI frameworks](assets/frameworks.svg)

The chart estimates the time for **100,000 operations** from the median time
per operation on CPython 3.13.8 (Apple M1 Pro, macOS arm64). Shorter bars
are faster. The axis uses milliseconds on a logarithmic scale, so equal
distances represent equal ratios. Bar labels use seconds for values of
1,000 ms or more. Bold values mark the lowest median for each scenario.
The chart lists libraries alphabetically.

The framework comparison and both chain-length experiments use
[AnyDI 0.90.0](https://github.com/python-anydi/anydi/tree/0.90.0/anydi).
See [startup and requests](#startup-and-requests) for results across versions.

[Explore all 30 results, quartiles and package versions](assets/benchmarks.html)
or [download the measurement summary](assets/frameworks.json).

### What each bar measures

All ten frameworks resolve the same synchronous [chain of ten classes](https://github.com/python-anydi/anydi/blob/main/benchmarks/graph.py)
from `Config` to `Application`. Registration, startup, warmup and correctness
checks happen outside the timed section.

* **Singleton** retrieves the cached application once.
* **Transient** creates a fresh application and all nine of its dependencies.
* **Scoped** simulates a request with two lookups of the same application.
  The timer includes setup and cleanup. Both lookups must return the same
  instance, and all ten objects must change between requests.

Dependency Injector had the lowest median for cached lookups and AnyDI for
fresh chains. For a scoped request, AnyDI took 2.14 µs and Dishka took
2.18 µs. Their interquartile ranges overlap.

### Scope implementations

The adapters model sequential requests. Some libraries manage the lifetime
directly. Others use a cache or context supplied by the benchmark, and the
timer includes that work. These results apply to the configurations below.

| Library | How the benchmark shares an instance within a request |
| --- | --- |
| [AnyDI](https://github.com/python-anydi/anydi) | Opens a `request_context()` and resolves the application twice. |
| [Dependency Injector](https://github.com/ets-labs/python-dependency-injector) | Calls the root provider twice using `ContextLocalSingleton` providers in a fresh `contextvars.Context`. The adapter never calls `reset()`. |
| [Dishka](https://github.com/reagento/dishka) | Enters a child container with `Scope.REQUEST` and uses its cache. |
| [FastDepends](https://github.com/Lancetnik/FastDepends) | Injects the same dependency into two parameters of one call using the per-call cache. |
| [Inject](https://github.com/ivankorobkov/python-inject) | Uses a fresh Python context and a provider with a `ContextVar` for each dependency. |
| [Injector](https://github.com/python-injector/injector) | Uses a custom `Scope` backed by a context-local dictionary. |
| [Kink](https://github.com/kodemore/kink) | Calls `clear_cache()` on the shared container after each pair of lookups. This models sequential requests only. |
| [Lagom](https://github.com/meadsteve/lagom) | Uses `temporary_singletons` for all ten classes during each request. |
| [Rodi](https://github.com/Neoteroi/rodi) | Opens a service scope with `create_scope()` and uses it for both lookups. |
| [Wireup](https://github.com/maldoinc/wireup) | Opens a new scope with `enter_scope()` and retrieves the application twice. |

For transient resolution, Wireup requires an active scope. The benchmark opens
one before timing and checks that every lookup creates ten new objects.

The FastDepends adapter also uses `functools.cache` on a provider for the
singleton test and calls the injected function each time. It disables
dependency caching for the transient test and casting for all three tests.

### Reproduce the comparison

From a checkout of the [AnyDI repository](https://github.com/python-anydi/anydi)
with [uv](https://docs.astral.sh/uv/) installed, run

```sh
make benchmark-frameworks
```

Open `.benchmarks/frameworks.html` to explore the results. The
[benchmark tests](https://github.com/python-anydi/anydi/blob/main/benchmarks/frameworks.py)
use [pytest-benchmark rounds](https://pytest-benchmark.readthedocs.io/en/latest/glossary.html)
with warmup. Each round measures a batch of calls and reports the time per call.
The number of calls varies by framework. These results come from one process,
so the quartiles show variation within that process. Repeat the run on your
target system before drawing conclusions from small differences.

## Framework overhead

This experiment compares AnyDI with [Dependency Injector](https://github.com/ets-labs/python-dependency-injector),
[Injector](https://github.com/python-injector/injector), [Dishka](https://github.com/reagento/dishka)
and [Inject](https://github.com/ivankorobkov/python-inject). The library list
stays fixed across runs.

Each point shows the extra time to build **100,000 fresh chains** through
the framework. At each chain length, the chart subtracts the median time for
direct Python constructor calls from the framework's median time. The vertical axis
is logarithmic, so the zero baseline appears only in the legend.

![Overhead per 100,000 resolutions for AnyDI, Dependency Injector, Injector, Dishka and Inject](assets/scaling-overhead.svg)

Across the six chain lengths, AnyDI added **7.4–11.1 ms** per 100,000 calls
in this run. For ten objects, direct construction took **56.2 ms** and AnyDI
took **65.9 ms**, a difference of **9.7 ms**.

Each of **nine fresh Python processes** ran all 36 combinations in shuffled
order, with 2,000 warmup calls before each timed batch. Dependency Injector
uses a chain of `Factory` providers. Injector uses `noscope` bindings.
Other local tests ran during part of this experiment, so machine load varied
between processes. Compare the medians within each experiment.

Run `make benchmark-overhead` to repeat the experiment.
[Download all 324 batch timings and package versions](assets/scaling-overhead.json).

## Total construction time

This [separate experiment](https://github.com/python-anydi/anydi/blob/main/benchmarks/scaling.py)
uses the five libraries with the lowest transient medians in the ten-library
comparison. Each call builds a fresh chain of **1, 2, 4, 6, 8 or
10 objects**. The dashed line below shows the time for direct construction.
Shading spans the 25th to 75th percentiles.

![Time to build 100,000 chains with AnyDI, Dishka, Wireup, Kink, Inject and direct constructors](assets/scaling.svg)

Among the five libraries, Inject had the lowest median for a single object
(**13.6 ms** per 100,000 calls). AnyDI had the lowest median at the other
five lengths tested, including **62.0 ms** for chains of ten objects.

### How the measurements were taken

Each measurement times **100,000 calls**. Two series of nine fresh
Python processes used the same nine shuffle seeds in each series.
Each process ran all 36 combinations once, with 2,000 warmup calls before
each timed batch. The timer includes the loop, function call, construction
and disposal of the objects. Before timing, the benchmark sets up the container
and checks that two calls produce separate instances of every class.

The chart below shows all **648 timed batches**, one dot per batch.
Lines connect the median times across 18 processes at each chain length.

![All 648 measurements across two series of nine processes](assets/scaling-runs.svg)

Run `make benchmark-scaling` to repeat the experiment.
[Download the raw batch timings and package versions](assets/scaling.json).
Each entry records the chain length, implementation and elapsed nanoseconds
for the entire batch.

## Startup and requests

These measurements use CPython 3.13.8 on an Apple M1 Pro running macOS.
Each value shows the median across five fresh processes. The runner rotates
the version order each round and keeps the dependencies fixed. The
[raw measurements](assets/runtime.json) include every sample and the
package versions. The `checkout` rows use the
[graph linking change](https://github.com/python-anydi/anydi/commit/fb33cd53ca41f52887e7512d4e716478c3b840cd).

### Registration, validation and memory

Each class except the root in a balanced binary tree takes its parent as
its only dependency. The runner generates the classes before it starts
the timer. Registration includes creating the container. The build timer
starts after registration. A separate registered container runs `check()`
on the same valid graph. Version 0.84.0 predates `check()`.

| Version | Providers | Register (ms) | Build (ms) | Check (ms) | Peak (MiB) |
| --- | --- | --- | --- | --- | --- |
| 0.90.0 | 100 | 1.84 | 0.48 | 0.50 | 0.06 |
| checkout | 100 | 1.52 | 0.26 | 0.31 | 0.05 |
| 0.90.0 | 1,000 | 18.35 | 4.70 | 5.53 | 0.34 |
| checkout | 1,000 | 16.57 | 2.77 | 2.69 | 0.33 |
| 0.84.0 | 10,000 | 148.84 | 36.29 | — | 5.63 |
| 0.88.0 | 10,000 | 162.05 | 53.70 | 57.79 | 3.37 |
| 0.89.0 | 10,000 | 161.87 | 50.44 | 55.02 | 3.37 |
| 0.90.0 | 10,000 | 149.72 | 48.14 | 56.75 | 3.37 |
| checkout | 10,000 | 152.87 | 28.17 | 30.52 | 3.36 |

For 10,000 providers, the checkout took 41% less time to build and 46%
less time to check the graph than 0.90.0. Registration still accounts for
most of the startup time.

The memory column shows peak Python allocations during registration and
build in a separate pass with `tracemalloc`. It excludes the prebuilt
classes and memory outside the Python allocator.

### Resolving a chain and serving a request

The runner collects garbage after imports. Each process times the first
lookup on nine fresh containers and reports the median. That lookup includes
resolver compilation and construction of ten singletons after `build()`.
Each process averages one million calls for each cached lookup and 100,000
calls for transient construction. Each of the 1,000 async requests opens a
scope, awaits two lookups of the same application and closes the scope.

| Version | First (ms) | Cached (ns) | Async cached (ns) | Transient (ns) | Async request (µs) |
| --- | --- | --- | --- | --- | --- |
| 0.84.0 | 1.60 | 63.1 | 113.5 | 687.8 | 3.63 |
| 0.88.0 | 1.61 | 58.4 | 118.5 | 701.8 | 3.26 |
| 0.89.0 | 1.33 | 59.6 | 116.3 | 686.5 | 3.54 |
| 0.90.0 | 1.68 | 62.6 | 117.7 | 664.1 | 2.86 |
| checkout | 1.26 | 58.0 | 110.1 | 650.8 | 2.94 |

FastAPI serves the same JSON response on both routes. The manual route
constructs the ten objects directly. The AnyDI route uses request-scoped
providers, middleware and injection. HTTPX sends 20 warmup requests and
then 1,000 sequential requests through its in-process ASGI transport.
The figures include client overhead and exclude network I/O.

| Version | Manual (requests/s) | AnyDI (requests/s) |
| --- | --- | --- |
| 0.84.0 | 9,148 | 3,678 |
| 0.88.0 | 9,268 | 3,370 |
| 0.89.0 | 9,050 | 3,542 |
| 0.90.0 | 9,978 | 3,954 |
| checkout | 9,975 | 3,609 |

Throughput varied substantially between processes. The AnyDI route ranged
from 2,218 to 4,730 requests/s on 0.90.0 and from 3,013 to 3,981 requests/s
on the checkout. Repeat this test on a quiet machine before attributing a
difference to a particular release.

Run `make benchmark-runtime` to measure the current checkout. To compare
releases, fetch the corresponding Git tags and run

```sh
make benchmark-runtime VERSIONS="0.84.0 0.88.0 0.89.0 0.90.0 checkout"
```
