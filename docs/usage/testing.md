# Testing

## Overriding dependencies

Use the `.override(dependency_type, instance)` context manager to replace a dependency temporarily during testing. It helps you isolate code from its dependencies.
When the block ends, `AnyDI` restores the previous binding, even if the block raises an exception or the task gets cancelled.

```python
from dataclasses import dataclass
from unittest import mock

from anydi import Container, Inject


@dataclass(kw_only=True)
class Item:
    name: str


class Repository:
    def __init__(self) -> None:
        self.items: list[Item] = []

    def all(self) -> list[Item]:
        return self.items


class Service:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    def get_items(self) -> list[Item]:
        return self.repo.all()


container = Container()
container.register(Repository, scope="singleton")
container.register(Service, scope="singleton")


@container.inject
def get_items(service: Service = Inject()) -> list[Item]:
    return service.get_items()


def test_handler() -> None:
    repo_mock = mock.Mock(spec=Repository)
    repo_mock.all.return_value = [Item(name="mock1"), Item(name="mock2")]

    with container.test_mode():
        with container.override(Repository, repo_mock):
            assert get_items() == [Item(name="mock1"), Item(name="mock2")]
```

Or using nested context managers in a single `with` statement:

```python
def test_handler() -> None:
    repo_mock = mock.Mock(spec=Repository)
    repo_mock.all.return_value = [Item(name="mock1"), Item(name="mock2")]

    with container.test_mode(), container.override(Repository, repo_mock):
        assert get_items() == [Item(name="mock1"), Item(name="mock2")]
```

### Nested overrides and parallel tests

You can override the same dependency twice. Its aliases share the same binding.
The inner block restores the outer replacement when it exits.

```python
def test_nested_overrides() -> None:
    outer = Repository()
    inner = Repository()

    with container.test_mode():
        original = container.resolve(Repository)
        with container.override(Repository, outer):
            with container.override(Repository, inner):
                assert container.resolve(Repository) is inner
            assert container.resolve(Repository) is outer
        assert container.resolve(Repository) is original
```

Since `0.89.0`, `test_mode()` and `override()` follow the current Python context.
A new `asyncio` task inherits the bindings active when you create it. It keeps
them even if the parent exits the block. Changes in one task stay local to it.
A worker running in a fresh context starts without overrides. APIs such as
`asyncio.to_thread()` copy the caller's context.

Tasks can still share the same replacement object, singleton or request scope.
Use a separate replacement in each task if your test mutates it. For separate
request data, open an [isolated scope](scopes.md) inside each task.

### Thread pools

On Python 3.14, `sys.flags.thread_inherit_context` controls whether a new
thread inherits the caller's context. Free-threaded builds enable this by
default. A pool can start its first worker inside an override and reuse that
worker after the block ends. The worker can still see the replacement.

Choose a context for **each submission**. Use `copy_context().run` to pass
the current bindings or `Context().run` to start with an empty context.

```python
from concurrent.futures import ThreadPoolExecutor
from contextvars import Context, copy_context

from anydi import Container


class Client:
    pass


container = Container()
container.register(Client, scope="singleton")
container.build()
replacement = Client()

with container.test_mode(), ThreadPoolExecutor(max_workers=1) as pool:
    original = container.resolve(Client)
    with container.override(Client, replacement):
        job = pool.submit(copy_context().run, container.resolve, Client)
        assert job.result() is replacement
        isolated = pool.submit(Context().run, container.resolve, Client)
        assert isolated.result() is original

    next_job = pool.submit(copy_context().run, container.resolve, Client)
    assert next_job.result() is original
```

Copying a context also shares the active request scope. Wait for the worker
before closing that scope. To give a job its own request-scoped instances,
open `container.request_context()` inside the job in a fresh `Context()`.

### Overriding lazy references

Dependencies obtained with [`container.ref()`](references.md) are overridden the same way. A reference always asks the container for the current instance. The override applies even if the reference was already used:

```python
repo = container.ref(Repository)


def get_items() -> list[Item]:
    return repo.all()


def test_handler() -> None:
    repo_mock = mock.Mock(spec=Repository)
    repo_mock.all.return_value = [Item(name="mock1"), Item(name="mock2")]

    with container.test_mode(), container.override(Repository, repo_mock):
        assert get_items() == [Item(name="mock1"), Item(name="mock2")]
```

## Test mode

Enter `container.test_mode()` before you first resolve a service. In test mode,
`AnyDI` tracks dependencies stored as attributes on objects with a `__dict__`.
A service can then see a new repository through `service.repo` even if you
resolved the service before entering `override()`.

```python
def test_existing_service() -> None:
    with container.test_mode():
        service = container.resolve(Service)
        replacement = Repository()
        with container.override(Repository, replacement):
            assert service.repo is replacement
```

Services created outside test mode keep their original references. An override
also can't recompute a value that a constructor or factory already calculated.
Use `container.create()` or `await container.acreate()` inside the block to get
a fresh result.

If a provider first runs under an override of one of its declared dependencies,
`AnyDI` caches its result separately for that binding and scope. Other contexts
can still resolve the original provider. Resources follow the lifetime of the
owning scope, so exiting an override block alone doesn't close them.

The [pytest plugin](#the-pytest-plugin) enables test mode for the whole
container. You can do the same with `container.enable_test_mode()` and
`container.disable_test_mode()`. Each override still follows the current context.

## Overriding providers with modules

You can create a testing module that overrides providers from your application modules. Use `@provider(scope="...", override=True)` to replace specific providers:

```python
from anydi import Container, Module, provider


class Database:
    def __init__(self, url: str) -> None:
        self.url = url


class UserService:
    def __init__(self, db: Database) -> None:
        self.db = db


class AppModule(Module):
    @provider(scope="singleton")
    def database(self) -> Database:
        return Database(url="postgresql://prod-server/db")

    @provider(scope="singleton")
    def user_service(self, db: Database) -> UserService:
        return UserService(db=db)


class TestingModule(Module):
    @provider(scope="singleton", override=True)
    def database(self) -> Database:
        return Database(url="sqlite:///:memory:")


# Setup container with both modules
container = Container()
container.register_module(AppModule())
container.register_module(TestingModule())

# UserService will use the overridden database from TestingModule
service = container.resolve(UserService)
assert service.db.url == "sqlite:///:memory:"
```

This approach is useful when you want to:

- Replace production dependencies with test doubles (e.g., in-memory databases)
- Override multiple providers in one place
- Share testing configuration across multiple test files

## The pytest plugin

`AnyDI` has a pytest plugin that injects dependencies into test functions. This makes tests simpler and cleaner.

### Configuration

#### Container setup

You can provide a container for tests in two ways:

**Option 1: Use the `anydi_container` configuration**

Set the `anydi_container` option in your `pytest.ini` or `pyproject.toml`:

```ini
# pytest.ini
[pytest]
anydi_container = myapp.container:container
```

```toml
# pyproject.toml
[tool.pytest.ini_options]
anydi_container = "myapp.container:container"
```

The configuration accepts:

- Container instances: `myapp.container:container` or `myapp.container.container`
- Factory functions: `myapp.container:create_container`

```python
# myapp/container.py
def create_container() -> Container:
    container = Container()
    # ... register providers
    return container
```

**Option 2: Define a `container` fixture**

Or define a `container` fixture in your test suite (e.g., in `conftest.py`):

```python
import pytest

from anydi import Container

from myapp import container as myapp_container


@pytest.fixture(scope="session")
def container() -> Container:
    return myapp_container
```

**Note:** The fixture takes priority over the configuration if both are defined.

#### Test mode

The plugin puts the container in test mode before the first fixture runs, so a fixture can override through the container your application imports, without requesting the `container` fixture:

```python
# conftest.py
from collections.abc import Iterator
from unittest import mock

import pytest

from myapp.container import container
from myapp.payments import PaymentClient


@pytest.fixture(scope="session", autouse=True)
def payment_client_mock() -> Iterator[mock.MagicMock]:
    payment_client_mock = mock.MagicMock(spec=PaymentClient)
    with container.override(PaymentClient, payment_client_mock):
        yield payment_client_mock
```

This works for the container named by `anydi_container` and for a global
container that exists at collection time. The plugin turns off the test
mode it enabled when the session ends.

On `pytest` 8.4 and 9, `AnyDI` resolves injected test arguments after
`pytest` sets up the test's fixtures. If a function-scoped fixture overrides
the same dependency as a session-scoped fixture, the test gets the
function-scoped replacement. This applies to sync and async tests, even
when the injected argument comes first in the test signature.

If you supply a different container through a `container` fixture, the
plugin enables test mode for the lifetime of that fixture. Global references
follow the fixture through its teardown. Afterwards the plugin restores the
previous global container and leaves any pre-existing test mode in place.

#### Synchronous overrides in AnyIO tests

Use one synchronous fixture for both sync and async tests. For example, to
give each test its own payment client, change the fixture above to:

```python
@pytest.fixture(autouse=True)
def payment_client_mock() -> Iterator[mock.MagicMock]:
    client = mock.MagicMock(spec=PaymentClient)
    with container.override(PaymentClient, client):
        yield client
```

Even when a module or session fixture keeps the AnyIO runner alive across
tests, async fixtures that depend on `payment_client_mock`, injected
arguments and `container.ref(PaymentClient)` see the same mock. The plugin
restores the previous bindings at fixture teardown, including after a test
fails. This also works with `anydi_autoinject = false`.

Only AnyDI overrides travel from the synchronous fixture into the AnyIO
runner. Other context variables and tasks that have already started keep
their own contexts.

#### Turning the plugin off

The plugin is on wherever `AnyDI` is installed. To turn it off in a project, set `anydi = false`. The plugin then adds no `container` fixture, injects nothing and leaves the container untouched:

```toml
# pyproject.toml
[tool.pytest.ini_options]
anydi = false
```

### Usage

#### Explicit injection with `Provide[T]`

Use `Provide[T]` to mark parameters for injection from the container:

```python
from anydi import Container, Provide


def test_service_get_items(
    container: Container,
    service: Provide[Service],
) -> None:
    repo_mock = mock.Mock(spec=Repository)
    repo_mock.all.return_value = [Item(name="mock1"), Item(name="mock2")]

    with container.override(Repository, repo_mock):
        assert service.get_items() == [Item(name="mock1"), Item(name="mock2")]
```

Dependencies are resolved from the container based on type annotations.

### Auto-injection

Auto-injection is **enabled by default**. The plugin automatically injects any test parameter that matches a type registered in the container:

```python
def test_service(service: Service) -> None:
    assert service.get_items() == []
```

To disable auto-injection, set `anydi_autoinject = false`:

```ini
# pytest.ini
[pytest]
anydi_autoinject = false
```

```toml
# pyproject.toml
[tool.pytest.ini_options]
anydi_autoinject = false
```

### Testing with `.create()`

For more control over dependency injection in tests, use the `.create()` method to instantiate classes with overridden dependencies:

```python
def test_handler(container: Container) -> None:
    repo_mock = mock.Mock(spec=Repository)
    repo_mock.all.return_value = [Item(name="mock1"), Item(name="mock2")]

    service = container.create(Service, repo=repo_mock)

    assert service.get_items() == [Item(name="mock1"), Item(name="mock2")]
```
