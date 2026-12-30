# Performance benchmarks

## Resolving a chain of ten objects

The comparison measures one chain of dependencies across ten Python
libraries. The tests use synchronous calls and lightweight constructors.
Application code, I/O and async resource management are outside the timed work.

![Singleton, transient and scoped resolution times for ten Python DI frameworks](assets/frameworks.svg)

The chart estimates the time for **100,000 operations** from the median time
per operation on CPython 3.14.7 (Apple M1 Pro, macOS arm64). Shorter bars
are faster. The axis uses milliseconds on a logarithmic scale, so equal
distances represent equal ratios. Bar labels use seconds for values of
1,000 ms or more. Bold values mark the lowest median for each scenario.
The chart lists libraries alphabetically.

The framework comparison and both chain-length experiments use
[AnyDI commit `2f2a283`](https://github.com/python-anydi/anydi/tree/2f2a2833adc50e3bcdf98d6414982e70922f50bd/anydi).
The package metadata still reports `0.94.0` for this development build.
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

For cached lookups, Dependency Injector took 87.3 ns and AnyDI took 88.0 ns.
Their interquartile ranges overlap. AnyDI had the lowest median for fresh
chains (653 ns) and scoped requests (1.77 µs). Dishka followed at 1.04 µs
and 1.89 µs respectively.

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

Across the six chain lengths, AnyDI added **6.1–13.1 ms** per 100,000 calls
in this run. For ten objects, direct construction took **55.3 ms** and AnyDI
took **68.3 ms**. The difference between the unrounded medians was **13.1 ms**,
or about **131 ns per call**.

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

![Time to build 100,000 chains with AnyDI, Dishka, Kink, Wireup, Inject and direct constructors](assets/scaling.svg)

Among the five libraries, Kink had the lowest median for a single object
(**13.2 ms** per 100,000 calls). AnyDI had the lowest median at the other
five lengths tested, including **64.8 ms** for chains of ten objects.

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

The [raw results](assets/asgi.json) compare [0.95.0](https://github.com/python-anydi/anydi/tree/0.95.0)
with [commit `ff0a51b`](https://github.com/python-anydi/anydi/commit/ff0a51bb3e011ebc05e87a576d95e29113150eb6)
(`checkout`). Each column shows the median of eight fresh processes on
CPython 3.14.7, Apple M1 Pro, macOS arm64. The runner alternates which
version runs first. All workers use the same dependencies.

### Compiling resolvers

| Operation | 0.95.0 | `ff0a51b` |
| --- | ---: | ---: |
| First singleton chain in a new process | 1.759 ms | 0.577 ms |
| First singleton chain in a subsequent container | 1.372 ms | 0.082 ms |
| Resolve all 1,000 nodes in a balanced tree | 152.06 ms | 10.18 ms |
| Cached singleton | 55.1 ns | 56.7 ns |
| Cached async singleton | 103.4 ns | 105.6 ns |
| Cached async lookup in an open request | 171.5 ns | 175.2 ns |
| Transient chain | 627.1 ns | 636.1 ns |

The timer starts after `build()`. The first call compiles resolvers and
constructs the ten objects. Providers that generate identical Python code
can reuse that code even within the first chain. Each provider keeps its own
factory, defaults and scope state. The process caches up to 128 programs.

Each worker then builds nine fresh containers and reports the median first
lookup. The tree runs later in the same worker, with one lookup per node
in parent-first order. Repeated constructor shapes benefit most from reuse.

### Request throughput

| FastAPI route | 0.95.0 run (requests/s) | `ff0a51b` run (requests/s) |
| --- | ---: | ---: |
| Manual construction | 8,506 | 8,904 |
| FastAPI `Depends` | 5,945 | 6,054 |
| AnyDI | 3,938 | 7,345 |
| Dishka | 7,842 | 7,607 |
| Wireup | 4,039 | 3,996 |

Only the AnyDI implementation changes between columns. The other routes
show run-to-run variation. Each route constructs the same ten objects for
each request and returns the same JSON string. The native FastAPI route
uses ten async dependencies. Dishka and Wireup use their FastAPI integrations
with request-scoped providers. AnyDI uses `RequestScopedMiddleware` and
`Inject()`. The injected parameter now looks up the container on the event
loop, saving a trip to a worker thread.

HTTPX sends 20 warmup requests and 1,000 timed requests sequentially through
its in-process ASGI transport. These numbers include client overhead and
exclude network I/O. They don't measure concurrent throughput.

Calling the Starlette middleware and an `@container.inject` handler directly
took **4.17 µs** per request on 0.95.0 and **3.83 µs** on `ff0a51b`. This
measurement covers 10,000 fresh HTTP scopes after 20 warmups and excludes
routing, response serialization and the client.

To repeat this comparison, check out `ff0a51b`, fetch the `0.95.0` tag
and run `uv run --locked --group benchmarks python -m benchmarks.runtime --rounds 8 0.95.0 checkout`.

## Startup and requests

This comparison uses [`0.94.0`](https://github.com/python-anydi/anydi/tree/0.94.0)
and [commit `2f2a283`](https://github.com/python-anydi/anydi/commit/2f2a2833adc50e3bcdf98d6414982e70922f50bd),
labelled `checkout` in the [raw measurements](assets/runtime.json).
Each value is the median of eight fresh processes per version on CPython
3.14.7, Apple M1 Pro, macOS arm64. The runner alternates which version runs
first and keeps the dependencies fixed.

![Startup, peak memory and async request medians for 0.94.0 and commit 2f2a283](assets/runtime.svg)

### Registration, validation and memory

In a balanced tree of 10,000 providers, registration took **41% less time**
and `build()` took **30% less time**. Peak traced memory fell by **10%**.

| Version | Providers | Register (ms) | Build (ms) | Check (ms) | Peak (MiB) |
| --- | ---: | ---: | ---: | ---: | ---: |
| 0.94.0 | 100 | 1.856 | 0.265 | 0.317 | 0.051 |
| `2f2a283` | 100 | 1.103 | 0.182 | 0.263 | 0.044 |
| 0.94.0 | 1,000 | 17.827 | 2.865 | 3.028 | 0.337 |
| `2f2a283` | 1,000 | 9.939 | 1.898 | 2.150 | 0.332 |
| 0.94.0 | 10,000 | 175.395 | 29.842 | 32.897 | 3.435 |
| `2f2a283` | 10,000 | 103.181 | 20.835 | 26.368 | 3.090 |

Each class except the root takes its parent as its only dependency. The
runner generates the classes before timing registration, which includes
creating the container. It times `build()` after registration and runs
`check()` on a separate container with the same graph.

The memory column shows peak Python allocations during registration and
build in a separate pass with `tracemalloc`. It excludes the prebuilt
classes, resolver compilation and memory outside the Python allocator.

### Starting a container without resources

After resolving ten singletons, the runner calls `start()` and `astart()`
100,000 times each. With no resources to open, AnyDI can skip recording
which instances to preserve if startup fails.

| Operation | 0.94.0 | `2f2a283` |
| --- | ---: | ---: |
| `start()` | 1,422.9 ns | 60.8 ns |
| `astart()` | 1,461.9 ns | 105.6 ns |

These numbers exclude registration, validation and resource initialization.

### Resolving a chain and serving a request

A cached `aresolve()` inside an open request took **28% less time**.
The full request, including construction and cleanup, took **3.4% more
time** in this series.

| Operation | 0.94.0 | `2f2a283` |
| --- | ---: | ---: |
| First singleton lookup after build | 1.90 ms | 2.00 ms |
| Cached singleton | 61.9 ns | 64.0 ns |
| Cached async singleton | 123.8 ns | 118.1 ns |
| Transient chain | 702.6 ns | 669.4 ns |
| Cached async lookup in an open request | 252.9 ns | 181.3 ns |
| Open and close an empty async request | 741.6 ns | 706.9 ns |
| Open an async request, resolve twice and close | 2.99 µs | 3.09 µs |

Each process reports the median first lookup across nine fresh containers.
That lookup includes compiling resolvers and constructing ten singletons.
The runner averages one million calls for each cached singleton lookup,
100,000 calls for the transient, scoped cache and empty request cases, and
1,000 full async requests.

In a [second series of eight pairs](assets/runtime-repeat.json), the
cached scoped lookup went from 229.8 to 168.3 ns. The full request went
from 2.64 to 2.62 µs. Both series show a faster cache hit, but the
direction of the small change in total request time varied.

### FastAPI throughput

FastAPI serves the same JSON response on both routes. The manual route
constructs the ten objects directly. The AnyDI route uses request-scoped
providers, middleware and injection. HTTPX sends 20 warmup requests and
then 1,000 sequential requests through its in-process ASGI transport.
The figures include client overhead and exclude network I/O.

| Version | Manual (requests/s) | AnyDI (requests/s) | AnyDI range (requests/s) |
| --- | ---: | ---: | ---: |
| 0.94.0 | 7,185 | 3,110 | 2,608–4,322 |
| `2f2a283` | 7,319 | 3,044 | 2,435–3,943 |

The difference between medians was small relative to the variation between
processes. Repeat the test on your target system before drawing conclusions.

### Reproduce the runtime comparison

For this earlier comparison, check out `0.95.0`, fetch the `0.94.0` tag and run
`uv run --locked --group benchmarks python -m benchmarks.runtime --rounds 8 0.94.0 checkout`
from the repository root. The runner writes `.benchmarks/runtime.json`.
See [the benchmark instructions](https://github.com/python-anydi/anydi/blob/main/benchmarks/README.md#anydi-startup-and-requests)
to render the chart. The [earlier comparison](https://github.com/python-anydi/anydi/blob/0.94.0/docs/benchmarks.md#startup-and-requests)
covers older releases on CPython 3.13.8.
