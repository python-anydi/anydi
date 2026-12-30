"""Public diagnostic records and safe names for graph inspection."""

from __future__ import annotations

import inspect
from collections import deque
from dataclasses import asdict, dataclass
from functools import cached_property
from pathlib import Path
from typing import Annotated, Any, NewType, get_args, get_origin

from typing_extensions import TypeAliasType

from ._provider import Provider
from ._types import Event

SCHEMA_VERSION = 1


def name_of(key: Any) -> str:
    """Describe types and factories without formatting arbitrary objects."""
    origin = get_origin(key)
    if origin is not None:
        args = get_args(key)
        if origin is Annotated:
            # String qualifiers are public provider names. Never repr metadata.
            labels = [repr(v) if type(v) is str else name_of(type(v)) for v in args[1:]]
            return f"Annotated[{', '.join([name_of(args[0]), *labels])}]"
        if args:
            return f"{name_of(origin)}[{', '.join(map(name_of, args))}]"
    if not (
        inspect.isclass(key)
        or inspect.isroutine(key)
        or isinstance(key, (NewType, TypeAliasType))
    ):
        key = type(key)
    module = getattr(key, "__module__", None)
    name = getattr(key, "__qualname__", type(key).__qualname__)
    return f"{module}.{name}" if module and module != "builtins" else name


def provider_id(provider: Provider) -> str:
    """Use the factory name for the anonymous event types created at registration."""
    key = provider.dependency_type
    if (
        inspect.isclass(key)
        and Event in key.__bases__
        and key.__name__.startswith("Event_")
    ):
        return f"event:{name_of(provider.factory)}"
    return name_of(key)


def location(factory: Any) -> tuple[str | None, int | None]:
    """Return a project-relative source location when Python can find it."""
    try:
        file = inspect.getsourcefile(factory)
        if not file:
            return None, None
        path = Path(file).resolve()
        source = (
            str(path.relative_to(Path.cwd()))
            if path.is_relative_to(Path.cwd())
            else path.name
        )
        return source, inspect.getsourcelines(factory)[1]
    except (OSError, TypeError, ValueError):
        return None, None


@dataclass(frozen=True, slots=True)
class Diagnostic:
    """One failure with a stable code and a message for display."""

    code: str
    message: str
    dependency: str | None = None
    provider: str | None = None
    scope: str | None = None
    parameter: str | None = None
    requires: str | None = None
    required_scope: str | None = None
    path: tuple[str, ...] = ()
    file: str | None = None
    line: int | None = None

    def to_dict(self) -> dict[str, Any]:
        """Return the versioned JSON representation of this diagnostic."""
        return {
            "schema_version": SCHEMA_VERSION,
            **asdict(self),
            "path": list(self.path),
        }


def report(
    errors: list[Diagnostic] | None,
    exc: Exception,
    code: str,
    message: str,
    provider: Provider,
    *,
    path: tuple[str, ...],
    parameter: str | None = None,
    requires: str | None = None,
    required_scope: str | None = None,
) -> None:
    """Keep the original exception for build(), or collect it for check()."""
    factory = None if provider.from_context else provider.factory
    file, line = location(factory)
    diagnostic = Diagnostic(
        code=code,
        message=message,
        dependency=provider_id(provider),
        provider=name_of(factory) if factory is not None else None,
        scope=provider.scope,
        parameter=parameter,
        requires=requires,
        required_scope=required_scope,
        path=path,
        file=file,
        line=line,
    )
    if errors is None:
        exc.__dict__["diagnostic"] = diagnostic
        raise exc
    errors.append(diagnostic)


class ValidationPaths:
    """Find shortest root paths lazily, sharing one traversal across failures."""

    def __init__(self, providers: dict[Any, Provider], aliases: dict[Any, Any]) -> None:
        self.providers = providers
        self.aliases = aliases

    @cached_property
    def parents(self) -> dict[Any, Any]:
        providers, aliases = self.providers, self.aliases
        parents: dict[Any, Any] = {}
        edges = {
            key: [
                aliases.get(p.dependency_type, p.dependency_type)
                for p in provider.parameters
            ]
            for key, provider in providers.items()
        }
        incoming = {child for children in edges.values() for child in children}
        roots = sorted(
            providers.keys() - incoming, key=lambda k: provider_id(providers[k])
        )
        queue = deque(roots)
        while queue:
            key = queue.popleft()
            for child in edges[key]:
                if child in providers and child not in parents:
                    parents[child] = key
                    queue.append(child)
        return parents

    def to(self, target: Any) -> tuple[str, ...]:
        path = [provider_id(self.providers[target])]
        while target in self.parents:
            target = self.parents[target]
            path.append(provider_id(self.providers[target]))
        return tuple(reversed(path))
