"""Generic TypeVar utilities for resolving type parameters."""

from __future__ import annotations

from dataclasses import replace
from types import UnionType
from typing import Annotated, Any, TypeVar, Union, get_args, get_origin

from ._provider import Provider


def build_typevar_map(
    cls: type[Any], known: dict[TypeVar, Any] | None = None
) -> dict[TypeVar, Any]:
    """Build a mapping from TypeVars to concrete types for a class."""
    # `known` carries what the subclass resolved, for bases that renamed a param
    typevar_map: dict[TypeVar, Any] = dict(known or {})

    orig_bases = getattr(cls, "__orig_bases__", ())

    for base in orig_bases:
        origin = get_origin(base)
        if origin is None:
            # Not a parameterized generic, check if it's a class with bases
            if isinstance(base, type):
                typevar_map.update(build_typevar_map(base, typevar_map))
            continue

        args = get_args(base)
        if not args:
            continue

        # Get TypeVar parameters from the origin class
        type_params = getattr(origin, "__parameters__", ())
        if not type_params:
            # Try __type_params__ for Python 3.12+ style generics
            type_params = getattr(origin, "__type_params__", ())

        # Map each TypeVar to its corresponding argument
        typevar_map = _map_typevars_to_args(type_params, args, typevar_map)

        # Recursively process the origin class
        if isinstance(origin, type):
            typevar_map.update(build_typevar_map(origin, typevar_map))
    return typevar_map


def _map_typevars_to_args(
    type_params: tuple[Any, ...],
    args: tuple[Any, ...],
    typevar_map: dict[TypeVar, Any],
) -> dict[TypeVar, Any]:
    """Map TypeVar parameters to their corresponding type arguments."""
    new_map = typevar_map.copy()
    for i, type_param in enumerate(type_params):
        if i >= len(args):
            break
        if not isinstance(type_param, TypeVar):
            continue
        arg: Any = args[i]
        # If arg is itself a TypeVar, try to resolve it from existing map
        if isinstance(arg, TypeVar):
            if arg in typevar_map:
                new_map[type_param] = typevar_map[arg]
        else:
            # Resolve TypeVars nested in the argument, like `Repo[Box[T]]`
            new_map[type_param] = resolve_typevars(arg, typevar_map)
    return new_map


def _reconstruct_generic(origin: Any, resolved_args: tuple[Any, ...]) -> Any:
    """Reconstruct a generic type with resolved arguments."""
    # Handle Union types (typing.Union style)
    if origin is Union:
        return Union[resolved_args]  # noqa: UP007

    # Handle Python 3.10+ union types (int | str syntax)
    if origin is UnionType:
        result = resolved_args[0]
        for arg in resolved_args[1:]:
            result = result | arg
        return result

    # Reconstruct the generic type with resolved arguments
    try:
        return origin[resolved_args]
    except TypeError:
        # Some types don't support subscripting, return origin as-is
        return origin


def resolve_typevars(annotation: Any, typevar_map: dict[Any, Any]) -> Any:
    """Substitute TypeVars in a type annotation with concrete types."""
    if not typevar_map:
        return annotation

    # Handle TypeVar directly
    if isinstance(annotation, TypeVar):
        return typevar_map.get(annotation, annotation)

    origin = get_origin(annotation)
    if origin is None:
        return annotation

    args = get_args(annotation)
    if not args:
        return annotation

    if origin is Annotated:
        # Metadata is part of the key, even when it happens to be a TypeVar.
        resolved = resolve_typevars(args[0], typevar_map)
        return annotation if resolved == args[0] else Annotated[(resolved, *args[1:])]

    # Recursively resolve type arguments
    resolved_args = tuple(resolve_typevars(arg, typevar_map) for arg in args)

    # Check if any args actually changed
    if resolved_args == args:
        return annotation

    return _reconstruct_generic(origin, resolved_args)


def generic_parameters(cls: Any) -> tuple[TypeVar, ...]:
    """Ordinary user-defined generics have a fixed number of type variables."""
    params = getattr(cls, "__parameters__", ())
    if not params or not isinstance(params, tuple):
        return ()
    for param in params:
        if not isinstance(param, TypeVar):
            return ()
    return params


def generic_origin(key: Any) -> Any:
    """Only specialize closed requests for a user-defined generic class."""
    origin = get_origin(key)
    if origin is None or getattr(key, "__parameters__", ()):
        return None
    params = generic_parameters(origin)
    if params and len(params) == len(get_args(key)):
        return origin
    return None


def template_origin(key: Any) -> Any:
    """Match Repository or Repository[T], never a partial pattern."""
    if not getattr(key, "__parameters__", None):
        return None
    if isinstance(key, type):
        return key if generic_parameters(key) else None
    origin = get_origin(key)
    if origin is None or not generic_parameters(origin):
        return None
    args = get_args(key)
    if args and args == generic_parameters(key):
        return origin
    return None


def has_typevars(key: Any) -> bool:
    return isinstance(key, TypeVar) or bool(getattr(key, "__parameters__", ()))


def bind_factory(cls: type[Any], key: Any, *, has_params: bool) -> dict[TypeVar, Any]:
    """Express inherited annotations in terms of this factory's parameters."""
    params = generic_parameters(cls)
    if not params:
        return build_typevar_map(cls) if has_params else {}
    # Keep open type variables symbolic until a concrete request arrives.
    # This also handles a subclass that reuses its parent's TypeVar in list[T].
    args = get_args(key) if generic_origin(key) else params
    if len(params) != len(args):
        raise TypeError(f"Cannot bind {args} to {cls}: different arity.")
    if not has_params:
        return {}
    bindings = dict(zip(params, args, strict=True))
    inherited = build_typevar_map(cls, bindings)
    if "__init__" in vars(cls):
        inherited.update(bindings)
    return inherited


def specialize(provider: Provider, key: Any) -> Provider:
    """Bind the factory signature to a closed key without sharing linked edges."""
    args = get_args(key)
    params = generic_parameters(provider.dependency_type)
    bindings = dict(zip(params, args, strict=True))
    if provider.is_class and (factory_params := generic_parameters(provider.factory)):
        if len(factory_params) != len(args):
            raise TypeError(
                f"Cannot bind {key} to {provider.factory}: different arity."
            )
        bindings.update(zip(factory_params, args, strict=True))
    parameters = tuple(
        replace(
            p,
            dependency_type=resolve_typevars(p.dependency_type, bindings),
            provider=None,
            shared_scope=False,
        )
        for p in provider.parameters
    )
    return replace(provider, dependency_type=key, parameters=parameters)
