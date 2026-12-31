import json
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from contextvars import Context
from dataclasses import replace
from pathlib import Path
from typing import Annotated, Any, Generic, TypeVar
from unittest.mock import patch

import pytest

from anydi import Container, Diagnostic, Provide, singleton
from anydi._cli import main


class Database: ...


class Port: ...


class Repository(Port):
    def __init__(self, db: Database) -> None:
        raise AssertionError("inspection must not instantiate providers")


class Service:
    def __init__(self, repo: Port) -> None:
        self.repo = repo


class Handler:
    def __init__(self, service: Service) -> None:
        self.service = service


def make_graph() -> Container:
    container = Container()
    container.register(Handler)
    container.register(Service)
    container.register(Repository, alias=Port)
    container.register(Database)
    return container


def test_linking_preserves_metadata_and_detaches_removed_defaults() -> None:
    container = Container()
    fallback = Database()

    @container.provider(scope="request", override=True)
    async def resource(db: Database = fallback) -> AsyncIterator[str]:
        yield str(db)

    original = container.providers[str]
    (parameter,) = original.parameters
    database = container.register(Database, scope="request")
    assert container.check() == ()
    assert container.providers[str] is original
    assert parameter.provider is None

    container.build()
    linked = container.providers[str]
    expected = replace(parameter, provider=database, shared_scope=True)
    assert linked == replace(original, parameters=(expected,))

    container.unregister(Database)
    container.rebuild()
    assert container.providers[str] == original
    assert linked.parameters[0].provider is database
    assert container.providers[str].parameters[0].default is fallback


def test_collect_independent_errors_and_preserve_build_exception() -> None:
    container = Container()
    container.register(Repository, alias=Port)
    container.register(Service)
    container.register(Handler)
    container.register(int, scope="request", from_context=True)

    @container.provider(scope="singleton")
    def invalid(value: int) -> str:
        raise AssertionError

    errors = container.check()
    assert errors == container.check()
    assert not container.ready
    assert {e.code for e in errors} == {"MISSING_DEPENDENCY", "INVALID_SCOPE"}
    assert len(errors) == 2
    missing = next(e for e in errors if e.code == "MISSING_DEPENDENCY")
    assert isinstance(missing, Diagnostic)
    assert missing.parameter == "db"
    assert missing.provider == f"{__name__}.Repository"
    assert missing.file
    assert missing.file.endswith("test_diagnostics.py")
    assert missing.line
    assert [s.rsplit(".", 1)[-1] for s in missing.path] == [
        "Handler",
        "Service",
        "Repository",
        "Database",
    ]
    scope = next(e for e in errors if e.code == "INVALID_SCOPE")
    assert (scope.scope, scope.required_scope) == ("singleton", "request")
    assert scope.to_dict()["schema_version"] == 1
    with pytest.raises(LookupError) as caught:
        container.build()
    assert getattr(caught.value, "diagnostic", None) == missing


def test_check_cycle_through_alias() -> None:
    container = Container()
    container.register(Service)

    @container.provider(scope="singleton", alias=Port)
    def repository(service: Service) -> Repository:
        raise AssertionError

    (error,) = container.check()
    assert error.code == "CYCLIC_DEPENDENCY"
    assert error.path[0] == error.path[-1] == f"{__name__}.Service"
    assert len(error.path) == 3


def test_check_does_not_change_live_registry() -> None:
    container = Container()

    @singleton(alias=Port)
    class Auto:
        def __init__(self, db: Database) -> None:
            raise AssertionError

    @container.provider(scope="singleton")
    def service(auto: Auto) -> str:
        raise AssertionError

    assert container.check()[0].code == "MISSING_DEPENDENCY"
    assert not container.is_registered(Auto)
    assert not container.is_registered(Port)
    container.register(Database)
    container.build()
    before = container.providers.copy()
    assert container.check() == ()
    assert container.ready
    assert container.providers == before


def test_sync_and_async_injection_points() -> None:
    container = make_graph()

    @container.provider(scope="singleton", override=True)
    async def database() -> Database:
        raise AssertionError

    @container.inject
    async def async_handler(service: Provide[Service]) -> None:
        raise AssertionError

    assert not container.check()
    (error,) = container.check(sync_entry_points=[Service])
    assert error.code == "ASYNC_DEPENDENCY"
    assert error.path == (
        f"{__name__}.Service",
        f"{__name__}.Repository",
        f"{__name__}.Database",
    )

    @container.inject
    def sync_handler(service: Provide[Service]) -> None:
        raise AssertionError

    assert container.check() == (error,)


def test_reference_diagnostics() -> None:
    container = Container()
    container.ref(Database)
    assert container.check()[0].code == "MISSING_DEPENDENCY"
    container.register(Database, scope="transient")
    assert container.check()[0].code == "TRANSIENT_REFERENCE"


def run_cli(
    container: Container,
    capsys: pytest.CaptureFixture[str],
    *args: str,
    status: int = 0,
) -> dict[str, Any]:
    with (
        patch("sys.argv", ["anydi", "app:container", *args, "--format", "json"]),
        patch("anydi._cli.import_container", return_value=container),
        patch.object(sys, "path", sys.path.copy()),
    ):
        if status:
            with pytest.raises(SystemExit) as exc:
                main()
            assert exc.value.code == status
        else:
            main()
    out, err = capsys.readouterr()
    assert not err
    data = json.loads(out)
    assert data["schema_version"] == 1
    assert data["ok"] is (status == 0)
    return data


def test_graph_queries(capsys: pytest.CaptureFixture[str]) -> None:
    c = make_graph()
    c.register(bytes, scope="request", from_context=True)
    c.build()
    with c.test_mode(), c.override(Port, "do-not-export"):
        explanation = run_cli(c, capsys, "--explain", "Port")
        assert "do-not-export" not in json.dumps(explanation)
        assert explanation["provider"]["instance_override"]
        other = Context().run(run_cli, c, capsys, "--explain", "Port")
        assert not other["provider"]["instance_override"]
        assert explanation["provider"]["kind"] == "class"
        assert explanation["alias"] == f"{__name__}.Port"
    assert explanation["id"] == f"{__name__}.Repository"
    deps = run_cli(c, capsys, "--dependencies", "Handler")
    assert deps["dependencies"]["direct"] == [f"{__name__}.Service"]
    assert deps["dependencies"]["transitive"] == [
        f"{__name__}.Database",
        f"{__name__}.Repository",
    ]
    users = run_cli(c, capsys, "--dependents", f"{__name__}.Database")
    assert users["dependents"]["direct"] == [f"{__name__}.Repository"]
    assert users["dependents"]["transitive"] == [
        f"{__name__}.Handler",
        f"{__name__}.Service",
    ]
    assert run_cli(c, capsys, "--unreachable", "--entry-point", "Handler")[
        "unreachable"
    ] == ["bytes"]
    assert not run_cli(
        c, capsys, "--unreachable", "--entry-point", "Handler", "--entry-point", "bytes"
    )["unreachable"]


def test_generic_queries_keep_snapshot_ids(capsys: pytest.CaptureFixture[str]) -> None:
    container = Container()
    container.register(
        tuple[Repository, ...], lambda: (), alias=Annotated[list[Port], "db.replica"]
    )
    (record,) = run_cli(container, capsys, "--snapshot")["providers"]
    assert record["id"] == f"tuple[{__name__}.Repository, ellipsis]"
    assert record["aliases"] == [f"Annotated[list[{__name__}.Port], 'db.replica']"]
    for query in (
        record["id"],
        "tuple[Repository, ...]",
        f"tuple[{__name__}.Repository, ...]",
        "Annotated[list[Port], 'db.replica']",
    ):
        assert run_cli(container, capsys, "--explain", query)["id"] == record["id"]


def test_open_alias_cli_uses_concrete_provider(
    capsys: pytest.CaptureFixture[str],
) -> None:
    T = TypeVar("T")

    class Store(Generic[T]): ...

    class SQLStore(Store[T]): ...

    class Consumer:
        def __init__(self, store: Store[Database]) -> None:
            self.store = store

    c = Container()
    c.register(SQLStore, alias=Store)
    c.register(Consumer)
    result = run_cli(c, capsys, "--explain", "Store[Database]")
    assert result["id"] == run_cli(c, capsys, "--explain", "SQLStore[Database]")["id"]
    assert result["alias"] in result["provider"]["aliases"]
    assert result["dependents"]["direct"] == [
        f"{Consumer.__module__}.{Consumer.__qualname__}"
    ]
    assert SQLStore[Database] not in c.providers
    assert Store[Database] not in c.aliases


def test_snapshot_is_stable_and_omits_values(
    capsys: pytest.CaptureFixture[str],
) -> None:
    def graph() -> Container:
        c = make_graph()
        c.register(bytes, scope="request", from_context=True)

        @c.provider(scope="singleton")
        def event() -> Iterator[None]:
            yield

        @c.provider(scope="singleton")
        def named(secret: str = "not-for-output") -> Annotated[int, "primary"]:
            raise AssertionError

        return c

    data = run_cli(graph(), capsys, "--snapshot")
    assert data == run_cli(graph(), capsys, "--snapshot")
    assert "not-for-output" not in json.dumps(data)
    providers = {p["id"]: p for p in data["providers"]}
    assert list(providers) == sorted(providers)
    assert providers["bytes"]["from_context"]
    assert providers["Annotated[int, 'primary']"]["factory"].endswith(".named")
    assert (
        providers[f"{__name__}.Service"]["parameters"][0]["alias"] == f"{__name__}.Port"
    )


def test_cli_sync_check(capsys: pytest.CaptureFixture[str]) -> None:
    c = make_graph()

    @c.provider(scope="singleton", override=True)
    async def database() -> Database:
        raise AssertionError

    assert not run_cli(c, capsys, "--check")["diagnostics"]
    result = run_cli(
        c, capsys, "--check", "--entry-point", "Handler", "--sync", status=1
    )
    assert result["diagnostics"][0]["code"] == "ASYNC_DEPENDENCY"


def test_ambiguous_names(capsys: pytest.CaptureFixture[str]) -> None:
    c = Container()
    for module in ("one", "two"):
        c.register(type("Client", (), {"__module__": module}))
    result = run_cli(c, capsys, "--explain", "Client", status=1)
    assert result["diagnostics"][0]["code"] == "AMBIGUOUS_PROVIDER"
    assert run_cli(c, capsys, "--explain", "one.Client")["id"] == "one.Client"
    assert (
        run_cli(c, capsys, "--explain", "Unknown", status=1)["diagnostics"][0]["code"]
        == "UNKNOWN_PROVIDER"
    )


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ("container.register(str, factory)", "MISSING_DEPENDENCY"),
        ("container.register(str, factory)\ncontainer.build()", "MISSING_DEPENDENCY"),
        ("raise RuntimeError('hidden')", "IMPORT_ERROR"),
        ("container.build()", None),
    ],
)
def test_cli_clean_json(tmp_path: Path, body: str, code: str | None) -> None:
    (tmp_path / "app.py").write_text(
        "from anydi import Container\nprint('hidden')\ncontainer = Container()\n"
        "def factory(value: int) -> str: raise RuntimeError('hidden')\n" + body + "\n"
    )
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "anydi._cli",
            "app:container",
            "--app-dir",
            str(tmp_path),
            "--check",
            "-o",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == (1 if code else 0)
    assert "hidden" not in result.stdout
    report = json.loads(result.stdout)
    assert report["ok"] is (code is None)
    if code:
        assert report["diagnostics"][0]["code"] == code


def test_text_error_and_json_contract(capsys: pytest.CaptureFixture[str]) -> None:
    c = Container()
    c.register(Repository)
    with (
        patch("sys.argv", ["anydi", "app:container", "--check"]),
        patch("anydi._cli.import_container", return_value=c),
        patch.object(sys, "path", sys.path.copy()),
        pytest.raises(SystemExit) as exc,
    ):
        main()
    assert exc.value.code == 1
    text = capsys.readouterr()
    assert not text.out
    assert "MISSING_DEPENDENCY" in text.err
    assert "test_diagnostics.py:" in text.err
    assert "parameter db" in text.err
    result = run_cli(c, capsys, "--check", status=1)
    assert set(result["diagnostics"][0]) >= {
        "schema_version",
        "code",
        "message",
        "path",
        "file",
        "line",
        "dependency",
        "provider",
        "scope",
        "parameter",
        "requires",
        "required_scope",
    }


def test_invalid_decorated_provider(capsys: pytest.CaptureFixture[str]) -> None:
    @singleton
    class Invalid:
        def __init__(self, value) -> None:
            raise AssertionError

    c = Container()

    @c.provider(scope="singleton")
    def factory(bad: Invalid) -> int:
        raise AssertionError

    assert c.check()[0].code == "INVALID_PROVIDER"
    assert (
        run_cli(c, capsys, "--check", status=1)["diagnostics"][0]["code"]
        == "INVALID_PROVIDER"
    )
    assert not c.ready


def test_scan_failure_is_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    c = Container()
    with patch.object(c, "scan", side_effect=RuntimeError("private scan details")):
        result = run_cli(c, capsys, "--check", "--scan", "myapp", status=1)
    assert "private scan details" not in json.dumps(result)
    assert result["diagnostics"][0]["code"] == "SCAN_ERROR"


def test_invalid_cli_usage(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("sys.argv", ["anydi", "app:container", "--check", "--sync"]),
        pytest.raises(SystemExit) as exc,
    ):
        main()
    assert exc.value.code == 2
    assert "--entry-point" in capsys.readouterr().err


def test_framework_parameter_is_checked_after_registration_changes() -> None:
    import inspect

    def endpoint(service: Provide[Service]) -> None:
        raise AssertionError

    container = make_graph()
    parameter = inspect.signature(endpoint).parameters["service"]
    container.validate_injected_parameter(parameter, call=endpoint)
    container.unregister(Handler)
    container.unregister(Service)
    (error,) = container.check()
    assert error.code == "MISSING_DEPENDENCY"
    assert error.dependency == f"{__name__}.Service"


def test_snapshot_disambiguates_identical_qualified_names(
    capsys: pytest.CaptureFixture[str],
) -> None:
    container = Container()
    for _ in range(2):
        container.register(type("Client", (), {"__module__": "myapp"}))
    snapshot = run_cli(container, capsys, "--snapshot")
    assert [p["id"] for p in snapshot["providers"]] == [
        "myapp.Client#1",
        "myapp.Client#2",
    ]
    assert (
        run_cli(container, capsys, "--explain", "myapp.Client#2")["id"]
        == "myapp.Client#2"
    )
    assert (
        run_cli(container, capsys, "--explain", "Client", status=1)["diagnostics"][0][
            "code"
        ]
        == "AMBIGUOUS_PROVIDER"
    )
