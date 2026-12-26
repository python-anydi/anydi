# Performance benchmarks

## Resolving a chain of ten objects

We measured the time to resolve a single chain of dependencies in nine Python
libraries. The tests use synchronous calls and lightweight constructors.
Application code, I/O and async resource management are outside the timed work.

![Singleton, transient and scoped resolution times for nine Python DI frameworks](assets/frameworks.svg)

The chart estimates the time for **100,000 operations** from the median time
per operation on CPython 3.13.8 (Apple M1 Pro, macOS arm64). Shorter bars
are faster. The axis uses milliseconds on a logarithmic scale, so equal
distances represent equal ratios. Bar labels use seconds for values of
1,000 ms or more. Bold values mark the lowest median for each scenario.
The chart lists libraries alphabetically.

All three experiments used [the code shipped in `AnyDI` 0.84.0](https://github.com/python-anydi/anydi/commit/b2957bacc5ee465b11e1cd6b8499a5090fef8265).
The raw data and HTML report show 0.83.0 because the package metadata still
had that version when the benchmarks ran.

[Explore all 27 results, quartiles and package versions](assets/benchmarks.html)
or [download the measurement summary](assets/frameworks.json).

### What each bar measures

All nine frameworks resolve the same synchronous [chain of ten classes](https://github.com/python-anydi/anydi/blob/main/benchmarks/graph.py)
from `Config` to `Application`. Registration, startup, warmup and correctness
checks happen outside the timed section.

* **Singleton** retrieves the cached application once.
* **Transient** creates a fresh application and all nine of its dependencies.
* **Scoped** simulates a request with two lookups of the same application.
  The timer includes setup and cleanup. Both lookups must return the same
  instance, and all ten objects must change between requests.

In this run, Dependency Injector had the lowest median for cached lookups,
AnyDI for fresh chains and Dishka for scoped lookups.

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

We compared AnyDI with [Dependency Injector](https://github.com/ets-labs/python-dependency-injector),
[Injector](https://github.com/python-injector/injector), [Dishka](https://github.com/reagento/dishka)
and [Inject](https://github.com/ivankorobkov/python-inject). Among the other
eight libraries above, these four had the most GitHub stars on December 26, 2026.

Each point shows the extra time to build **100,000 fresh chains** through
the framework. At each chain length, we subtract the median time for direct
Python constructor calls from the framework's median time. The vertical axis
is logarithmic, so the zero baseline appears only in the legend.

![Overhead per 100,000 resolutions for AnyDI, Dependency Injector, Injector, Dishka and Inject](assets/scaling-overhead.svg)

Across the six chain lengths, AnyDI added **7.1–9.1 ms** per 100,000 calls
in this run. For ten objects, direct construction took **54.8 ms** and AnyDI
took **62.3 ms**, a difference of **7.5 ms**.

Each of **nine fresh Python processes** ran all 36 combinations in shuffled
order, with 2,000 warmup calls before each timed batch. Dependency Injector
uses a chain of `Factory` providers. Injector uses `noscope` bindings.

Run `make benchmark-overhead` to repeat the experiment.
[Download all 324 batch timings and package versions](assets/scaling-overhead.json).

## Total construction time

This [separate experiment](https://github.com/python-anydi/anydi/blob/main/benchmarks/scaling.py)
uses the five libraries with the lowest transient medians in the nine-library
comparison. Each call builds a fresh chain of **1, 2, 4, 6, 8 or
10 objects**. The dashed line below shows the time for direct construction.
Shading spans the 25th to 75th percentiles.

![Time to build 100,000 chains with AnyDI, Dishka, Kink, Inject, Rodi and direct constructors](assets/scaling.svg)

Among the five libraries, Inject had the lowest median for a single object
(**13.1 ms** per 100,000 calls). AnyDI had the lowest median at the other
five lengths tested, including **60.4 ms** for chains of ten objects.

### How the measurements were taken

Each measurement times **100,000 calls**. We ran two series of nine
fresh Python processes, with the same nine shuffle seeds in each series.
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
