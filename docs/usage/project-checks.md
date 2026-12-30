# Project checks and compatibility

Match the documentation version to the version in your lockfile.
The [reference](../reference.md) lists the public imports and signatures.
The versioned `llms.txt` links to Markdown guides. Use `llms-full.txt` to
read them together.

## Before you deploy

Run the following checks with your project's dependencies installed. Replace
`myapp:container` with the same container or factory that your application uses.

```shell
uv run ruff check .
uv run ty check
uv run pytest
uv run anydi myapp:container --check --format json
```

Run the check after registering modules and scanning packages. Framework
adapters can validate injection markers during installation. Import the code
that installs the adapter if you want to check those parameters. Integration
tests still need to exercise request boundaries and actual endpoints. A graph
check cannot predict arbitrary calls to `resolve()`, discover unimported classes
or verify values that arrive in a request.

## Lifecycle guarantees and limits

| Operation | Behavior |
| --- | --- |
| `check()` | Inspects a copy of the registry. You can keep registering providers afterwards. |
| `build()` | Validates registrations without opening resources. A second call raises `RuntimeError`. Use `rebuild()` to validate again. |
| `start()` and `astart()` | Acquire singleton resources. A failed attempt releases its resources and drops its newly cached instances. |
| `close()` and `aclose()` | Close resources once in reverse acquisition order. Plain singleton values can survive closing the container. |
| `scoped_context()` and `ascoped_context()` | Reuse an active context by default. Pass `isolated=True` to open a fresh one. |
| `override()` | Replaces a dependency and its aliases in the current context. Nested blocks restore the previous binding. |

Finish registration and startup before serving concurrent requests. Wait for
tasks to finish before closing their context. Child asyncio tasks inherit
the current context and can share cached instances. Open an
[isolated scope](scopes.md) inside each task when it needs a separate session.
Child tasks inherit [test overrides](testing.md#nested-overrides-and-parallel-tests)
when you create them. Keep synchronous and asynchronous startup
and shutdown paired. See [resource management](providers/resources.md) for
cancellation and cleanup.

### Tasks that outlive a scope

Previously a child task could reopen a resource after its parent had
already run the scope's cleanup. Access through `resolve()`, `aresolve()`
or a lazy reference now raises `LookupError` in that expired context.
Entering the scope again creates a fresh context. If the child can run
before the parent exits, use `isolated=True` to give it its own lifetime
from the start.

### Upgrading integrations from 0.91

Starting with `0.92.0`, a request context you open around a client call
stays separate from the context the middleware opens for that call.
This applies to HTTP requests, WebSocket connections and messages handled
by the `FastStream` middleware. `Typer` also opens fresh request and custom
scopes for each injected callback that needs them.

If a test used `context.set()` on the outer request to supply a dependency
to a handler, switch to a [test override](testing.md#overriding-dependencies)
or provide the value inside the handler's own scope. An explicit nested
`container.arequest_context()` still reuses an active context by default.

### Concurrent resolution

Since `0.89.1`, a worker thread calling `resolve()` and a task calling
`aresolve()` share the first successful result of a synchronous provider in
the same singleton or scoped context. If creation fails, another caller can
retry. Use `create()` or `acreate()` when you need a fresh instance.

Use `await container.aresolve(...)` on the event loop. If you call `resolve()`
there while the same loop is opening a resource, it raises `RuntimeError`.
Waiting synchronously would prevent the resource from finishing.

### Free-threaded Python

On free-threaded CPython 3.14, two threads could each create an instance
on the first call to `resolve()` in the same scope. Since `0.94.0`, each
context owns its lock before a worker can use it. Threads that resolve
the same synchronous singleton or share a request or custom scope get
the same cached instance. The service itself must be safe to share.

CI checks that the GIL stays disabled through the test suite on CPython
3.14. For a thread pool, [choose the context for each job](testing.md#thread-pools)
to control which scopes and overrides the worker sees.

Finish registration before sharing a container. Concurrent registry changes,
simultaneous startup and shutdown, and sharing async resources across event
loops remain outside these guarantees.

## Compatibility

### What the public API covers

Use the names in `anydi.__all__` and the methods and properties in the
[reference](../reference.md). The contract includes the sync and async
context managers, `context.get()` and `context.set()` on scoped contexts,
and the documented imports and setup functions of the bundled integrations.
Third-party frameworks control their own APIs and version requirements.

You can rely on how you pass arguments, the defaults, whether a call needs
`await`, and the documented results and exceptions. For example, pass the
dependency type positionally in `container.resolve(Service)`. Use the keyword
`scope` in `container.register(Service, scope="request")`.

Modules whose names start with an underscore, generated resolver code, cache
layouts and the internal classes that store registration metadata can change.
Use the container's methods to update the registry. Import `Provider` from
`anydi` when you supply definitions to the constructor.

### Releases and deprecations

Starting with `0.90.0`, the following rules apply to the public API.

| Release | What to expect |
| --- | --- |
| Patch | Fixes preserve supported calls. Fixing a bug can change an incorrect result. |
| Minor before `1.0` | New features and announced incompatible changes. Read the migration notes before upgrading. |
| From `1.0` | Semantic versioning. Minor releases add compatible features. Incompatible changes require a major release. |

When a Python API is deprecated, the release notes give the replacement and
the earliest removal version. Calls to deprecated functions and methods emit
`DeprecationWarning`. During `0.x`, the old API stays available through the
minor series that announces the deprecation. For example, an API deprecated
in `0.91.0` would remain available in every `0.91.x` patch. From `1.0`, it
stays available until at least the next major release.

Run `uv run pytest -W default::DeprecationWarning` before an upgrade to see
warnings from the calls your tests exercise. Check the
[release notes](https://github.com/python-anydi/anydi/releases) for migration
steps. If you're upgrading from `0.88.0`, enter each override before you
create the tasks that need it.

### CLI compatibility

The [inspection reports](cli.md#json-compatibility) and `Diagnostic.to_dict()`
use schema version 1. The schema version changes independently of the package
version. Tools can rely on the documented exit codes and diagnostic codes.
Text output, message wording and source locations can change.

## Example instructions for coding agents

Adapt this section for your project's `AGENTS.md`.

```markdown
- Check the installed AnyDI version and read its matching API reference.
- Register providers in the application container. Use explicit return types.
- Use singleton scope for shared services and request scope for request data.
- Put cleanup in a finally block around yield. Keep network I/O out of imports.
- Use Provide[T] at injection points and await aresolve() for async dependencies.
- Wrap test overrides in container.test_mode() before creating child tasks.
- Run the project's lint, type and test checks, then run
  uv run anydi myapp:container --check --format json.
- Before changing a provider, inspect its users with
  uv run anydi myapp:container --dependents ProviderName.
```
