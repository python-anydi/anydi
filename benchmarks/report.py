"""Render the framework comparison, chain-length and runtime benchmarks."""

import argparse
import json
from collections import defaultdict
from math import ceil, floor, log2, log10
from operator import itemgetter
from pathlib import Path
from statistics import median, quantiles
from typing import Literal

from benchmarks import BATCH_SIZE

NAMES = {
    "anydi": "AnyDI",
    "dependency-injector": "Dependency Injector",
    "dishka": "Dishka",
    "fast-depends": "FastDepends",
    "inject": "Inject",
    "injector": "Injector",
    "kink": "Kink",
    "lagom": "Lagom",
    "rodi": "Rodi",
    "wireup": "Wireup",
}
REQUEST_NOTE = (
    "Dependency Injector uses ContextLocalSingleton in a fresh "
    "contextvars.Context per request. No manual reset()."
)


def rank_scenarios(benchmarks):
    scenarios = defaultdict(list)
    for row in benchmarks:
        scenario = row["name"].partition("[")[0].removeprefix("test_")
        scenarios[scenario].append(row.copy())

    for scenario, rows in scenarios.items():
        rows.sort(key=itemgetter("median"))
        width = len(str(len(rows)))
        # pytest-benchmark sorts by name and has no built-in median sort.
        for index, row in enumerate(rows):
            if index == 0 or row["median"] != rows[index - 1]["median"]:
                rank = index + 1
            name = NAMES[row["param"]]
            row["name"] = f"{rank:0{width}}. {name}"
            row["rank"] = rank
        yield scenario, rows


def chart_ticks(rows):
    # A log axis keeps the fastest group legible across orders of magnitude.
    best = rows[0]["median"]
    end = max(1, ceil(log2(max(row["q3"] for row in rows) / best)))
    start = min(-0.15, log2(min(row["q1"] for row in rows) / best))
    for row in rows:
        row["positions"] = {
            key: round(100 * (log2(row[key] / best) - start) / (end - start), 4)
            for key in ("q1", "median", "q3")
        }
    return {
        2**i: round(100 * (i - start) / (end - start), 4)
        for i in range(0, end + 1, max(1, ceil(end / 4)))
    }


SCENARIOS = {
    "singleton": ("Singleton", "#4265bf"),
    "transient": ("Transient", "#00836c"),
    "request": ("Scoped", "#c37015"),
}


def estimated_ms(seconds: float) -> float:
    """Convert the per-operation median from pytest-benchmark to a batch estimate."""
    return seconds * BATCH_SIZE * 1000


def format_duration(ms: float, *, signed: bool = False) -> str:
    sign = "+" if signed else ""
    if round(abs(ms), 1) >= 1000:
        return f"{ms / 1000:{sign},.2f} s"
    return f"{ms:{sign},.1f} ms"


def grouped_chart(run, *, anydi_label: str | None = None):
    """Use one common logarithmic time axis across all three workloads."""
    results = defaultdict(dict)
    for scenario, rows, _ in run["charts"]:
        for row in rows:
            results[row["param"]][scenario] = row

    times = [estimated_ms(r["median"]) for r in run["rows"]]
    low = floor(log10(min(times) / 1.5) * 2) / 2
    high = ceil(log10(max(times)) * 2) / 2

    def width(ms):
        return round(606 * (log10(ms) - low) / (high - low), 2)

    ticks = []
    for power in range(floor(low), ceil(high) + 1):
        for factor in (1, 3):
            ms = factor * 10**power
            if low <= log10(ms) <= high:
                ticks.append((f"{ms:,g}", 212 + width(ms)))

    groups = []
    for key in sorted(results, key=NAMES.__getitem__):
        bars = []
        for scenario, (label, color) in SCENARIOS.items():
            row = results[key].get(scenario)
            ms = estimated_ms(row["median"]) if row else None
            bars.append(
                {
                    "label": label,
                    "color": color,
                    "width": width(ms) if ms else 0,
                    "time": format_duration(ms) if ms is not None else "—",
                    "best": row and row["rank"] == 1,
                }
            )
        version = run["versions"][key]
        if key == "anydi" and anydi_label:
            version = anydi_label
        groups.append((NAMES[key], version, bars))
    return (
        templates()
        .get_template("comparison.svg")
        .render(
            groups=groups,
            batch=f"{BATCH_SIZE:,}",
            ticks=ticks,
            legend=SCENARIOS.values(),
            height=200 + 72 * len(groups),
            python=run["python"],
            system=run["system"],
        )
    )


ScalingMode = Literal["median", "runs", "overhead"]


def write_scaling_charts(data, directory: Path, *, overhead: bool) -> None:
    modes: tuple[ScalingMode, ...] = ("overhead",) if overhead else ("median", "runs")
    for mode in modes:
        filename = "scaling.svg" if mode == "median" else f"scaling-{mode}.svg"
        (directory / filename).write_text(
            scaling_svg(data, mode) + "\n", encoding="utf-8"
        )


def time_axis(low: float, high: float):
    """Keep small differences visible when positive values span several decades."""
    if low > 0 and high >= 100 * low:
        bottom, top = log10(low) - 0.08, log10(high) + 0.08

        def log_position(value):
            return round(402 - 300 * (log10(value) - bottom) / (top - bottom), 2)

        ticks = [
            (f"{value:,g}", log_position(value))
            for power in range(floor(bottom), ceil(top))
            for value in (10**power, 2 * 10**power, 5 * 10**power)
            if bottom <= log10(value) <= top
        ]
        return log_position, ticks, True

    low, high = min(0, low), max(0, high)
    step = max(1, ceil((high - low) / 25)) * 5
    start, end = floor(low / step), max(1, ceil(high / step))

    def position(value):
        return round(402 - 300 * (value / step - start) / (end - start), 2)

    ticks = [(f"{i * step:g}", position(i * step)) for i in range(start, end + 1)]
    return position, ticks, False


def scaling_svg(data, mode: ScalingMode):
    names = {"manual": "Plain Python", **{k: NAMES[k] for k in data["versions"]}}
    colors = ("#52657b", "#00765f", "#3b60bd", "#bb5813", "#8645b1", "#a8264b")
    samples = defaultdict(list)
    for process in data["samples"]:
        for row in process:
            samples[row["name"], row["depth"]].append(row["ns"] / 1_000_000)

    depths = sorted({depth for _, depth in samples})
    left = 106 if mode == "overhead" else 84
    xs = {d: round(left + (636 - left) * (d - 1) / (depths[-1] - 1), 2) for d in depths}

    medians = {key: median(times) for key, times in samples.items()}
    if mode == "overhead":
        medians = {
            (name, depth): value - medians["manual", depth]
            for (name, depth), value in medians.items()
            if name != "manual"
        }
        low, high = min(medians.values()), max(medians.values())
    else:
        if mode == "median":
            samples = {
                key: quantiles(times, method="inclusive")[::2]
                for key, times in samples.items()
            }
        low, high = 0, max(map(max, samples.values()))

    position, ticks, logarithmic = time_axis(low, high)
    lines: list[dict] = []
    for color, (key, name) in zip(colors, names.items(), strict=False):
        if mode == "overhead" and key == "manual":
            continue
        coords = []
        for depth, x in xs.items():
            times = [] if mode == "overhead" else samples[key, depth]
            coords.append(
                (x, position(medians[key, depth]), list(map(position, times)))
            )
        time = medians[key, depths[-1]]
        lines.append(
            {
                "name": name,
                "color": color,
                "manual": key == "manual",
                "time": time,
                "label": format_duration(time, signed=mode == "overhead"),
                "coords": coords,
                "points": " ".join(f"{x},{y}" for x, y, _ in coords),
            }
        )
    return (
        templates()
        .get_template("scaling.svg")
        .render(
            lines=lines,
            mode=mode,
            xs=xs,
            left=left,
            python=data["python"],
            count=len(data["samples"]),
            batch=f"{data['batch']:,}",
            ticks=ticks,
            logarithmic=logarithmic,
        )
    )


def runtime_svg(data):
    """Compare two revisions using each baseline median as 100%."""
    samples = data.get("samples")
    if not isinstance(samples, dict) or len(samples) != 2:
        raise ValueError("The runtime chart needs two versions")
    before, after = samples.values()
    if not before or len(before) != len(after):
        raise ValueError("Supply the same number of runs for both versions")
    size = max(before[0]["graphs"], key=int)
    rows = []
    max_ratio = 1.0
    metrics = [
        ("Registration", "register_ns", 1e6, "ms"),
        ("Build", "build_ns", 1e6, "ms"),
        ("Check", "check_ns", 1e6, "ms"),
        ("Peak memory", "peak_bytes", 1024**2, "MiB"),
        ("Cached singleton", "async_cached_ns", 1, "ns"),
        ("Cached scoped object", "async_scoped_cached_ns", 1, "ns"),
        ("Empty request", "async_empty_request_ns", 1, "ns"),
        ("Request with two lookups", "async_request_ns", 1e3, "µs"),
    ]
    headings = [f"{int(size):,} providers", "Async resolution of ten objects"]
    # Older snapshots only timed the two groups above.
    if "next_container_ns" in before[0]["lookups"]:
        headings.append("First resolution and Starlette requests")
        metrics.extend(
            [
                ("First chain in process", "first_ns", 1e6, "ms"),
                ("Next container", "next_container_ns", 1e6, "ms"),
                ("All 1,000 tree nodes", "tree_1000_ns", 1e6, "ms"),
                ("Starlette handler", "starlette_ns", 1e3, "µs"),
            ]
        )
    for label, key, divisor, unit in metrics:
        values = []
        for runs in (before, after):
            records = [
                r["lookups"] if key in r["lookups"] else r["graphs"][size] for r in runs
            ]
            if any(key not in record for record in records):
                raise ValueError(f"Missing runtime measurement: {key}")
            values.append(median(r[key] for r in records) / divisor)
        ratio = values[1] / values[0]
        max_ratio = max(max_ratio, ratio)
        rows.append(
            {
                "label": label,
                "times": [f"{v:,.2f} {unit}" for v in values],
                "ratio": ratio,
                "change": "0.0%" if abs(ratio - 1) < 0.0005 else f"{ratio - 1:+.1%}",
            }
        )
    return (
        templates()
        .get_template("runtime.svg")
        .render(
            rows=rows,
            scale=258 / max_ratio,
            versions=[
                data["anydi_commit"][:7]
                if name == "checkout" and data.get("anydi_commit")
                else name
                for name in samples
            ],
            headings=headings,
            height=134 + 260 * len(headings),
            python=data["python"],
            count=len(before),
        )
    )


def templates():
    from jinja2 import Environment, FileSystemLoader

    return Environment(
        loader=FileSystemLoader(Path(__file__).parent),
        autoescape=True,
        trim_blocks=True,
        lstrip_blocks=True,
    )


def write_report(directory: Path, run: dict, *, anydi_label: str | None = None) -> None:
    run["charts"] = [
        (scenario, rows, chart_ticks(rows))
        for scenario, rows in rank_scenarios(run["rows"])
    ]
    if not anydi_label and run.get("anydi_commit"):
        anydi_label = f"{run['versions']['anydi']} + {run['anydi_commit'][:7]}"
    chart = grouped_chart(run, anydi_label=anydi_label)
    (directory / "frameworks.svg").write_text(chart + "\n", encoding="utf-8")
    html = (
        templates()
        .get_template("report.html")
        .render(
            run=run,
            request_note=REQUEST_NOTE,
            scenarios=SCENARIOS,
            batch=f"{BATCH_SIZE:,}",
            estimated_ms=estimated_ms,
            format_duration=format_duration,
        )
    )
    (directory / "frameworks.html").write_text(html, encoding="utf-8")


if __name__ == "__main__":
    directory = Path(".benchmarks")
    directory.mkdir(exist_ok=True)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, nargs="?")
    parser.add_argument(
        "--anydi-label", help="Display a development version on the chart only"
    )
    parser.add_argument(
        "--runtime", action="store_true", help="Render a two-version runtime report"
    )
    args = parser.parse_args()
    default = "runtime.json" if args.runtime else "frameworks.json"
    source = args.source or directory / default
    snapshot = json.loads(source.read_text(encoding="utf-8"))
    if args.runtime:
        try:
            svg = runtime_svg(snapshot)
        except ValueError as exc:
            parser.error(str(exc))
        (directory / "runtime.svg").write_text(svg + "\n", encoding="utf-8")
    else:
        write_report(directory, snapshot, anydi_label=args.anydi_label)
