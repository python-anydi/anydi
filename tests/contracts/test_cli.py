"""Exercise the CLI against the same schema that ships with the documentation."""

import json
import sys
from pathlib import Path
from typing import Any
from unittest.mock import patch

import fastjsonschema
import pytest

from anydi import Container, Diagnostic
from anydi._cli import main

SCHEMA = Path(__file__).parents[2] / "docs/schemas/inspection-v1.json"
COMMANDS = {
    "check": ["--entry-point", "Service", "--sync"],
    "explain": ["Port"],
    "dependencies": ["Service"],
    "dependents": ["Port"],
    "snapshot": [],
    "unreachable": ["--entry-point", "Service"],
}


class Port: ...


class Repository(Port): ...


class Service:
    def __init__(self, repo: Port) -> None:
        raise AssertionError("Inspection must not instantiate the service")


def valid() -> Container:
    container = Container()
    container.register(Repository, alias=Port)
    container.register(Service)
    container.register(int, scope="request", from_context=True)
    return container


def invalid() -> Container:
    container = Container()
    container.register(Service)
    return container


def _run(
    capsys: pytest.CaptureFixture[str], factory: str, *args: str, status: int = 0
) -> dict[str, Any]:
    argv = ["anydi", f"{__name__}:{factory}", *args]
    with patch.object(sys, "argv", argv), patch.object(sys, "path", sys.path.copy()):
        if status:
            with pytest.raises(SystemExit) as exc:
                main()
            assert exc.value.code == status
        else:
            main()
    out, err = capsys.readouterr()
    assert not err
    return json.loads(out)


@pytest.mark.parametrize("command", COMMANDS)
def test_inspection(capsys: pytest.CaptureFixture[str], command: str) -> None:
    schema = json.loads(SCHEMA.read_text())
    validate = fastjsonschema.compile({**schema, "$ref": f"#/definitions/{command}"})
    args = [f"--{command}", *COMMANDS[command]]
    if command != "snapshot":
        args.extend(["--format", "json"])

    success = _run(capsys, "valid", *args)
    assert success["ok"] is True
    assert success["schema_version"] == 1
    validate(success)
    validate({**success, "future_field": True})

    failure = _run(capsys, "invalid", *args, status=1)
    assert failure["ok"] is False
    assert failure["diagnostics"][0]["code"] == "MISSING_DEPENDENCY"
    validate(failure)

    # A report with only the common fields is a valid check, but misses
    # the result of every other command.
    if command != "check":
        with pytest.raises(fastjsonschema.JsonSchemaException):
            validate({"ok": True, "schema_version": 1, "diagnostics": []})


def test_report_schema() -> None:
    validate = fastjsonschema.compile(json.loads(SCHEMA.read_text()))
    report = {"schema_version": 1, "ok": True, "diagnostics": []}
    diagnostic = Diagnostic("IMPORT_ERROR", "Could not import the container.").to_dict()
    for change in (
        {"schema_version": 2},
        {"schema_version": True},
        {"ok": False},
        {"diagnostics": [diagnostic]},
    ):
        with pytest.raises(fastjsonschema.JsonSchemaException):
            validate({**report, **change})


def test_diagnostic_schema() -> None:
    schema = json.loads(SCHEMA.read_text())
    validate = fastjsonschema.compile({**schema, "$ref": "#/definitions/diagnostic"})
    diagnostic = Diagnostic("IMPORT_ERROR", "Could not import the container.").to_dict()
    validate(diagnostic)
    validate({**diagnostic, "future_field": True})
    for change in ({"schema_version": 2}, {"line": "first"}, {"path": "missing"}):
        with pytest.raises(fastjsonschema.JsonSchemaException):
            validate({**diagnostic, **change})


def test_snapshot_schema(capsys: pytest.CaptureFixture[str]) -> None:
    validate = fastjsonschema.compile(json.loads(SCHEMA.read_text()))
    data = _run(capsys, "valid", "--snapshot")
    validate(data)
    service = next(p for p in data["providers"] if p["id"].endswith(".Service"))
    parameter = service["parameters"][0]
    assert parameter["alias"].endswith(".Port")
    del parameter["type"]
    with pytest.raises(fastjsonschema.JsonSchemaException):
        validate(data)


def test_cli_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch.object(sys, "argv", ["anydi", "app:container", "--unreachable"]),
        pytest.raises(SystemExit) as exc,
    ):
        main()
    assert exc.value.code == 2
    out, err = capsys.readouterr()
    assert not out
    assert "--entry-point" in err


def test_original_json_graph(capsys: pytest.CaptureFixture[str]) -> None:
    data = _run(capsys, "valid", "-o", "json")
    assert data == {
        "providers": [
            {
                "type": "Repository",
                "scope": "singleton",
                "from_context": False,
                "dependencies": [],
                "aliases": ["Port"],
            },
            {
                "type": "Service",
                "scope": "singleton",
                "from_context": False,
                "dependencies": [{"name": "repo", "type": "Repository"}],
            },
            {
                "type": "int",
                "scope": "request",
                "from_context": True,
                "dependencies": [],
            },
        ]
    }
