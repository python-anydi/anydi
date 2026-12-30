# Reviewing API changes

Run `uv run pytest tests/contracts` to check Python calls and CLI reports.
The regular CI test matrix runs these checks. Run `uv run --group benchmarks ty check`
to check the inferred types in `test_typed_calls`.

## Python

The initial `public-api.txt` comes from the published AnyDI 0.89.1 wheel.
It records exports, constructors, methods, properties, async functions,
parameter names, positional and keyword boundaries, and defaults. It also
covers scoped context access and the setup functions of bundled integrations.
Type annotations vary across Python versions, so selected call sites use
`assert_type` separately.

Review the diff before changing the baseline. Restore unintended changes.
For an intentional change, follow the [compatibility policy](../../docs/usage/project-checks.md#compatibility),
update the relevant guide and docstrings, and include the reviewed baseline
in the same PR. To preview the diff and then regenerate the file, run

```sh
uv run python -m tests.contracts.test_public_api | diff -u tests/contracts/public-api.txt -
uv run python -m tests.contracts.test_public_api > tests/contracts/public-api.txt
```

Run `uv run --group docs pytest tests/docs` to check the published reference
and the Markdown exports.

## CLI

The [inspection schema](../../docs/schemas/inspection-v1.json) describes the
versioned reports. The root validates the common fields. Command definitions
require the payload for successful reports. Test both successful and failing
invocations when changing a command. Keep new fields optional for v1 readers.
For an incompatible change, publish a new schema version and document how to
migrate. The unversioned `-o json` graph has its own fixture in `test_cli.py`.
