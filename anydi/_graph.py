"""Graph generation for AnyDI."""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from types import UnionType
from typing import TYPE_CHECKING, Annotated, Any, Literal, Union, get_args, get_origin

from typing_extensions import type_repr

from ._diagnostics import Diagnostic, location, name_of, provider_id
from ._provider import Provider, ProviderKind
from ._types import NOT_SET

if TYPE_CHECKING:
    from ._container import Container


def _type_label(key: Any, full_path: bool) -> str:
    """Shorten the type names, keeping brackets, ellipses and qualifiers intact."""
    if type(key) is str:
        return repr(key)
    if key is Ellipsis:
        return "..."
    if isinstance(key, list):  # Callable[[A, B], C]
        return "[" + ", ".join(_type_label(arg, full_path) for arg in key) + "]"
    origin = get_origin(key)
    args = get_args(key)
    if not args:
        label = type_repr(key)
        return label if full_path else label.rsplit(".", 1)[-1]
    if origin in (Union, UnionType):
        return " | ".join(
            "None" if arg is type(None) else _type_label(arg, full_path) for arg in args
        )
    if origin is Annotated or origin is Literal:
        # Metadata is data. Never split dotted strings or call arbitrary reprs.
        start = 1 if origin is Annotated else 0
        parts = [_type_label(arg, full_path) for arg in args[:start]]
        parts.extend(
            repr(arg)
            if type(arg) in (str, bytes, int, float, bool, type(None))
            else _type_label(arg if isinstance(arg, type) else type(arg), full_path)
            for arg in args[start:]
        )
    else:
        parts = [_type_label(arg, full_path) for arg in args]
    return f"{_type_label(origin, full_path)}[{', '.join(parts)}]"


def _labels(container: Container, full_path: bool) -> dict[Any, str]:
    """Use qualified labels for collisions and keep repeated local names distinct."""
    labels = {
        key: _type_label(key, full_path)
        for key in (*container.providers, *container.aliases)
    }
    if not full_path:
        counts = Counter(labels.values())
        for key, label in labels.items():
            if counts[label] > 1:
                labels[key] = _type_label(key, True)
    counts = Counter(labels.values())
    seen: Counter[str] = Counter()
    for key, label in labels.items():
        if counts[label] > 1:
            seen[label] += 1
            labels[key] = f"{label}#{seen[label]}"
    return labels


class Graph:
    """Graph generator for the dependency container."""

    def __init__(self, container: Container, *, full_path: bool) -> None:
        self._container = container
        self._labels = _labels(container, full_path)

    def _get_aliases_for(self, dependency_type: Any) -> list[str]:
        """Get list of alias names that point to a dependency type."""
        return sorted(
            self._labels[alias]
            for alias in self._container.get_aliases_for(dependency_type)
        )

    def draw(
        self,
        output_format: Literal["tree", "mermaid", "dot", "json"] = "tree",
        **kwargs: Any,
    ) -> str:
        """Draw the dependency graph."""
        if output_format in ("mermaid", "dot"):
            return self._diagram(mermaid=output_format == "mermaid")
        if output_format == "json":
            return self._json(ident=kwargs.get("ident", 2))
        return self._tree()

    def _diagram_nodes(self, *, mermaid: bool) -> dict[Any, str]:
        nodes: dict[Any, str] = {}
        used: set[str] = set()
        for key, provider in self._container.providers.items():
            name = self._labels[key]
            scope = self._get_scope_label(provider.scope, provider.from_context)
            label = f"{name} ({scope})"
            if not mermaid:
                nodes[key] = json.dumps(label, ensure_ascii=False)
                continue

            # Mermaid interprets brackets in an identifier as node syntax.
            node_id = name.replace(".", "_")
            if not node_id.isidentifier() or node_id in used:
                node_id = f"node_{len(nodes)}"
                while node_id in used:
                    node_id += "_"
            used.add(node_id)
            label = label.replace('"', "#quot;")
            nodes[key] = f'{node_id}["{label}"]'
        return nodes

    def _diagram(self, *, mermaid: bool) -> str:
        """Render the same nodes and edges in Mermaid and Graphviz."""
        lines = ["graph TD"] if mermaid else ["digraph G {", "    node [shape=box];"]
        nodes = self._diagram_nodes(mermaid=mermaid)
        connected: set[Any] = set()
        for key, provider in self._container.providers.items():
            for param in provider.parameters:
                if param.provider is None:
                    continue
                child = param.provider.dependency_type
                connected.update((key, child))
                if mermaid:
                    arrow = "-.->" if param.provider.from_context else "-->"
                    lines.append(
                        f"    {nodes[key]} {arrow}|{param.name}| {nodes[child]}"
                    )
                else:
                    style = " [style=dashed]" if param.provider.from_context else ""
                    lines.append(
                        f"    {nodes[key]} -> {nodes[child]} "
                        f'[label="{param.name}"]{style};'
                    )

        # A standalone provider has no edge to introduce its label.
        for key, node in nodes.items():
            if key not in connected and key is not type(self._container):
                lines.append(f"    {node}" if mermaid else f"    {node};")
        if not mermaid:
            lines.append("}")
        return "\n".join(lines)

    def _json(self, ident: int) -> str:
        """Generate JSON format dependency graph."""
        container_type = type(self._container)
        providers: list[dict[str, Any]] = []

        for provider in self._container.providers.values():
            # Exclude Container itself
            if provider.dependency_type is container_type:
                continue

            dependencies: list[dict[str, str]] = []
            for param in provider.parameters:
                if param.provider is None:
                    continue
                dependencies.append(
                    {
                        "name": param.name,
                        "type": self._labels[param.provider.dependency_type],
                    }
                )

            aliases = self._get_aliases_for(provider.dependency_type)
            provider_data: dict[str, Any] = {
                "type": self._labels[provider.dependency_type],
                "scope": provider.scope,
                "from_context": provider.from_context,
                "dependencies": dependencies,
            }
            if aliases:
                provider_data["aliases"] = aliases
            providers.append(provider_data)

        return json.dumps({"providers": providers}, indent=ident)

    def _tree(self) -> str:
        """Generate tree format dependency graph."""
        lines: list[str] = []

        # Find all dependency types (providers that are dependencies of others)
        all_deps: set[Any] = set()
        for provider in self._container.providers.values():
            for param in provider.parameters:
                if param.provider is not None:
                    all_deps.add(param.provider.dependency_type)

        # Root providers: not a dependency of any other provider
        # Exclude Container itself (internal implementation detail)
        container_type = type(self._container)
        root_providers = [
            p
            for p in self._container.providers.values()
            if p.dependency_type not in all_deps
            and p.dependency_type is not container_type
        ]

        for i, provider in enumerate(root_providers):
            if i > 0:
                lines.append("")
            lines.append(self._format_tree_node(provider))
            self._render_tree_children(provider, "", set(), lines)

        return "\n".join(lines)

    def _format_tree_node(
        self, provider: Provider, param_name: str | None = None
    ) -> str:
        name = self._labels[provider.dependency_type]
        scope_label = Graph._get_scope_label(provider.scope, provider.from_context)
        context_marker = " [context]" if provider.from_context else ""
        aliases = self._get_aliases_for(provider.dependency_type)
        alias_marker = f" [alias: {', '.join(aliases)}]" if aliases else ""
        if param_name:
            return f"{param_name}: {name} ({scope_label}){context_marker}{alias_marker}"
        return f"{name} ({scope_label}){context_marker}{alias_marker}"

    def _render_tree_children(
        self,
        provider: Provider,
        prefix: str,
        visited: set[Any],
        lines: list[str],
    ) -> None:
        if provider.dependency_type in visited:
            return
        visited = visited | {provider.dependency_type}

        deps = [p for p in provider.parameters if p.provider is not None]
        for i, param in enumerate(deps):
            dep_provider = param.provider
            if dep_provider is None:
                continue
            is_last = i == len(deps) - 1
            connector = "└── " if is_last else "├── "
            node_text = self._format_tree_node(dep_provider, param.name)
            lines.append(f"{prefix}{connector}{node_text}")
            extension = "    " if is_last else "│   "
            self._render_tree_children(dep_provider, prefix + extension, visited, lines)

    @staticmethod
    def _get_scope_label(scope: str, from_context: bool) -> str:
        if from_context:
            return f"{scope}/context"
        return scope


class GraphIndex:
    """Index the existing container graph in both directions for CLI queries."""

    def __init__(self, container: Container) -> None:
        self.container = container
        self.names: dict[str, list[Any]] = defaultdict(list)
        self.forward: dict[Any, set[Any]] = defaultdict(set)
        self.reverse: dict[Any, set[Any]] = defaultdict(set)
        self.ids = {key: provider_id(p) for key, p in container.providers.items()}
        self.aliases = {alias: name_of(alias) for alias in container.aliases}
        for key, name in (self.ids | self.aliases).items():
            self.names[name].append(key)
        # Repeated local classes and opaque Annotated metadata may share a
        # qualified name. Retain the ambiguous lookup and expose distinct IDs.
        for name, keys in list(self.names.items()):
            if len(keys) > 1:
                for number, key in enumerate(keys, 1):
                    identifier = f"{name}#{number}"
                    mapping = self.aliases if key in self.aliases else self.ids
                    mapping[key] = identifier
                    self.names[identifier] = [key]
        for key, provider in container.providers.items():
            for param in provider.parameters:
                child = container._resolve_alias(param.dependency_type)
                if child in self.ids:
                    self.forward[key].add(child)
                    self.reverse[child].add(key)

    def select(self, name: str) -> Any:
        # Snapshot IDs take precedence. Graph labels can differ even with a
        # full path, e.g. a variadic tuple uses "..." instead of "ellipsis".
        matches = self.names.get(name) or [
            key
            for full, keys in self.names.items()
            if "[" not in full and full.rsplit(".", 1)[-1] == name
            for key in keys
        ]
        if not matches and ("[" in name or " | " in name):
            matches = [
                key
                for key in (*self.ids, *self.aliases)
                if get_args(key)
                and name in (_type_label(key, False), _type_label(key, True))
            ]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            diagnostic = Diagnostic(
                "UNKNOWN_PROVIDER", "No provider matches this name."
            )
        else:
            candidates = sorted(
                self.aliases[key] if key in self.aliases else self.ids[key]
                for key in matches
            )
            diagnostic = Diagnostic(
                "AMBIGUOUS_PROVIDER",
                "Use a qualified name. Matches include " + ", ".join(candidates),
            )
        error = LookupError(diagnostic.message)
        error.__dict__["diagnostic"] = diagnostic
        raise error

    def _walk(self, roots: list[Any], *, reverse: bool = False) -> set[Any]:
        edges = self.reverse if reverse else self.forward
        visited = set(roots)
        pending = list(roots)
        while pending:
            for child in edges[pending.pop()]:
                if child not in visited:
                    visited.add(child)
                    pending.append(child)
        return visited

    def related(self, key: Any, *, reverse: bool) -> dict[str, Any]:
        direct = (self.reverse if reverse else self.forward)[key]
        indirect = self._walk([key], reverse=reverse) - direct - {key}
        return {
            "direct": sorted(self.ids[t] for t in direct),
            "transitive": sorted(self.ids[t] for t in indirect),
        }

    def unreachable(self, roots: list[Any]) -> list[str]:
        reachable = self._walk(roots)
        return sorted(
            self.ids[k]
            for k in self.ids
            if k not in reachable and k is not type(self.container)
        )

    def describe(self, key: Any) -> dict[str, Any]:
        provider = self.container.providers[key]
        factory = None if provider.from_context else provider.factory
        file, line = location(factory)
        aliases = self.container.get_aliases_for(key)
        override = self.container._resolver._get_override_for(key)
        return {
            "id": self.ids[key],
            "scope": provider.scope,
            "factory": name_of(factory) if factory is not None else None,
            "kind": "context"
            if factory is None
            else ProviderKind.from_call(factory).name.lower(),
            "file": file,
            "line": line,
            "from_context": provider.from_context,
            "is_resource": provider.is_resource,
            "is_async": provider.is_async,
            "registration_override": provider.is_override,
            "instance_override": override is not NOT_SET,
            "aliases": sorted(self.aliases[alias] for alias in aliases),
            "parameters": [
                {
                    "name": p.name,
                    "type": self.ids[p.provider.dependency_type],
                    "alias": self.aliases.get(p.dependency_type),
                }
                for p in provider.parameters
                if p.provider is not None
            ],
        }

    def snapshot(self) -> list[dict[str, Any]]:
        return [
            self.describe(key)
            for key in sorted(self.ids, key=self.ids.__getitem__)
            if key is not type(self.container)
        ]
