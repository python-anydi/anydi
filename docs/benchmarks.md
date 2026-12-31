# Performance benchmarks

## Resolving a chain of ten objects

The comparison measures one chain of dependencies across ten Python
libraries. The tests use synchronous calls and lightweight constructors.
Application code, I/O and async resource management are outside the timed work.

![Singleton, transient and scoped resolution times for ten Python DI frameworks](assets/frameworks.svg)

The chart estimates the time for **100,000 operations** from the median time
per operation on CPython 3.14.0 (Apple M1 Pro, macOS arm64). Shorter bars
are faster. The axis uses milliseconds on a logarithmic scale, so equal
distances represent equal ratios. Bar labels use seconds for values of
1,000 ms or more. Bold values mark the lowest median for each scenario.
The chart lists libraries alphabetically.

The framework comparison and both chain-length experiments use AnyDI
[`0.100.0`](https://github.com/python-anydi/anydi/tree/0.100.0).
See [first resolution and ASGI requests](#first-resolution-and-asgi-requests)
for the comparison with `0.96.0`.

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

For cached lookups, Dependency Injector took 78.2 ns and AnyDI took 80.7 ns.
AnyDI had the lowest median for fresh chains (600 ns) and scoped requests
(1.74 µs). Dishka followed at 976 ns and 1.84 µs respectively.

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

Across the six chain lengths, AnyDI added **7.2–8.4 ms** per 100,000 calls
in this run. For ten objects, direct construction took **52.1 ms** and AnyDI
took **59.3 ms**. The difference between the unrounded medians was **7.2 ms**,
or about **72 ns per call**.

Each of **nine fresh Python processes** ran all 36 combinations in shuffled
order, with 2,000 warmup calls before each timed batch. Dependency Injector
uses a chain of `Factory` providers. Injector uses `noscope` bindings.
Compare medians within each experiment. Machine load can vary between runs.

Run `make benchmark-overhead` to repeat the experiment.
[Download all 324 batch timings and package versions](assets/scaling-overhead.json).

## Total construction time

This [separate experiment](https://github.com/python-anydi/anydi/blob/main/benchmarks/scaling.py)
uses the five libraries with the lowest transient medians in the ten-library
comparison. Each call builds a fresh chain of **1, 2, 4, 6, 8 or
10 objects**. The dashed line below shows the time for direct construction.
Shading spans the 25th to 75th percentiles.

![Time to build 100,000 chains with AnyDI, Dishka, Kink, Inject, Wireup and direct constructors](assets/scaling.svg)

Among the five libraries, Kink had the lowest median for a single object
(**12.8 ms** per 100,000 calls). AnyDI had the lowest median at the other
five lengths tested, including **59.3 ms** for chains of ten objects.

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

## First resolution and ASGI requests

The [raw results](assets/runtime.json) compare AnyDI `0.96.0` and `0.100.0`
on CPython 3.14.0, Apple M1 Pro, macOS arm64. Each column shows the median
of eight fresh processes. The runner alternates which version runs first
and keeps the dependencies fixed. The same setup also produced a
[second series of eight pairs](assets/runtime-repeat.json).

### Compiling resolvers

| Operation | 0.96.0 | 0.100.0 |
| --- | ---: | ---: |
| First singleton chain in a new process | 0.544 ms | 0.556 ms |
| First singleton chain in a subsequent container | 0.079 ms | 0.078 ms |
| Resolve all 1,000 nodes in a balanced tree | 9.21 ms | 8.82 ms |
| Cached singleton | 50.2 ns | 51.6 ns |
| Cached async singleton | 98.6 ns | 98.9 ns |
| Cached async lookup in an open request | 163.2 ns | 162.2 ns |
| Transient chain | 606.6 ns | 587.5 ns |

The timer starts after `build()`. The first call compiles resolvers and
constructs the ten objects. In both versions, providers that generate identical
Python code can reuse it even within the first chain. Each provider keeps
its own factory, defaults and scope state. The process caches up to 128
programs.

Each worker then builds nine fresh containers and reports the median first
lookup. The tree runs later in the same worker, with one lookup per node
in parent-first order. Repeated constructor shapes benefit most from reuse.

### FastAPI throughput

| FastAPI route | 0.96.0 run (requests/s) | 0.100.0 run (requests/s) |
| --- | ---: | ---: |
| Manual construction | 10,016 | 9,892 |
| FastAPI `Depends` | 6,667 | 6,688 |
| AnyDI | 7,921 | 8,132 |
| Dishka | 8,582 | 8,725 |
| Wireup | 4,548 | 4,750 |

Only the AnyDI implementation changes between columns. The other routes
show run-to-run variation. Each route constructs the same ten objects for
each request and returns the same JSON string. The native FastAPI route
uses ten async dependencies. Dishka and Wireup use their FastAPI integrations
with request-scoped providers. AnyDI uses `RequestScopedMiddleware` and
`Inject()`. The injected parameter looks up the container on the event
loop, saving a trip to a worker thread.

HTTPX sends 20 warmup requests and 1,000 timed requests sequentially through
its in-process ASGI transport. These numbers include client overhead and
exclude network I/O. They don't measure concurrent throughput.

Calling the Starlette middleware and an `@container.inject` handler directly
took **3.69 µs** on `0.96.0` and **3.61 µs** on `0.100.0`. This
measurement covers 10,000 fresh HTTP scopes after 20 warmups and excludes
routing, response serialization and the client.

## Startup and requests

![Registration, memory, async scopes and first resolution in AnyDI 0.96.0 and 0.100.0](assets/runtime.svg)

### Registration, validation and memory

| Version | Providers | Register (ms) | Build (ms) | Check (ms) | Peak (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0.96.0 | 100 | 0.829 | 0.165 | 0.194 | 0.044 |
| 0.100.0 | 100 | 0.847 | 0.167 | 0.198 | 0.040 |
| 0.96.0 | 1,000 | 11.435 | 1.602 | 1.749 | 0.332 |
| 0.100.0 | 1,000 | 10.752 | 1.604 | 1.710 | 0.328 |
| 0.96.0 | 10,000 | 86.538 | 17.273 | 19.521 | 3.090 |
| 0.100.0 | 10,000 | 86.757 | 17.419 | 19.727 | 3.086 |

Each class except the root takes its parent as its only dependency. The
runner generates the classes before timing registration, which includes
creating the container. It times `build()` after registration and runs
`check()` on a separate container with the same graph.

The memory column shows peak Python allocations during registration and
build in a separate pass with `tracemalloc`. It excludes the prebuilt
classes, resolver compilation and memory outside the Python allocator.

### Starting a container without resources

After resolving ten singletons, the runner calls `start()` and `astart()`
100,000 times each. These numbers exclude registration, validation and
resource initialization.

| Operation | 0.96.0 | 0.100.0 |
| --- | ---: | ---: |
| `start()` | 51.4 ns | 51.3 ns |
| `astart()` | 89.7 ns | 88.7 ns |

### Resolving a chain and serving a request

| Operation | 0.96.0 | 0.100.0 |
| --- | ---: | ---: |
| Open and close an empty async request | 621.5 ns | 613.5 ns |
| Open an async request, resolve twice and close | 2.528 µs | 2.457 µs |

Each process averages one million calls for each cached singleton lookup,
100,000 calls for the transient, scoped cache and empty request cases, and
1,000 full async requests.

### Repeat measurements

The following table shows the second run on the same machine. Compare
the variation across both runs before interpreting small differences.

| Operation | 0.96.0 | 0.100.0 |
| --- | ---: | ---: |
| First singleton chain | 0.546 ms | 0.551 ms |
| Cached singleton | 50.7 ns | 51.8 ns |
| Async request with two lookups | 2.487 µs | 2.498 µs |
| FastAPI with manual construction | 9,899 requests/s | 9,892 requests/s |
| FastAPI with AnyDI | 8,107 requests/s | 7,975 requests/s |

### Reproduce the runtime comparison

Fetch both release tags and run the following command from the repository root.

```sh
uv run --locked --group benchmarks python -m benchmarks.runtime --rounds 8 0.96.0 0.100.0
```

The runner writes `.benchmarks/runtime.json`. To test a local change, replace
`0.100.0` with `checkout`. See the [benchmark instructions](https://github.com/python-anydi/anydi/blob/main/benchmarks/README.md#anydi-startup-and-requests)
to render the chart. The [earlier report](https://github.com/python-anydi/anydi/blob/0.100.0/docs/benchmarks.md#startup-and-requests)
covers the changes from `0.95.0` to `0.96.0`.

## Overlapping FastAPI requests

In this [local run](assets/load.json), each row covers 10,000 requests on
`CPython 3.14.0` on macOS arm64 with `AnyDI 0.100.0`.
The package code matches [the measured commit](https://github.com/python-anydi/anydi/commit/a4ed886bc6f1615dd71fe8d32c343d0ef2440ec0).
Each worker runs on the same event loop and waits for its response before
sending the next request. The in-process `HTTPX` client skips network I/O.

| Workers | Requests/s | p50 | p95 | p99 |
| ---: | ---: | ---: | ---: | ---: |
| 1 | 6,915 | 0.138 ms | 0.148 ms | 0.238 ms |
| 10 | 7,473 | 1.293 ms | 1.658 ms | 1.739 ms |
| 100 | 7,007 | 14.123 ms | 15.644 ms | 16.067 ms |
| 500 | 6,909 | 72.458 ms | 74.574 ms | 78.096 ms |

The route uses a singleton configuration and nine request-scoped objects.
It yields to other tasks before checking a lazy reference against the
injected application. These timings include the scope checks and scheduling.
The sequential throughput benchmark uses a different route.

A separate pass sent 100,000 requests with 100 workers. After each batch
of 10,000 requests, the runner forced garbage collection. No tracked
`Application` instance survived any collection. At the end, `tracemalloc`
reported 58,950 bytes of live allocations and a peak of 3,401,668 bytes.
Those figures cover allocations during the pass, including the test client.
They exclude memory allocated before tracing started.

Run `make benchmark-load` to repeat both measurements.

## Creating lazy references

The [seven paired runs](assets/pressure.json) compare the median time to
create one `Container.ref()` per distinct singleton. Each sample starts a
new process. The timer excludes provider registration, build and first access.

| References | `0.96.0` | `0.100.0` |
| ---: | ---: | ---: |
| 6 | 31.3 µs | 28.7 µs |
| 100 | 166 µs | 121 µs |
| 1,000 | 4.58 ms | 1.01 ms |
| 5,000 | 102.95 ms | 9.71 ms |

The container tracks each dependency in a dictionary so repeated references
keep their original validation order. For 5,000 references, the median fell by about 91%.

### Resolver cache reuse

The same run resolved 256 classes that each take one keyword-only argument
of type `Config`. A second container then resolved them in the same order.
The counts include the shared `Config` resolver.

| Argument names | First pass hits / misses | Second pass hits / misses | Cached entries |
| --- | ---: | ---: | ---: |
| Same name | 255 / 2 | 257 / 0 | 2 |
| Distinct names | 0 / 257 | 0 / 257 | 128 |

Distinct keyword names change the generated code. In this example the
access order evicts each entry before the second pass reaches it.
Both versions showed the same counts. With both tags available locally,
run `make benchmark-pressure VERSIONS="0.96.0 0.100.0"` to repeat the
comparison. Replace `0.100.0` with `checkout` to test your working tree.
