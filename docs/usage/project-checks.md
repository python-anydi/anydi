# Project checks and compatibility

Use this guide with `AnyDI` 0.89.1. Match the documentation version to the
version in your lockfile. The [reference](../reference.md) lists the public
imports and signatures. The versioned `llms.txt` links to Markdown guides.
Use `llms-full.txt` to read them together.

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

### Concurrent resolution

Since `0.89.1`, a worker thread calling `resolve()` and a task calling
`aresolve()` share the first successful result of a synchronous provider in
the same singleton or scoped context. If creation fails, another caller can
retry. Use `create()` or `acreate()` when you need a fresh instance.

Use `await container.aresolve(...)` on the event loop. If you call `resolve()`
there while the same loop is opening a resource, it raises `RuntimeError`.
Waiting synchronously would prevent the resource from finishing.

These guarantees do not cover concurrent registry mutations, simultaneous
startup and shutdown, sharing async resources across event loops, or
free-threaded Python.

## Compatibility

Use imports from `anydi` and documented integration modules. Modules whose
names start with an underscore, resolver caches and generated code are internal.
During the `0.x` series, check the release notes before a minor upgrade.
Patch releases aim to preserve existing behavior. For applications moving
from 0.88.0, enter each override before you create the tasks that need it.

The [inspection commands](cli.md) and `Diagnostic.to_dict()` use schema
version 1. Read fields by name, ignore additional fields and check
`schema_version` before processing a report. Treat unknown diagnostic codes as
failures. Message wording, source lines and text formatting can change. The
original `-o json` graph keeps its existing shape.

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
