# Framework benchmarks

Run `make benchmark-frameworks` from the repository root. This installs the
`benchmarks` dependency group from `uv.lock` and reports the median time per
operation, interquartile range and round count. Each table ranks frameworks
by median time, fastest first. The heading shows AnyDI's rank and how much
longer its median took than the fastest result in that scenario. For example,
`#2/9 (+1.1%)` means second out of nine with a 1.1% higher median.

Compare frameworks within the same Python build. When the gap is small
relative to the interquartile ranges, repeat the run before drawing conclusions.

For a quick correctness check without timing, run

```sh
uv run --locked --group benchmarks pytest benchmarks/frameworks.py benchmarks/scaling.py --benchmark-disable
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

To update the documentation from a new full run, copy the JSON and SVG to
`docs/assets/` and the HTML to `docs/assets/benchmarks.html`. Check the
descriptions in `README.md`, `docs/index.md` and `docs/benchmarks.md`.

## Cost of transient resolution

Run `make benchmark-scaling` to measure one million calls per combination
of chain length and implementation in two series of nine fresh Python processes.
This separate experiment compares AnyDI and Dishka with explicit Python constructors.
The output files in `.benchmarks/` are `scaling.json`, `scaling.svg` and
`scaling-runs.svg`.

To refresh the chain-length charts, copy all three files to `docs/assets/` and check the
numbers in `README.md`, `docs/index.md` and `docs/benchmarks.md`. To render
the committed measurements without timing the workloads again, run

```sh
uv run --locked --group benchmarks python -m benchmarks.scaling --render docs/assets/scaling.json
```
