# Framework benchmarks

Run `make benchmark-frameworks` from the repository root. This installs the
`benchmarks` dependency group from `uv.lock` and reports the median time per
operation, interquartile range and round count. The charts estimate the time
for 100,000 operations from the per-operation median. Each table ranks frameworks
by median time, fastest first. The chart lists libraries alphabetically and
marks the lowest median for each scenario in bold.

Compare frameworks within the same Python build. When the gap is small
relative to the interquartile ranges, repeat the run before drawing conclusions.

For a quick correctness check without timing, run

```sh
uv run --locked --group benchmarks pytest benchmarks/frameworks.py benchmarks/scaling.py benchmarks/runtime.py --benchmark-disable
```

All cases use the same synchronous chain of ten classes from `Config` to
`Application`. Registration, initial resolution and correctness checks happen
outside the timed operation.

| Scenario | Timed operation |
| --- | --- |
| Singleton | Resolve the cached application once. |
| Transient | Resolve the application once, creating all ten objects. |
| Scoped | Enter a fresh scope, resolve the application twice and exit the scope. |

The tests check that both lookups in a request return the same application
and that every object changes between requests and between transient calls.

See [the scope implementations](../docs/benchmarks.md#scope-implementations)
for the custom caches and cleanup used by each adapter.

CI validates the workloads without timing them. The AnyDI regression
benchmarks in `tests/test_benchmarks.py` run separately under CodSpeed.

## Reports

The command creates `.benchmarks/frameworks.svg` and a detailed
`.benchmarks/frameworks.html` on the current interpreter. Timing summaries
are saved to `.benchmarks/frameworks.json`. To regenerate the chart and report
from the committed data, run

```sh
uv run --locked --group benchmarks python -m benchmarks.report docs/assets/frameworks.json
```

For a development build, record the full commit hash in the top-level
`anydi_commit` field of each JSON file before rendering. The chart and HTML
report then identify the checkout alongside the installed package version.
You can override the SVG label with `--anydi-label`.

To update the documentation from a new full run, copy the JSON and SVG to
`docs/assets/` and the HTML to `docs/assets/benchmarks.html`. Check the
descriptions in `README.md`, `docs/index.md` and `docs/benchmarks.md`.

## Cost of transient resolution

Both experiments use the same adapters as the comparison and direct Python
constructors as the baseline. They time batches of **100,000 calls** after
2,000 warmup calls and write separate results to `.benchmarks/`.

* `make benchmark-overhead` runs each case in nine fresh
  processes. The [four comparison libraries](../docs/benchmarks.md#framework-overhead)
  are fixed so the selection works offline. The runner saves `scaling-overhead.json`
  and `scaling-overhead.svg`. The chart subtracts the direct Python median from
  each framework's median at the same chain length.
* `make benchmark-scaling` runs each case in two series
  of nine fresh processes. It selects the five lowest transient medians from
  `docs/assets/frameworks.json`. Update that file first when refreshing the
  comparison. The runner saves `scaling.json`, `scaling.svg` and `scaling-runs.svg`.

To refresh either experiment, copy its files to `docs/assets/` and
check the numbers in `docs/benchmarks.md`. To render the committed measurements
without timing the workloads again, run

```sh
uv run --locked --group benchmarks python -m benchmarks.scaling --overhead --render docs/assets/scaling-overhead.json
uv run --locked --group benchmarks python -m benchmarks.scaling --render docs/assets/scaling.json
```

## Concurrent singleton resolution

Run the same workload on both Python builds from the repository root.

```sh
uv run --locked --python 3.14 python -m benchmarks.concurrency --rounds 10000
uv run --locked --python 3.14t python -m benchmarks.concurrency --rounds 10000
```

Check `gil_enabled` in the JSON output. Six threads race to resolve the
same singleton in each prebuilt container. An extra factory call or a
difference in object identity fails the run. A clean run cannot rule out
every possible schedule.

The final measurement counts cached reads per second across all workers
using the last container. It excludes registration, first resolution and
thread creation. Vary `--threads` and repeat the run to assess throughput.
CI checks correctness only.

## AnyDI startup and requests

Run `make benchmark-runtime` to measure the current checkout. To compare it
with a release, fetch the corresponding Git tag and run

```sh
uv run --locked --group benchmarks python -m benchmarks.runtime --rounds 8 0.100.0 checkout
```

The runner extracts only `anydi/` from each local tag into a temporary directory.
All workers use the same interpreter, dependencies and benchmark code. Each
round rotates the starting version. Each version runs in a fresh process.
The command prints medians and saves all samples to `.benchmarks/runtime.json`.
Use `uv run --locked --group benchmarks python -m benchmarks.runtime --rounds 1`
for a quick local run.

To chart two versions, run `python -m benchmarks.report --runtime` in the
benchmark environment. The first version supplies the baseline. Each row
compares medians. To regenerate the published chart from the committed data, run

```sh
uv run --locked --group benchmarks python -m benchmarks.report --runtime docs/assets/runtime.json
```

Copy `.benchmarks/runtime.svg` and the matching JSON to `docs/assets/`
when you refresh the results. CI checks that the chart matches the data.

The first lookup in each worker (`first_ns`) includes cold compilation of the
ten-class singleton chain. The next nine measurements each use a fresh
container in the same process. Their median (`next_container_ns`) includes
any reuse of compiled code. Both timings exclude registration and build.
`tree_1000_ns` times one lookup per node in a separate, prebuilt tree of
1,000 singletons in the same worker.

The runner also times cache hits, transient construction and repeated
`start()` and `astart()` calls with warm singletons and no resources to open.
It measures an empty async request, a cache hit inside an open request and
two lookups in a fresh request separately. The FastAPI comparison runs
manual construction, native async dependencies, Dishka, Wireup and AnyDI
through an in-process HTTPX client. The Starlette measurement calls the
middleware and injected handler directly. See the [request benchmarks](../docs/benchmarks.md#first-resolution-and-asgi-requests).

The startup tests use balanced trees with 100, 1,000 and
10,000 providers. Each non-root class takes its parent as its only argument.
Graph generation, container registration, validation and the first call are
separate steps. A separate pass enables tracemalloc during registration and
build. See [the methodology](../docs/benchmarks.md#startup-and-requests).

CI runs a small correctness check with `pytest benchmarks/runtime.py`.
CodSpeed measures first resolution, build and both successful and failing
checks in `tests/test_benchmarks.py`. The build and first resolution
benchmarks create a fresh container outside each timed operation.

## Overlapping requests and memory

Run `make benchmark-load > .benchmarks/load.json` after creating the
`.benchmarks` directory. For a shorter run without memory tracing, use

```sh
uv run --locked --group benchmarks python -m benchmarks.load --workers 1 10 --requests 500 --memory 0
```

Each worker sends its next request as soon as it checks the last response.
The request count applies to each concurrency level, split across the workers.
The runner warms up each level, then times each `HTTPX` call and reports
nearest-rank percentiles. Throughput includes response checks. The route
yields once and checks that the lazy reference and the injected object
give it the same bound method. The run fails if fewer requests overlap than
the number of workers.

The memory pass uses up to 100 workers. It tracks application objects with
weak references and checks them after each collection. The byte counts
include the client, the server and the measurements themselves. Run with
assertions enabled so the identity and lifetime checks execute.

## References and resolver cache

To compare the current checkout with a local tag, run

```sh
make benchmark-pressure VERSIONS="0.100.0 checkout"
```

The JSON contains seven samples per version. The runner alternates the
order and starts a fresh process for each sample. It times creation of
one `Container.ref()` per registered class, excluding registration, build
and first access. The first size includes the first reference in the process.

The cache measurement starts with an empty resolver code cache for each
scenario. It resolves the same classes in the same order in two fresh
containers. Each class takes a single keyword-only dependency on `Config`.
One scenario reuses the argument name. The other gives every class a
different argument name. Each pass counts hits and misses separately.

CI checks both runners with small inputs. CodSpeed times 1,000 warm
singleton lookups per synchronous sample to reduce harness overhead. The
batch has its own baseline. The generic alias benchmarks measure the first
resolution in a fresh container and 1,000 lookups after resolving the
canonical specialization. The single-call scope benchmark still invokes
`Application.start()`.

The warm HTTP request scope benchmark runs 100 requests through Starlette
middleware on a single asyncio loop per sample. It runs one untimed batch
on that loop first, so resolver compilation and worker startup happen outside
the measurement. Each request still enters and exits its own isolated scope.
The warm benchmark has a separate baseline from the previous measurement
that included loop startup and shutdown.

## Generic providers

Compare local tags from 0.101.0 onward with the current checkout using

```sh
make benchmark-generics VERSIONS="0.101.0 checkout" > generics.json
```

The runner rotates the version order across six rounds in fresh processes.
Each registration sample creates 10, 100, 500 or 1,000 distinct open aliases,
then measures the time to register 1,000 unrelated classes in that container.
The specialization samples use 1,000 precomputed keys for one interface.
Explicit registrations cover both empty constructors and constructors that
accept a shared database instance. Each mode measures registration and build,
the first lookup of every key, and the
mean cost of 250,000 cached lookups of the first key. A separate tracemalloc
pass records live Python allocations after warming all keys and running GC.
It excludes model and input key construction. Compare each mode across versions.
Only the alias mode also exposes each singleton through its implementation type.

CodSpeed tracks registration of 250 open aliases alongside the first and
cached lookups described above.
