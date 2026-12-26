# Performance benchmarks

## Comparing nine DI frameworks

![Singleton, transient and scoped resolution times for nine Python DI frameworks](assets/frameworks.svg)

The chart estimates **seconds per million operations** from the median time
per operation on CPython 3.13.8 (Apple M1 Pro, macOS arm64). Shorter bars
are faster. The scale is logarithmic, so equal distances represent equal
ratios. Each label gives the absolute time. Bold values mark the lowest
median for each scenario. Frameworks are sorted by transient time.

Both benchmarks use [AnyDI at commit `b2957ba`](https://github.com/python-anydi/anydi/commit/b2957bacc5ee465b11e1cd6b8499a5090fef8265),
which includes the singleton optimization from [PR #339](https://github.com/python-anydi/anydi/pull/339).

[Explore all 27 results, quartiles and package versions](assets/benchmarks.html)
or [download the measurement summary](assets/frameworks.json).

### What each bar measures

All nine frameworks resolve the same synchronous [chain of ten classes](https://github.com/python-anydi/anydi/blob/main/benchmarks/graph.py)
from `Config` to `Application`. Registration, startup, warmup and correctness
checks happen outside the timed section.

* **Singleton** retrieves the cached application once.
* **Transient** creates a fresh application and all nine of its dependencies.
* **Scoped** opens a fresh request scope, retrieves the application twice and
  closes the scope. Both lookups must return the same instance. All ten
  instances must change between requests.

AnyDI had the lowest transient time. Dependency Injector led on cached
singletons. Dishka and AnyDI were close in the scoped benchmark, with
estimated times of 2.071 s and 2.111 s per million requests.

### Scope implementations

The chart measures the following implementations, including the cost of
any extra caching or cleanup they require.

* **AnyDI, Dishka and Rodi** use their request or scope APIs.
* **Dependency Injector** uses `ContextLocalSingleton` in a fresh
  `contextvars.Context` for each request. The benchmark never calls `reset()`.
* **Lagom** uses `temporary_singletons` for the duration of a request.
* **Inject** uses context-local providers. **Injector** uses a custom
  `Scope` with a context-local cache. Each request runs in a fresh context.
* **Kink** clears its container cache after each pair of lookups. This
  models sequential requests and does not provide concurrent request isolation.
* **FastDepends** resolves the same dependency twice within one injected
  call for the scoped case. The singleton case uses a provider wrapped with
  `functools.cache` and measures the FastDepends lookup on every call.
  The transient case disables dependency caching. All cases disable casting.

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

## How much time does dependency injection add?

The [chain-length benchmark](https://github.com/python-anydi/anydi/blob/main/benchmarks/scaling.py)
compares explicit Python constructors with AnyDI and Dishka, the two fastest
frameworks in the ten-object transient comparison above. Each call creates
a fresh chain of 1, 2, 4, 6, 8 or 10 objects. The benchmark checks the type
and identity of every object before timing.

![Seconds for one million calls by chain length](assets/scaling.svg)

For ten objects the median was **0.528 s** for direct constructors,
**0.603 s** for AnyDI and **0.972 s** for Dishka. Across the six chain lengths,
AnyDI added 73 to 90 milliseconds per million calls compared with direct
construction.

### How the measurements were taken

Each measurement times **one million calls**. We ran two series of nine
fresh Python processes, with the same nine shuffle seeds in each series.
Each process ran all 18 combinations once, with 20,000 warmup calls before
each timed batch. The timer includes the loop, function call, construction
and disposal of the objects. Container setup and validation happen outside
the timer.

The lines connect the medians of all 18 processes. Shading spans the 25th to
75th percentiles. The chart below shows each timed batch as a dot. All 324
measurements contributed to the results.

![All 324 measurements across two series of nine processes](assets/scaling-runs.svg)

Run `make benchmark-scaling` to repeat the experiment.
[Download the raw batch timings](assets/scaling.json) for CPython 3.13.8,
AnyDI at `b2957ba` and Dishka 1.10.1 on an Apple M1 Pro running macOS 14.2.1.
Each entry records the chain length, implementation and elapsed nanoseconds
for the entire batch.
