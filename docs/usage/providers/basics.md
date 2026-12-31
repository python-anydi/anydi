# Provider basics

A provider is a function or a class that returns an instance of one type. You register it with `Container`, and from then on the container can resolve that type wherever it is asked for.

## Registering providers

To register a provider, use the `register` method of the `Container`. The method takes the `dependency_type` (the type of the object) and the `factory` (the provider function or class), and a `scope`.

If the `factory` is not provided, the `dependency_type` itself is used as the factory (e.g., when registering a class).

**Important:** `AnyDI` uses **lazy registration**. This means a provider's dependencies are not checked immediately upon registration. The check happens later in one of two cases:

- **On-demand**: When you resolve the provider for the first time with `resolve()`.
- **Upfront**: When you validate all providers at once with `build()`.

```python
from anydi import Container


class EmailService:
    def send(self, to: str, subject: str) -> None:
        print(f"Sending email to {to}: {subject}")


container = Container()

# Explicitly using argument names
container.register(dependency_type=EmailService, scope="singleton")

# Using positional arguments (recommended)
container.register(EmailService, scope="singleton")

# Provider dependencies are checked on first resolve
service = container.resolve(EmailService)
service.send("user@example.com", "Welcome!")
```

You can also use the `@provider` decorator to register a provider function. The decorator registers the provider with `Container` automatically.

```python
from anydi import Container


class NotificationService:
    def notify(self, user_id: str, message: str) -> None:
        print(f"Notifying {user_id}: {message}")


container = Container()


@container.provider(scope="singleton")
def notification_service() -> NotificationService:
    return NotificationService()


service = container.resolve(NotificationService)
service.notify("user-123", "Hello!")
```

## Open generic providers

Register a generic class once and request a concrete type wherever you need
it. For example, a handler for users and a handler for orders can share one
repository implementation while keeping separate singleton instances.

```python
from typing import Generic, TypeVar

from anydi import Container

T = TypeVar("T")


class User: ...
class Order: ...
class Repository(Generic[T]): ...
class SQLRepository(Repository[T]): ...


class Handler(Generic[T]):
    def __init__(self, repo: Repository[T]) -> None:
        self.repo = repo


container = Container()
container.register(Repository, SQLRepository)
container.register(Handler)
container.build()

users = container.resolve(Handler[User])
orders = container.resolve(Handler[Order])

assert isinstance(users.repo, SQLRepository)
assert users.repo is container.resolve(Repository[User])
assert users.repo is not orders.repo
```

AnyDI substitutes the requested type arguments into constructor dependencies,
including inherited and nested annotations. A subclass such as
`class UserHandler(Handler[User])` also receives `Repository[User]`.
The same keys work with `Provide[Repository[User]]`, `container.ref()`,
`aresolve()` and `create()`.

### Choosing a factory

An explicit registration or alias for `Repository[User]` takes precedence over
the generic provider. Add it before `build()`. Other types still use the
generic provider.

```python
class UserRepository(Repository[User]): ...


container = Container()
container.register(Repository, SQLRepository)
container.register(UserRepository, alias=Repository[User])
assert isinstance(container.resolve(Repository[User]), UserRepository)
assert isinstance(container.resolve(Repository[Order]), SQLRepository)
```

A factory function can declare an open return type. Its type variables bind
the corresponding dependencies when a concrete key is requested.

```python
container = Container()
container.register(Repository, SQLRepository)


@container.provider(scope="singleton")
def handler(repo: Repository[T]) -> Handler[T]:
    return Handler(repo)


assert container.resolve(Handler[User]).repo is container.resolve(Repository[User])
```

Use a user-defined generic with a fixed number of ordinary type variables.
Arguments bind by position. For a function, use a distinct type variable in
each return position. Register partial patterns, qualified keys such as
`Annotated[Repository[User], "replica"]`, and built-in collections explicitly
for each concrete type. Python's type checker checks type variable bounds.
The container calls the original factory with the resolved dependencies.

### Open generic aliases

Use `alias` when you want to resolve a generic implementation through both
its concrete class and an interface. The two keys share one provider,
including its scope, cached instance and resource cleanup.

```python
container = Container()
container.register(SQLRepository, alias=Repository)
container.register(Handler)
container.build()

users = container.resolve(Repository[User])
assert users is container.resolve(SQLRepository[User])
assert users is container.resolve(Handler[User]).repo
assert users is not container.resolve(Repository[Order])
```

You can also call `container.alias(Repository, SQLRepository)` after registering
`SQLRepository`. Both generic classes must take the same number of type
arguments. AnyDI matches them by position. A generic factory can use
`@container.provider(scope="singleton", alias=Repository)` with a return
annotation of `SQLRepository[T]`.

An explicit provider or alias for `Repository[User]` takes precedence even if
you already resolved that key before `build()`. Other specializations keep
their existing bindings. Objects already handed to application code keep
their original dependencies.

In tests, `container.override(Repository[User], fake)` also affects
`SQLRepository[User]` while those keys are aliases. To change the implementation
for all generated specializations, register the replacement under the canonical
key with `container.register(SQLRepository, NewRepository, override=True)`.
To inspect an alias in the CLI, use a concrete key that appears in the graph,
such as `anydi myapp:container --explain 'Repository[User]'`.

### Validation and lifetime

- Each concrete key has its own scope and cache entry. In tests,
  `container.override(Repository[User], fake)` only changes that key.
- `build()` discovers concrete keys used by registered constructors, injected
  parameters and references. The graph shows the concrete providers.
  A direct request for a new key after startup validates it on first use.
- To validate a specific sync path in advance, call
  `container.check(sync_entry_points=[Handler[User]])`. This leaves the live
  registry unchanged. `has_provider_for(Handler[User])` checks availability
  before the first resolution, while `is_registered(Handler[User])` checks
  whether that concrete key has been registered.
- A bare class like `Repository` remains resolvable when its constructor
  needs no type arguments. For a constructor that depends on `T`, request
  a concrete key like `Handler[User]`.
- Avoid recursive expansion such as `Handler[T]` depending on
  `Handler[list[T]]`. AnyDI limits a dependency path to eight successive
  specializations of the same generic provider.

## Type aliases

Use the `alias` parameter in `register()` or `@provider` to register aliases inline:

```python
from anydi import Container

container = Container()

# Single alias
container.register(UserRepository, scope="singleton", alias=IRepository)

# Multiple aliases
container.register(RedisCache, scope="singleton", alias=[ICache, IStore])

# With @provider decorator
@container.provider(scope="singleton", alias=IDatabase)
def database() -> Database:
    return Database()

# Both resolve to the same instance
repo1 = container.resolve(UserRepository)
repo2 = container.resolve(IRepository)
assert repo1 is repo2
```

Alternatively, use `alias()` method separately:

```python
container.register(UserRepository, scope="singleton")
container.alias(IRepository, UserRepository)
```

!!! tip
    When using `scan()` with `@provided(alias=...)`, aliases are created automatically. See [Auto-Registration](auto-registration.md#aliases).

## Unregistering providers

To unregister a provider, use the `unregister` method of the `Container`. The method takes the dependency type you want to remove.

```python
from anydi import Container


class PaymentService:
    def process_payment(self, amount: float, currency: str) -> bool:
        print(f"Processing {amount} {currency}")
        return True


container = Container()


@container.provider(scope="singleton")
def payment_service() -> PaymentService:
    return PaymentService()


assert container.is_registered(PaymentService)

container.unregister(PaymentService)

assert not container.is_registered(PaymentService)
```

## Checking provider status

### Checking registration

To check if a provider is registered, use the `is_registered` method:

```python
from anydi import Container


class LoggerService:
    def log(self, message: str) -> None:
        print(f"[LOG] {message}")


container = Container()

# Before registration
assert not container.is_registered(LoggerService)

# Register the provider
container.register(LoggerService, scope="singleton")

# After registration
assert container.is_registered(LoggerService)
```

### Checking resolution

To check if a provider has a resolved instance, use the `is_resolved` method of the `Container`. This method takes the dependency type.

```python
from anydi import Container


class CacheService:
    def __init__(self) -> None:
        self.data: dict[str, str] = {}

    def get(self, key: str) -> str | None:
        return self.data.get(key)

    def set(self, key: str, value: str) -> None:
        self.data[key] = value


container = Container()


@container.provider(scope="singleton")
def cache_service() -> CacheService:
    return CacheService()


# Check if an instance is resolved
assert not container.is_resolved(CacheService)

cache = container.resolve(CacheService)
cache.set("name", "Alice")

assert container.is_resolved(CacheService)

container.release(CacheService)

assert not container.is_resolved(CacheService)
```

## Releasing instances

To release a provider instance, use the `release` method of the `Container`. This method takes the dependency type. You can also reset all instances with the `reset` method.

```python
from anydi import Container


class LoggerService:
    def log(self, message: str) -> None:
        print(f"[LOG] {message}")


class MetricsService:
    def record(self, metric: str, value: float) -> None:
        print(f"[METRIC] {metric}: {value}")


container = Container()
container.register(LoggerService)
container.register(MetricsService)

container.resolve(LoggerService)
container.resolve(MetricsService)

assert container.is_resolved(LoggerService)
assert container.is_resolved(MetricsService)

container.reset()

assert not container.is_resolved(LoggerService)
assert not container.is_resolved(MetricsService)
```

!!! note
    This pattern can be used while writing unit tests to ensure that each test case has a clean dependency graph.

---

**Next Steps:**
- [Named Providers](annotated.md) - Learn how to register multiple providers for the same type
- [Resource Management](resources.md) - Understand lifecycle management for resources
- [Scopes](../scopes.md) - Learn about different provider scopes
