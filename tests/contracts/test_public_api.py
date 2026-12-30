"""Public call shapes. See README.md before updating the baseline."""

import inspect
import sys
from collections.abc import Iterator
from difflib import unified_diff
from importlib import import_module
from pathlib import Path
from typing import Annotated, Any, Literal, assert_type, get_args, get_origin

import anydi

BASELINE = Path(__file__).with_name("public-api.txt")
CONTEXT_METHODS = {"__enter__", "__exit__", "__aenter__", "__aexit__"}


def _signature(name: str, obj: Any) -> str:
    # Keep positional-only and keyword-only boundaries, variadics and defaults.
    # Python versions render the same typing objects differently.
    sig = inspect.signature(obj)
    params = [
        p.replace(annotation=inspect.Parameter.empty) for p in sig.parameters.values()
    ]
    shape = sig.replace(parameters=params, return_annotation=inspect.Signature.empty)
    prefix = ""
    if inspect.isclass(obj):
        prefix = "class "
    elif inspect.iscoroutinefunction(obj):
        prefix = "async "
    # typing-extensions 4.15 wraps the sentinel name in angle brackets.
    return f"{prefix}{name}{shape}".replace("=<NOT_SET>", "=NOT_SET")


def _core() -> Iterator[str]:
    for name in sorted(anydi.__all__):
        obj = getattr(anydi, name)
        if name in {"Provide", "Scope"}:
            yield name
            continue
        yield _signature(name, obj)
        if not inspect.isclass(obj):
            continue
        for key, member in sorted(vars(obj).items()):
            if key.startswith("_") and key not in CONTEXT_METHODS:
                continue
            if isinstance(member, property):
                yield f"property {name}.{key}"
            elif callable(member):
                yield _signature(f"{name}.{key}", member)

    with anydi.Container().request_context() as context:
        for method in ("get", "set"):
            yield _signature(f"context.{method}", getattr(context, method))


def _extensions() -> Iterator[str]:
    for module in ("fastapi", "faststream", "pydantic_settings", "typer"):
        ext = import_module(f"anydi.ext.{module}")
        for name in sorted(getattr(ext, "__all__", ["install"])):
            obj = getattr(ext, name)
            qualified = f"{ext.__name__}.{name}"
            if inspect.isclass(obj) and "__init__" not in vars(obj):
                # FastStream owns the inherited middleware constructor.
                yield f"class {qualified}"
            else:
                yield _signature(qualified, obj)


def _public_api() -> str:
    return "\n".join([*_core(), "", *_extensions(), ""])


def test_public_api() -> None:
    expected = BASELINE.read_text()
    actual = _public_api()
    diff = unified_diff(
        expected.splitlines(), actual.splitlines(), "baseline", "current", lineterm=""
    )
    assert actual == expected, "\n" + "\n".join(diff)


def test_type_aliases() -> None:
    assert anydi.Scope == Literal["transient", "singleton", "request"] | str
    annotation = anydi.Provide[int]
    assert get_origin(annotation) is Annotated
    dependency, marker = get_args(annotation)
    assert dependency is int
    assert isinstance(marker, type(anydi.Inject()))


async def test_typed_calls() -> None:
    """ty checks the inferred return types. pytest exercises the same calls."""

    class Service: ...

    c = anydi.Container(providers=[anydi.Provider(Service)])
    assert_type(c.check(), tuple[anydi.Diagnostic, ...])
    c.build()
    assert assert_type(c.is_registered(Service), bool)
    service = assert_type(c.resolve(Service), Service)
    assert assert_type(c.is_resolved(Service), bool)
    assert assert_type(await c.aresolve(Service), Service) is service
    assert assert_type(c.create(Service), Service) is not service
    assert assert_type(await c.acreate(Service), Service) is not service
    assert_type(c.ref(Service), Service)

    @c.inject
    def handler(value: Service = anydi.Inject()) -> Service:
        return value

    assert assert_type(handler(), Service) is service
    assert assert_type(c.run(handler), Service) is service


if __name__ == "__main__":
    sys.stdout.write(_public_api())
