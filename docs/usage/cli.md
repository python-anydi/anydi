# Command line interface

`AnyDI` provides a CLI tool to validate and visualize your dependency graph.

## Basic usage

```shell
anydi myapp.container:container
```

This command loads the container from `myapp/container.py` and prints the dependency tree.

You can also use a factory function that returns a container:

```shell
anydi myapp.container:create_container
```

## Check a container in CI

Use `--check` to validate registrations without starting the application. This
example is a complete `myapp.py` you can use with the commands below.

```python
from anydi import Container


class Database:
    pass


class UserRepository:
    def __init__(self, db: Database) -> None:
        self.db = db


class UserService:
    def __init__(self, repo: UserRepository) -> None:
        self.repo = repo


container = Container()
container.register(Database)
container.register(UserRepository)
container.register(UserService)
```

```shell
anydi myapp:container --check
anydi myapp:container --check --format json
anydi myapp:container --check --entry-point UserService --sync
```

The check follows registered providers, aliases, decorated dependencies, references
and injection points that the container has seen. It checks all registrations even
when you pass an entry point. Use `--sync` to check paths that must work with
`resolve()`. An ordinary sync factory can use async dependencies when you call
`aresolve()`, so the default check allows those paths. Like `ref()`, the sync
check assumes you start async singleton resources with `await container.astart()`.

An exit status of `0` means the check passed. A validation, import, scan or lookup
failure returns `1`. Invalid CLI arguments return `2`. Text errors go to stderr.
With `--format json`, a valid command writes one JSON document to stdout, even
on failure. A successful check returns the following fields.

```json
{"schema_version": 1, "ok": true, "diagnostics": []}
```

To see a failure, remove `container.register(Database)` from the example. The
`MISSING_DEPENDENCY` diagnostic identifies `UserRepository.db` and shows the
path from `myapp.UserService` through `myapp.UserRepository` to `myapp.Database`.
Restore the registration before continuing.

The checker never resolves instances or runs provider factories. Python still
imports the application, calls the container factory if you supplied one, and
evaluates annotations. Keep setup that performs I/O in resource providers.
If importing the application calls `build()` and fails, the CLI can report only
that first failure. Supply a factory that returns an unbuilt container to collect
independent failures together.

### Diagnostic codes

| Code | What to check |
| --- | --- |
| `MISSING_DEPENDENCY` | Register the missing type or declare a scoped value with `from_context=True`. |
| `CYCLIC_DEPENDENCY` | Follow the path back to the repeated provider, including aliases. |
| `INVALID_SCOPE` | Compare `scope` and `required_scope`. A singleton cannot hold a request provider. |
| `ASYNC_DEPENDENCY` | Use asynchronous resolution or move setup to a singleton resource. |
| `TRANSIENT_REFERENCE` | Resolve a fresh instance instead of keeping a reference. |
| `UNKNOWN_PROVIDER`, `AMBIGUOUS_PROVIDER` | Check the spelling and use the fully qualified identifier from the snapshot. |
| `IMPORT_ERROR`, `SCAN_ERROR` | Check the import path or package and inspect startup locally. |
| `INVALID_PROVIDER`, `VALIDATION_ERROR` | Check provider annotations, aliases and scope declarations. |

Each record has a stable `code`, a human-readable `message`, and a `path` of
qualified identifiers. The fields `dependency`, `provider`, `scope`, `parameter`,
`requires`, `required_scope`, `file` and `line` are nullable. Source locations
point to factory or class definitions when Python can find them. A shared
failure has one representative path. Applications should branch on the code
and tolerate additional fields.

### Check in Python

```python
from myapp import UserService, container

errors = container.check(sync_entry_points=[UserService])
assert errors == ()
assert not container.ready
container.build()
```

`check()` returns a tuple of [diagnostics](../reference.md#diagnostics) and leaves
the live registry unchanged. `build()` still raises on the first failure and
marks the container ready on success. For graph errors, you can read
`exc.diagnostic` on the existing exception.

## Inspect providers

```shell
anydi myapp:container --explain UserRepository
anydi myapp:container --dependencies UserService --format json
anydi myapp:container --dependents myapp.Database --format json
anydi myapp:container --unreachable --entry-point UserService
anydi myapp:container --snapshot > graph.json
```

Use a short name if it is unique, or pass the full identifier. An alias selects
its canonical provider. When even the qualified names match, the snapshot
appends `#1`, `#2` and so on in registration order. Use the complete ID,
including the suffix, to select one. `--explain` shows the scope, factory, source location
and active overrides. Queries describe declared dependencies even while an
instance override is active.

Graph labels keep nested type arguments and `Annotated` qualifiers. For example,
you can run `anydi myapp:container --explain 'tuple[Validator, ...]'`.
When short labels collide, the graph includes the module paths for those types.
Use `--full-path` to show module paths on all types, including aliases. For
scripts, use the exact IDs returned by `--snapshot`.

`--dependencies` follows a provider's inputs. `--dependents` follows the same
links in reverse. Each result separates immediate neighbors (`direct`) from
other reachable providers (`transitive`). Repeat `--entry-point` to supply
multiple roots. An unreachable provider may still be used by another route,
a scheduled task or a dynamic call.

`--snapshot` exports a sorted `providers` array with qualified IDs, factory
metadata, aliases, scope, context and override flags, and parameter links.
It uses the same versioned envelope as `--check`. The built-in container is
omitted. String qualifiers on `Annotated` types are public provider names.
Keep secrets out of names, scopes and source paths. The report excludes
default values, override instances and raw import exception messages.

Use the same working directory to compare snapshots. Keep using `-o json`
for the original graph format shown below.

### JSON compatibility

Use the [version 1 JSON Schema](../schemas/inspection-v1.json) for inspection
commands. The root validates the common report. To require the result fields
for one command, select its definition in the same schema document. For
example, `#/definitions/explain` checks the result of `--explain`.

| Definition | Required fields on success in addition to `schema_version`, `ok` and `diagnostics` |
| --- | --- |
| `check` | None |
| `explain` | `id`, `alias`, `provider`, `dependencies`, `dependents` |
| `dependencies` | `id`, `dependencies` |
| `dependents` | `id`, `dependents` |
| `unreachable` | `entry_points`, `unreachable` |
| `snapshot` | `providers` |

On success `diagnostics` is empty. On failure `ok` is false and `diagnostics`
contains at least one entry. Use `#/definitions/diagnostic` for one entry
or the result of `Diagnostic.to_dict()`. Invalid arguments exit with status
`2` before the CLI writes a report.

Check `schema_version` before reading the result. Within a schema version,
existing fields keep their types and meanings. A release can add fields and
diagnostic codes. Ignore unfamiliar fields and treat unknown error codes as
failures. Removing a required field or changing its type requires a new schema
version.

The [original JSON graph](#json) from `-o json` has its own unversioned
format. Use `--snapshot` when you need versioned provider records.

## Output formats

### Tree (Default)

Shows dependencies as a tree:

```shell
anydi myapp:container
```

Output:

```
UserService (singleton)
├── repo: UserRepository (singleton)
│   └── db: Database (singleton)
└── cache: Cache (singleton)
```

### Mermaid

Generate [Mermaid](https://mermaid.js.org/) diagram:

```shell
anydi myapp:container -o mermaid
```

Output:

```mermaid
graph TD
    UserService["UserService (singleton)"] -->|repo| UserRepository["UserRepository (singleton)"]
    UserRepository["UserRepository (singleton)"] -->|db| Database["Database (singleton)"]
    UserService["UserService (singleton)"] -->|cache| Cache["Cache (singleton)"]
```

#### Render with mermaid-cli

Install [mermaid-cli](https://github.com/mermaid-js/mermaid-cli):

```shell
npm install -g @mermaid-js/mermaid-cli
```

Generate PNG image:

```shell
anydi myapp:container -o mermaid | mmdc -i - -o graph.png
```

Generate SVG:

```shell
anydi myapp:container -o mermaid | mmdc -i - -o graph.svg
```

### DOT (Graphviz)

Generate [Graphviz](https://graphviz.org/) DOT format:

```shell
anydi myapp:container -o dot
```

Output:

```dot
digraph G {
    node [shape=box];
    "UserService (singleton)" -> "UserRepository (singleton)" [label="repo"];
    "UserRepository (singleton)" -> "Database (singleton)" [label="db"];
    "UserService (singleton)" -> "Cache (singleton)" [label="cache"];
}
```

#### Render with graphviz

Install Graphviz:

=== "macOS"

    ```shell
    brew install graphviz
    ```

=== "Ubuntu/Debian"

    ```shell
    apt install graphviz
    ```

=== "Windows"

    ```shell
    choco install graphviz
    ```

Generate PNG image:

```shell
anydi myapp:container -o dot | dot -Tpng -o graph.png
```

Generate SVG:

```shell
anydi myapp:container -o dot | dot -Tsvg -o graph.svg
```

### JSON

Generate JSON for custom processing:

```shell
anydi myapp:container -o json
```

Output:

```json
{
  "providers": [
    {
      "type": "Database",
      "scope": "singleton",
      "from_context": false,
      "dependencies": []
    },
    {
      "type": "UserRepository",
      "scope": "singleton",
      "from_context": false,
      "dependencies": [
        {"name": "db", "type": "Database"}
      ]
    },
    {
      "type": "UserService",
      "scope": "singleton",
      "from_context": false,
      "dependencies": [
        {"name": "repo", "type": "UserRepository"}
      ]
    }
  ]
}
```

Save to file:

```shell
anydi myapp:container -o json > graph.json
```

Custom indentation:

```shell
anydi myapp:container -o json --indent 4 > graph.json
```

## Options

### Full module path

Show full module paths in output:

```shell
anydi myapp:container --full-path
```

Output:

```
myapp.services.UserService (singleton)
└── repo: myapp.repositories.UserRepository (singleton)
    └── db: myapp.database.Database (singleton)
```

### Scan packages

Scan packages for providers before generating graph:

```shell
anydi myapp:container -s myapp
```

## Graph rendering options

| Option            | Short | Description                                      |
|-------------------|-------|--------------------------------------------------|
| `--output-format` | `-o`  | Output format: `tree`, `mermaid`, `dot`, `json`  |
| `--full-path`     |       | Show full module paths                           |
| `--indent`        | `-i`  | JSON indentation (default: 2)                    |
| `--scan`          | `-s`  | Packages to scan for providers                   |
| `--app-dir`      |       | Directory to add to the Python import path       |

Use `anydi --help` for all commands. `--format` is an alias for `--output-format`.
