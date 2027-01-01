import asyncio
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Any, Generic, TypeVar, cast

import pytest

from anydi import Container, Provide, singleton
from anydi._graph import GraphIndex

T = TypeVar("T")
U = TypeVar("U")


class User: ...


class Order: ...


class Repository(Generic[T]):
    name = "base"


class SQLRepository(Repository[U]):
    name = "sql"


class UserRepository(Repository[User]):
    name = "user"


class Handler(Generic[T]):
    def __init__(self, repo: Repository[T]) -> None:
        self.repo = repo


class UserHandler(Handler[User]): ...


@pytest.mark.parametrize("build", [True, False])
async def test_late_concrete_alias_evicts_specialization(build: bool) -> None:
    c = Container()
    c.register(Repository, SQLRepository)
    c.register(UserHandler, scope="transient")
    ref = c.ref(Repository[User])
    assert ref.name == "sql"
    assert (await c.aresolve(UserHandler)).repo is c.resolve(Repository[User])
    orders = c.resolve(Repository[Order])
    c.register(UserRepository, alias=Repository[User])
    assert not c.check()
    if build:
        c.build()
    repo = c.resolve(UserRepository)
    assert c.resolve(Repository[User]) is repo
    assert await c.aresolve(Repository[User]) is repo
    assert c.resolve(UserHandler).repo is repo
    assert (await c.aresolve(UserHandler)).repo is repo
    assert c.resolve(Repository[Order]) is orders
    assert ref.name == "user"
    assert Repository[User] not in c.providers


@pytest.mark.parametrize("build", [True, False])
@pytest.mark.parametrize("alias_first", [True, False])
async def test_identity_across_paths(build: bool, alias_first: bool) -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(Handler)
    if build:
        c.build()
    assert c.has_provider_for(Repository[User])
    assert not c.is_registered(Repository[User])
    first = Repository[User] if alias_first else SQLRepository[User]
    repo = await c.aresolve(first)
    assert c.resolve(SQLRepository[User]) is repo
    assert c.resolve(Repository[User]) is repo
    assert c.is_registered(Repository[User])
    assert (await c.aresolve(Handler[User])).repo is repo
    assert c.resolve(Handler[Order]).repo is not repo
    assert c.resolve(Repository) is c.resolve(SQLRepository)
    assert c.get_aliases_for(SQLRepository[User]) == {Repository[User]}
    assert c.create(Repository[User]) is not repo
    assert c.is_resolved(Repository[User])
    c.release(Repository[User])
    assert not c.is_resolved(SQLRepository[User])
    assert await c.aresolve(Repository[User]) is not repo


def test_add_open_alias_to_warm_provider() -> None:
    c = Container()
    c.register(SQLRepository)
    users = c.resolve(SQLRepository[User])
    c.alias(Repository, SQLRepository)
    assert c.resolve(Repository[User]) is users
    assert c.resolve(Repository[Order]) is c.resolve(SQLRepository[Order])


@pytest.mark.parametrize("alias", [True, False])
@pytest.mark.parametrize("warm", [True, False])
def test_explicit_key_takes_priority(alias: bool, warm: bool) -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    if warm:
        c.resolve(Repository[User])
    if alias:
        c.register(UserRepository, alias=Repository[User])
    else:
        c.register(Repository[User], UserRepository)
    c.register(UserHandler)
    c.build()
    users = c.resolve(Repository[User])
    assert isinstance(users, UserRepository)
    assert c.resolve(UserHandler).repo is users
    assert c.resolve(SQLRepository[User]) is not users
    assert c.resolve(Repository[Order]) is c.resolve(SQLRepository[Order])
    assert Repository[User] not in c.get_aliases_for(SQLRepository[User])
    c.unregister(SQLRepository)
    assert c.resolve(Repository[User]) is users
    assert not c.has_provider_for(Repository[Order])


def test_provider_override_and_unregister() -> None:
    class Other(SQLRepository[T]): ...

    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(UserHandler, scope="transient")
    c.build()
    original = c.resolve(UserHandler).repo
    c.register(SQLRepository, Other, override=True)
    assert isinstance(c.resolve(UserHandler).repo, Other)
    assert c.resolve(Repository[User]) is not original
    c.register(Repository[User], UserRepository, override=True)
    assert isinstance(c.resolve(UserHandler).repo, UserRepository)
    assert isinstance(c.resolve(SQLRepository[User]), Other)
    assert isinstance(c.resolve(Repository[Order]), Other)
    c.unregister(Repository)
    assert not c.has_provider_for(Repository[Order])
    assert not c.has_provider_for(SQLRepository[Order])
    assert isinstance(c.resolve(Repository[User]), UserRepository)


async def test_override_before_specialization_is_task_local() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.build()
    barrier = asyncio.Barrier(2)

    async def worker(via_alias: bool) -> None:
        mock = SQLRepository[User]()
        with c.override(Repository[User] if via_alias else SQLRepository[User], mock):
            await barrier.wait()
            assert await c.aresolve(Repository[User]) is mock
            assert c.resolve(SQLRepository[User]) is mock
            assert c.resolve(Repository[Order]) is not mock
            await barrier.wait()

    with c.test_mode():
        await asyncio.gather(worker(True), worker(False))
        assert c.resolve(Repository[User]) is c.resolve(SQLRepository[User])


def test_graph_and_injection() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(UserHandler)
    ref = c.ref(Repository[Order])

    def load(repo: Provide[Repository[User]]) -> Repository[User]:
        return repo

    c.inject(load)
    before = c.aliases.copy()
    assert not c.check()
    assert before == c.aliases
    assert SQLRepository[User] not in c.providers
    c.build()
    assert ref.name == "sql"
    assert c.run(load) is c.resolve(SQLRepository[User])
    graph = GraphIndex(c)
    assert graph.select("Repository[User]") == Repository[User]
    assert graph.related(SQLRepository[User], reverse=True)["direct"] == [
        graph.ids[UserHandler]
    ]
    assert (
        graph.describe(UserHandler)["parameters"][0]["alias"]
        == graph.aliases[Repository[User]]
    )
    assert graph.describe(SQLRepository[User])["aliases"] == [
        graph.aliases[Repository[User]]
    ]
    assert "Repository[User]" in c.graph()
    assert c.is_registered(Repository[Order])


def test_template_without_bare_provider() -> None:
    class Backend(Generic[U]):
        def __init__(self, item: U) -> None:
            self.item = item

    c = Container()
    c.register(Backend, alias=Repository)
    c.register(UserHandler)
    assert c.is_registered(Repository)
    assert not c.has_provider_for(Repository)
    (diagnostic,) = c.check()
    assert diagnostic.code == "MISSING_DEPENDENCY"
    assert diagnostic.requires is not None
    assert diagnostic.requires.endswith(".User")
    assert "Backend[" in diagnostic.path[-2]
    c.register(User)
    c.build()
    assert c.resolve(UserHandler).repo is c.resolve(Backend[User])
    assert c.resolve(Backend[User]).item is c.resolve(User)
    assert not c.check()
    c.unregister(Repository)
    assert not c.is_registered(Repository)


async def test_generic_resource_multiple_aliases() -> None:
    class Read(Generic[U]): ...

    c = Container()
    closed = []

    @c.provider(scope="request", alias=[Repository, Read])
    async def sql() -> AsyncIterator[SQLRepository[T]]:
        item = SQLRepository[T]()
        try:
            yield item
        finally:
            closed.append(item)

    assert c.check(sync_entry_points=[Repository[User]])[0].code == "ASYNC_DEPENDENCY"
    c.build()
    async with c.arequest_context():
        item = await c.aresolve(Repository[User])
        assert await c.aresolve(Read[User]) is item
        assert await c.aresolve(SQLRepository[User]) is item
    assert closed == [item]


def test_generic_alias_scope_validation() -> None:
    c = Container()
    c.register(SQLRepository, scope="request", alias=Repository)
    c.register(UserHandler)
    assert c.check()[0].code == "INVALID_SCOPE"
    with pytest.raises(ValueError, match="scope"):
        c.build()

    t = Container()
    t.register(SQLRepository, scope="transient", alias=Repository)
    with pytest.raises(TypeError, match="transient"):
        t.ref(Repository[User])


def test_generic_alias_cycle() -> None:
    class Recursive(Generic[T]):
        def __init__(self, repo: Repository[T]) -> None:
            self.repo = repo

    c = Container()
    c.register(Recursive, alias=Repository)
    (diagnostic,) = c.check(sync_entry_points=[Repository[User]])
    assert diagnostic.code == "CYCLIC_DEPENDENCY"
    with pytest.raises(ValueError, match="Circular dependency"):
        c.resolve(Repository[User])


def test_alias_arity_and_duplicates() -> None:
    class Pair(Generic[T, U]): ...

    c = Container()
    c.register(SQLRepository, alias=Repository)
    with pytest.raises(ValueError, match="arity"):
        c.alias(Pair, SQLRepository)
    with pytest.raises(ValueError, match="already registered"):
        c.alias(Repository, SQLRepository)
    with pytest.raises(ValueError, match="same"):
        c.alias(SQLRepository, SQLRepository)
    assert not c.has_provider_for(Annotated[Repository[User], "private"])


def test_first_resolution_across_threads() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.build()
    barrier = threading.Barrier(8)

    def get(index: int) -> Repository[User]:
        barrier.wait(timeout=5)
        return c.resolve(Repository[User] if index % 2 else SQLRepository[User])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(get, range(8)))
    assert all(value is results[0] for value in results)


def test_inspection_does_not_evict_a_live_specialization() -> None:
    @singleton(alias=Repository[User])
    class Special(UserRepository): ...

    class Consumer:
        def __init__(self, value: Special) -> None:
            self.value = value

    c = Container()
    c.register(Repository, SQLRepository)
    original = c.resolve(Repository[User])
    c.register(Consumer)
    assert not c.check()
    assert c.resolve(Repository[User]) is original
    c.build()
    assert c.resolve(Repository[User]) is c.resolve(Special)


def test_invalid_decorated_template_has_concrete_diagnostic() -> None:
    @singleton
    class Invalid(Generic[T]):
        def __init__(self, repo) -> None:
            self.repo = repo

    c = Container()
    (diagnostic,) = c.check(sync_entry_points=[Invalid[User]])
    assert diagnostic.code == "INVALID_PROVIDER"
    assert diagnostic.dependency is not None
    assert "Invalid[" in diagnostic.dependency
    assert diagnostic.dependency.endswith(".User]")
    assert diagnostic.scope == "singleton"
    assert diagnostic.file is not None
    assert diagnostic.file.endswith("test_generic_aliases.py")


def test_unregister_explicit_provider_restores_open_alias() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(Repository[User], UserRepository)
    other = c.resolve(SQLRepository[User])
    c.unregister(Repository[User])
    c.register(UserHandler)
    c.build()
    assert c.resolve(UserHandler).repo is other
    assert c.aliases[Repository[User]] == SQLRepository[User]


@pytest.mark.parametrize("via_alias", [False, True])
@pytest.mark.parametrize("built", [False, True])
async def test_unregister_alias_target_restores_warm_specialization(
    via_alias: bool, built: bool
) -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    original = c.resolve(Repository[User])
    ref = c.ref(Repository[User])
    c.register(UserRepository, alias=Repository[User])
    c.register(UserHandler, scope="transient")
    if built:
        c.build()
    assert ref.name == "user"
    assert (await c.aresolve(UserHandler)).repo is c.resolve(UserRepository)

    c.unregister(Repository[User] if via_alias else UserRepository)

    assert not c.check()
    if built:
        c.rebuild()
    else:
        c.build()
    assert c.get_aliases_for(SQLRepository[User]) == {Repository[User]}
    assert c.resolve(Repository[User]) is original
    assert c.resolve(UserHandler).repo is original
    assert (await c.aresolve(UserHandler)).repo is original
    assert ref.name == "sql"


def test_unregister_restores_only_aliases_with_existing_targets() -> None:
    class Read(Generic[T]): ...

    class Primary: ...

    c = Container()
    c.register(SQLRepository, alias=[Repository, Read])
    c.register(UserRepository, alias=[Primary, Repository[User], Read[User]])
    original = c.resolve(SQLRepository[User])
    c.unregister(UserRepository)
    assert c.get_aliases_for(SQLRepository[User]) == {Repository[User], Read[User]}
    assert c.resolve(Read[User]) is original
    assert not c.is_registered(Primary)
    c.unregister(SQLRepository)
    assert not c.has_provider_for(Repository[User])
    assert not c.has_provider_for(Read[User])


def test_unregister_alias_target_keeps_cold_specialization_lazy() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(UserRepository, alias=Repository[User])
    c.unregister(UserRepository)
    assert Repository[User] not in c.aliases
    assert SQLRepository[User] not in c.providers
    c.register(UserHandler)
    c.build()
    assert c.resolve(UserHandler).repo is c.resolve(SQLRepository[User])


@pytest.mark.parametrize("built", [False, True])
async def test_resolve_consumer_first_after_unregister(built: bool) -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(UserHandler, scope="transient")
    if built:
        c.build()
    previous = c.resolve(UserHandler).repo
    c.unregister(Repository[User])
    current = (await c.aresolve(UserHandler)).repo
    assert current is not previous
    assert current is c.resolve(SQLRepository[User])
    assert current is c.resolve(Repository[User])
    c.unregister(SQLRepository[User])
    assert c.resolve(UserHandler).repo is not current


@pytest.mark.parametrize("warm", [False, True])
def test_unregister_alias_target_rechecks_consumer_scope(warm: bool) -> None:
    c = Container()
    c.register(SQLRepository, scope="request", alias=Repository)
    c.register(UserRepository, alias=Repository[User])
    c.register(UserHandler)
    c.build()
    with c.request_context():
        if warm:
            c.resolve(SQLRepository[User])
        c.unregister(UserRepository)
        assert c.check()[0].code == "INVALID_SCOPE"
        with pytest.raises(ValueError, match="scope"):
            c.resolve(UserHandler)
        assert not c.is_resolved(UserHandler)


def test_replacing_generated_provider_keeps_explicit_alias() -> None:
    class Primary: ...

    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.resolve(Repository[User])
    c.alias(Primary, SQLRepository[User])
    c.register(SQLRepository[User], UserRepository)
    c.build()
    assert c.resolve(Primary) is c.resolve(Repository[User])
    assert isinstance(c.resolve(Primary), UserRepository)


def test_warm_template_override_preserves_concrete_aliases() -> None:
    class Primary: ...

    class Replacement(SQLRepository[T]): ...

    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.resolve(Repository)
    c.resolve(Repository[User])
    c.alias(Primary, SQLRepository[User])
    c.build()
    c.register(SQLRepository, Replacement, override=True)
    assert isinstance(c.resolve(Repository), Replacement)
    assert isinstance(c.resolve(Primary), Replacement)
    assert c.resolve(Primary) is c.resolve(Repository[User])
    c.register(SQLRepository[User], SQLRepository, override=True)
    assert type(c.resolve(Primary)) is SQLRepository
    c.register(SQLRepository[User], Replacement, override=True)
    assert type(c.resolve(Repository[User])) is Replacement


def test_conflicting_open_registration_is_rejected() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    with pytest.raises(LookupError, match="already registered"):
        c.register(Repository)
    assert c.resolve(Repository[User]) is c.resolve(SQLRepository[User])


def test_override_explicit_closed_alias() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(UserRepository, alias=Repository[User])
    c.register(UserHandler, scope="transient")
    c.build()
    assert isinstance(c.resolve(UserHandler).repo, UserRepository)
    c.register(Repository[User], SQLRepository, override=True)
    assert isinstance(c.resolve(UserHandler).repo, SQLRepository)
    assert c.resolve(Repository[User]) is not c.resolve(UserRepository)
    assert c.resolve(Repository[Order]) is c.resolve(SQLRepository[Order])


def test_multi_parameter_alias_matches_by_position() -> None:
    class Pair(Generic[T, U]): ...

    class Store(Generic[U, T]): ...

    c = Container()
    c.register(Store[U, T], alias=Pair[T, U])
    assert c.is_registered(Pair[T, U])
    pair = c.resolve(Pair[User, Order])
    assert pair is c.resolve(Store[User, Order])
    assert pair is not c.resolve(Store[Order, User])
    c.unregister(Pair[T, U])
    assert not c.is_registered(Store)
    assert not c.has_provider_for(Pair[User, Order])


def test_override_explicit_specialization_revalidates_its_consumers() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    c.register(SQLRepository[User])
    c.register(UserHandler)
    c.build()
    with pytest.raises(ValueError, match="scope"):
        c.register(SQLRepository[User], scope="request", override=True)


def test_late_alias_indexes_explicit_and_generated_keys_separately() -> None:
    class Primary: ...

    class Read(Generic[T]): ...

    c = Container()
    c.register(SQLRepository[User], UserRepository, alias=Primary)
    c.register(SQLRepository)
    orders = c.resolve(SQLRepository[Order])
    c.alias(Repository, SQLRepository)
    c.alias(Read, SQLRepository)
    assert c.resolve(Repository[User]) is c.resolve(Primary)
    assert c.resolve(Read[Order]) is orders
    c.unregister(Repository)
    assert not c.has_provider_for(Read[Order])
    assert not c.has_provider_for(Repository[User])
    assert not c.is_registered(SQLRepository[Order])
    assert c.get_aliases_for(SQLRepository[User]) == {Primary}
    c.register(SQLRepository, alias=Read)
    assert c.resolve(Read[User]) is c.resolve(Primary)
    assert c.resolve(Read[Order]) is not orders
    assert not c.has_provider_for(Repository[Order])


def test_inspection_does_not_publish_keys_to_a_late_alias() -> None:
    c = Container()
    c.register(SQLRepository)
    c.resolve(SQLRepository[Order])
    assert not c.check(sync_entry_points=[SQLRepository[User]])
    c.alias(Repository, SQLRepository)
    assert Repository[User] not in c.aliases
    assert c.resolve(Repository[User]) is c.resolve(SQLRepository[User])


async def test_alias_keeps_requested_key_across_typing_cache_eviction() -> None:
    c = Container()
    c.register(SQLRepository, alias=Repository)
    key = Repository[User]
    # Exercise a working set larger than typing's subscription cache.
    for i in range(256):
        cast(Any, Repository)[type(f"Model{i}", (), {})]
    instance = await c.aresolve(key)
    assert c.resolve(key) is instance
    assert c.resolve(Repository[User]) is instance
    assert next(iter(c.get_aliases_for(SQLRepository[User]))) is key


def test_unregister_concrete_key_before_late_alias() -> None:
    c = Container()
    c.register(SQLRepository)
    c.register(SQLRepository[User], UserRepository)
    c.unregister(SQLRepository[User])
    c.alias(Repository, SQLRepository)
    assert Repository[User] not in c.aliases
    assert type(c.resolve(Repository[User])) is SQLRepository
