from __future__ import annotations

import importlib.util
import inspect
import logging
import sys
from collections.abc import AsyncGenerator, Generator
from contextlib import ExitStack
from typing import TYPE_CHECKING, Annotated, Any, cast, get_args, get_origin

import pytest
from typing_extensions import get_annotations

from anydi import (
    Container,
    import_container,
    reset_global_container,
    set_global_container,
)
from anydi._global import get_global_container_or_none, uses_global_container
from anydi._marker import is_marker

if TYPE_CHECKING:
    from _pytest.fixtures import SubRequest
    from anyio.abc import TestRunner

logger = logging.getLogger(__name__)


CONTAINER = pytest.StashKey[Container]()
# Containers this plugin put into test mode, switched back off at session end
_ACTIVATED = pytest.StashKey[list[Container]]()
# The global container the plugin replaced, restored at session end
_REPLACED_GLOBAL = pytest.StashKey[Container | None]()


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addini(
        "anydi",
        help=(
            "Wire the tests through the configured container: test mode, "
            "the `container` fixture, injection"
        ),
        type="bool",
        default=True,
    )
    parser.addini(
        "anydi_container",
        help=(
            "Path to container instance or factory "
            "(e.g., 'myapp.container:container' or 'myapp.container.container')"
        ),
        type="string",
        default=None,
    )
    parser.addini(
        "anydi_autoinject",
        help="Automatically inject dependencies into all test functions",
        type="bool",
        default=True,
    )


@pytest.hookimpl(trylast=True)
def pytest_configure(config: pytest.Config) -> None:
    if not config.getini("anydi"):
        return
    config.stash[_ACTIVATED] = []
    container = _import_configured_container(config)
    if container is not None:
        _activate(config, container)
    config.pluginmanager.register(_AnydiPlugin(), "anydi-fixtures")


def pytest_unconfigure(config: pytest.Config) -> None:
    for container in config.stash.get(_ACTIVATED, []):
        container.disable_test_mode()
    if _REPLACED_GLOBAL in config.stash:
        _restore_global(config.stash[_REPLACED_GLOBAL])


def _restore_global(previous: Container | None) -> None:
    reset_global_container()
    if previous is not None:
        set_global_container(previous)


class _AnydiPlugin:
    """Hooks and fixtures registered only when `anydi` is enabled."""

    _fixture_container: Container | None = None

    @pytest.hookimpl(trylast=True)
    def pytest_collection_finish(self, session: pytest.Session) -> None:
        # Collection has imported the application, so a global container
        # created there exists now, before any fixture can override it
        config = session.config
        container = config.stash.get(CONTAINER, None) or get_global_container_or_none()
        if container is not None:
            _activate(config, container)
            _use_as_global(config, container)

    @pytest.hookimpl(wrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[Any], request: SubRequest
    ) -> Generator[None, Any, Any]:
        """Track the active container and sync fixture overrides with AnyIO."""
        # Injection requests other fixtures dynamically. Those fixtures already
        # synced their bindings, and an async fixture may have shadowed them.
        if fixturedef.argname == "_anydi_inject":
            return (yield)
        if fixturedef.argname != "container":
            active = self._fixture_container or request.config.stash.get(
                CONTAINER, None
            )
            if active is None:
                return (yield)
            # Only an existing runner can have inherited an older context.
            runner = getattr(
                sys.modules.get("anyio.pytest_plugin"), "_current_runner", None
            )
            if runner is None:
                return (yield)
            return (yield from _sync_overrides(request, active, runner))
        # Register first so the fixture's own teardown still sees its container.
        cleanup = ExitStack()
        request.addfinalizer(cleanup.close)
        container = yield
        if not isinstance(container, Container):
            return container
        cleanup.callback(setattr, self, "_fixture_container", self._fixture_container)
        self._fixture_container = container
        if container is request.config.stash.get(CONTAINER, None):
            return container
        if not container._test_mode:
            container.enable_test_mode()
            cleanup.callback(container.disable_test_mode)
        previous = get_global_container_or_none()
        if uses_global_container() and previous is not container:
            reset_global_container()
            set_global_container(container)
            cleanup.callback(_restore_global, previous)
        return container

    @pytest.fixture(scope="session")
    @staticmethod
    def container(request: pytest.FixtureRequest) -> Container:
        """Container fixture."""
        container = request.config.stash.get(CONTAINER, None)
        if container is not None:
            return container
        return _find_container(request)

    @pytest.fixture(autouse=True)
    def _anydi_inject(self, request: pytest.FixtureRequest) -> None:
        """Resolve test arguments after fixtures have applied their overrides."""
        parameters = _get_injectable_params(request)
        if not parameters:
            return

        # Autouse fixture order varies across pytest versions. Ask pytest to
        # set up the test's own fixtures, leaving injected arguments to AnyDI.
        info = request.node._fixtureinfo
        injected = {name for name, _ in parameters}
        for name in info.initialnames:
            if name == request.fixturename or name in injected:
                continue
            if name in info.name2fixturedefs:
                request.getfixturevalue(name)

        if inspect.iscoroutinefunction(request.function) or inspect.isasyncgenfunction(
            request.function
        ):
            _ainject(request, parameters)
        else:
            _inject(request, parameters)


def _sync_overrides(
    request: SubRequest, container: Container, runner: TestRunner
) -> Generator[None, Any, Any]:
    """Mirror just the bindings added by this fixture into AnyIO's shared task."""
    overrides = container._resolver._overrides
    before = overrides.get(None)
    result = yield
    after = overrides.get(None)
    if not after or after is before:
        return result
    # A fixture requested from inside an async test already runs in that
    # task. AnyIO versions with a reentrancy check cannot be entered again.
    is_running = getattr(runner, "is_running", None)
    if is_running is not None and is_running():
        return result

    async def apply() -> AsyncGenerator[None]:
        # Keep async fixtures' own bindings and reuse the original override
        # objects so both contexts share the same scoped instances.
        values = overrides.get({}).copy()
        for key, binding in after.items():
            if before is None or before.get(key) is not binding:
                values.pop(key, None)
                values[key] = binding
        token = overrides.set(values)
        try:
            yield
        finally:
            overrides.reset(token)

    fixture = iter(runner.run_asyncgen_fixture(apply, {}))
    next(fixture)
    request.addfinalizer(lambda: next(fixture, None))
    return result


def _activate(config: pytest.Config, container: Container) -> None:
    """Put the container into test mode for the rest of the session."""
    config.stash[CONTAINER] = container
    # A container already in test mode belongs to whoever enabled it
    if not container._test_mode:
        container.enable_test_mode()
        config.stash[_ACTIVATED].append(container)


def _use_as_global(config: pytest.Config, container: Container) -> None:
    """Point global references at the container under test."""
    if not uses_global_container():
        return
    previous = get_global_container_or_none()
    if previous is container:
        return
    reset_global_container()
    set_global_container(container)
    config.stash.setdefault(_REPLACED_GLOBAL, previous)


def _inject(request: pytest.FixtureRequest, parameters: list[tuple[str, Any]]) -> None:
    """Inject dependencies into sync test functions."""
    container = cast(Container, request.getfixturevalue("container"))

    for name, dependency_type in parameters:
        if not container.has_provider_for(dependency_type):
            continue
        try:
            request.node.funcargs[name] = container.resolve(dependency_type)
        except Exception:  # pragma: no cover
            logger.warning("Failed to resolve '%s' for %s", name, request.node.nodeid)


def _ainject(request: pytest.FixtureRequest, parameters: list[tuple[str, Any]]) -> None:
    """Inject dependencies into async test functions."""
    if "anyio_backend" not in request.fixturenames:
        raise pytest.fail.Exception(
            "To run async test functions with `anyio`, "
            "please configure the `anyio` pytest plugin.\n"
            "See: https://anyio.readthedocs.io/en/stable/testing.html",
            pytrace=False,
        )

    container = cast(Container, request.getfixturevalue("container"))

    async def _resolve() -> None:
        for name, dependency_type in parameters:
            if not container.has_provider_for(dependency_type):
                continue
            try:
                request.node.funcargs[name] = await container.aresolve(dependency_type)
            except Exception:  # pragma: no cover
                logger.warning(
                    "Failed to resolve '%s' for %s", name, request.node.nodeid
                )

    # `anyio` keeps these out of its public API, so a version that renames them
    # breaks async injection only, not every test run that imports this plugin.
    try:
        from anyio.pytest_plugin import extract_backend_and_options, get_runner
    except ImportError:  # pragma: no cover - a version that moved them
        raise pytest.fail.Exception(
            "Injecting dependencies into async tests needs "
            "`extract_backend_and_options` and `get_runner` from "
            "`anyio.pytest_plugin`, which this version of `anyio` does not "
            "have. Resolve the dependency in the test instead, or report it.",
            pytrace=False,
        ) from None

    anyio_backend = request.getfixturevalue("anyio_backend")
    backend_name, backend_options = extract_backend_and_options(anyio_backend)

    with get_runner(backend_name, backend_options) as runner:
        runner.run_fixture(_resolve, {})


def _get_injectable_params(
    request: pytest.FixtureRequest,
) -> list[tuple[str, Any]]:
    """Get injectable parameters for a test function."""
    fixture_names = set(request.node._fixtureinfo.initialnames) - set(
        request.node._fixtureinfo.name2fixturedefs.keys()
    )

    autoinject = cast(bool, request.config.getini("anydi_autoinject"))

    has_any_explicit = False
    explicit_params: list[tuple[str, Any]] = []
    all_params: list[tuple[str, Any]] = []

    annotations = get_annotations(request.function, eval_str=True)

    for name, annotation in annotations.items():
        if name in ("request", "return"):
            continue

        dependency_type, is_explicit = _extract_dependency_type(annotation)

        if is_explicit:
            has_any_explicit = True
            explicit_params.append((name, dependency_type))
        elif name in fixture_names:
            all_params.append((name, dependency_type))

    # Priority: explicit markers > autoinject
    if has_any_explicit:
        return explicit_params
    if autoinject:
        return all_params
    return []


def _extract_dependency_type(annotation: Any) -> tuple[Any, bool]:
    """Extract the actual type and whether it has an explicit injection marker.

    Handles Provide[T] and Annotated[T, Inject()].
    Keep the provider's metadata when Python flattens nested Annotated types.
    """
    if get_origin(annotation) is Annotated:
        origin, *metadata = get_args(annotation)
        qualifiers = [item for item in metadata if not is_marker(item)]
        if len(qualifiers) != len(metadata):
            return (Annotated[origin, *qualifiers] if qualifiers else origin), True
    return annotation, False


def _import_configured_container(config: pytest.Config) -> Container | None:
    """Import the container named by `anydi_container`, if set."""
    container_path = cast(str | None, config.getini("anydi_container"))
    if not container_path:
        return None
    try:
        return import_container(container_path)
    except ImportError as exc:
        raise pytest.UsageError(
            f"Failed to load container from config "
            f"'anydi_container={container_path}': {exc}"
        ) from exc


def _detect_container(config: pytest.Config) -> Container | None:
    """Find the container from config, the global one or `anydi_django`."""
    container = _import_configured_container(config)
    if container is not None:
        return container

    global_container = get_global_container_or_none()
    if global_container is not None:
        return global_container

    pluginmanager = config.pluginmanager
    if pluginmanager.hasplugin("django") and importlib.util.find_spec("anydi_django"):
        return import_container("anydi_django.container")
    return None


def _find_container(request: pytest.FixtureRequest) -> Container:
    """Find container from config or auto-detection."""
    container = _detect_container(request.config)
    if container is not None:
        return container

    raise pytest.FixtureLookupError(
        None,
        request,
        "`container` fixture is not found and 'anydi_container' config is not set. "
        "Either define a `container` fixture in your test module, create a global "
        "container or set 'anydi_container' in pytest.ini.",
    )
