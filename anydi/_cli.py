"""AnyDI CLI module."""

import argparse
import contextlib
import io
import json
import sys
from typing import Any

from anydi import Container, Diagnostic, import_container
from anydi._diagnostics import SCHEMA_VERSION
from anydi._graph import GraphIndex


def main() -> None:
    """CLI entry point."""
    args, inspect_graph, query = _parse_args()
    if args.app_dir is not None:
        sys.path.insert(0, args.app_dir)
    if inspect_graph:
        _inspect(args, query)
    else:
        _draw(args)


def _parse_args() -> tuple[argparse.Namespace, bool, str | None]:
    parser = argparse.ArgumentParser(description="AnyDI CLI")
    parser.add_argument(
        "container",
        help="Path to the container instance or factory (e.g., 'module:container')",
    )
    parser.add_argument(
        "--app-dir",
        default="",
        help="Look for APP in the specified directory, by adding this to the "
        "PYTHONPATH. Defaults to the current working directory.",
    )
    parser.add_argument(
        "--output-format",
        "--format",
        "-o",
        choices=["tree", "mermaid", "dot", "json"],
        default=None,
        help="Output format for the dependency graph",
    )
    parser.add_argument(
        "--full-path",
        action="store_true",
        help="Show full module path for dependencies",
    )
    parser.add_argument(
        "--indent",
        "-i",
        type=int,
        default=2,
        help="JSON indentation level",
    )
    parser.add_argument(
        "--scan",
        "-s",
        nargs="+",
        help="Packages or modules to scan for dependencies",
    )

    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--check",
        action="store_true",
        help="Validate the graph without running providers",
    )
    mode.add_argument(
        "--explain",
        metavar="TYPE",
        help="Show the selected provider and its relationships",
    )
    mode.add_argument(
        "--dependencies", metavar="TYPE", help="Show dependencies of a provider"
    )
    mode.add_argument(
        "--dependents", metavar="TYPE", help="Show providers that depend on a type"
    )
    mode.add_argument(
        "--snapshot", action="store_true", help="Export the versioned graph as JSON"
    )
    mode.add_argument(
        "--unreachable",
        action="store_true",
        help="List providers outside the given entry points",
    )
    parser.add_argument(
        "--entry-point",
        action="append",
        default=[],
        metavar="TYPE",
        help="Root for --check or --unreachable (repeatable)",
    )
    parser.add_argument(
        "--sync",
        action="store_true",
        help="Require synchronous resolution of the given entry points",
    )
    args = parser.parse_args()
    query = next(
        (
            v
            for v in (args.explain, args.dependencies, args.dependents)
            if v is not None
        ),
        None,
    )
    inspect_graph = args.check or query is not None or args.snapshot or args.unreachable
    if args.sync and not (args.check and args.entry_point):
        parser.error("--sync requires --check and --entry-point")
    if args.unreachable and not args.entry_point:
        parser.error("--unreachable requires at least one --entry-point")
    if args.entry_point and not (args.check or args.unreachable):
        parser.error("--entry-point requires --check or --unreachable")
    if inspect_graph and args.output_format not in (None, "json"):
        parser.error("inspection commands support only JSON or the default format")
    if args.snapshot:
        args.output_format = "json"

    return args, inspect_graph, query


def _draw(args: argparse.Namespace) -> None:
    try:
        container = import_container(args.container)
    except (ImportError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)  # noqa: T201
        sys.exit(1)

    if args.scan:
        try:
            container.scan(args.scan)
        except Exception as exc:
            print(f"Error scanning packages: {exc}", file=sys.stderr)  # noqa: T201
            sys.exit(1)

    try:
        graph_out = container.graph(
            output_format=args.output_format or "tree",
            full_path=args.full_path,
            ident=args.indent,
        )
    except (LookupError, ValueError, TypeError) as exc:
        print(f"Error: {exc}", file=sys.stderr)  # noqa: T201
        sys.exit(1)

    print(graph_out)  # noqa: T201


def _inspect(args: argparse.Namespace, query: str | None) -> None:
    result: dict[str, Any] = {"schema_version": SCHEMA_VERSION}
    errors: tuple[Diagnostic, ...] = ()
    stage = "IMPORT_ERROR"
    try:
        # A container module or factory may print while being imported. Keep
        # application output and arbitrary exception values out of the report.
        with contextlib.redirect_stdout(io.StringIO()):
            container = import_container(args.container)
            if args.scan:
                stage = "SCAN_ERROR"
                container.scan(args.scan)
            stage = "INVALID_PROVIDER"
            view = container._inspection()
            stage = "VALIDATION_ERROR"
            roots = []
            if args.entry_point:
                index = GraphIndex(view)
                roots = [
                    view._resolve_alias(index.select(name)) for name in args.entry_point
                ]
            errors = view._check(roots if args.sync else ())
            if not errors and not args.check:
                result.update(_query(args, query, view, roots))
    except Exception as exc:
        error = getattr(exc, "diagnostic", None)
        if not isinstance(error, Diagnostic):
            message = {
                "IMPORT_ERROR": "Could not import or construct the container.",
                "SCAN_ERROR": "Could not scan the requested packages.",
                "INVALID_PROVIDER": "Check provider signatures, aliases and scopes.",
                "VALIDATION_ERROR": "Could not inspect the registered providers.",
            }
            error = Diagnostic(stage, message[stage])
        errors = (error,)
    result["ok"] = not errors
    result["diagnostics"] = [error.to_dict() for error in errors]
    if args.output_format == "json":
        sys.stdout.write(json.dumps(result, indent=args.indent, sort_keys=True) + "\n")
    elif errors:
        for error in errors:
            sys.stderr.write(_format_error(error) + "\n")
    else:
        sys.stdout.write(_text(result) + "\n")
    if errors:
        sys.exit(1)


def _format_error(error: Diagnostic) -> str:
    source = f"{error.file}:{error.line}: " if error.file else ""
    path = " -> ".join(error.path)
    if error.parameter:
        path += f" (parameter {error.parameter})"
    if error.required_scope:
        path += f" [{error.scope} -> {error.required_scope}]"
    return f"{source}{error.code} {path} {error.message}"


def _query(
    args: argparse.Namespace, query: str | None, view: Container, roots: list[Any]
) -> dict[str, Any]:
    index = GraphIndex(view)
    if args.snapshot:
        return {"providers": index.snapshot()}
    if args.unreachable:
        return {
            "entry_points": sorted(index.ids[key] for key in roots),
            "unreachable": index.unreachable(roots),
        }
    assert query is not None
    requested = index.select(query)
    key = view._resolve_alias(requested)
    data: dict[str, Any] = {"id": index.ids[key]}
    if args.explain:
        data["provider"] = index.describe(key)
        data["alias"] = index.aliases.get(requested)
    if args.dependencies or args.explain:
        data["dependencies"] = index.related(key, reverse=False)
    if args.dependents or args.explain:
        data["dependents"] = index.related(key, reverse=True)
    return data


def _text(data: dict[str, Any]) -> str:
    if "unreachable" in data:
        return "\n".join(data["unreachable"]) or "All providers are reachable."
    if "id" not in data:
        return "Dependency graph is valid."
    lines = [data["id"]]
    if "provider" in data:
        lines.extend(_explain(data))
    for direction in ("dependencies", "dependents"):
        if direction in data:
            for depth, names in data[direction].items():
                lines.append(
                    f"{depth.capitalize()} {direction}: {', '.join(names) or 'none'}"
                )
    return "\n".join(lines)


def _explain(data: dict[str, Any]) -> list[str]:
    provider = data["provider"]
    lines = []
    if data["alias"]:
        lines.append(f"Alias: {data['alias']}")
    lines.append(f"Scope: {provider['scope']}")
    lines.append(
        f"Factory: {provider['factory'] or 'from context'} ({provider['kind']})"
    )
    if provider["aliases"]:
        lines.append("Aliases: " + ", ".join(provider["aliases"]))
    if provider["file"]:
        lines.append(f"Source: {provider['file']}:{provider['line']}")
    if provider["instance_override"]:
        lines.append("An instance override is active.")
    if provider["registration_override"]:
        lines.append("The provider was registered with override=True.")
    return lines


if __name__ == "__main__":
    main()
