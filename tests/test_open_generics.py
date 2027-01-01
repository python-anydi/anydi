import inspect
import threading
from collections.abc import AsyncIterator
from concurrent.futures import ThreadPoolExecutor
from typing import Annotated, Generic, TypeVar

import pytest

from anydi import Container, Provide, singleton
from anydi._graph import GraphIndex

T = TypeVar("T")
U = TypeVar("U")


class User: ...


class Order: ...


class Repository(Generic[T]): ...


class SQLRepository(Repository[U]): ...


class UserRepository(Repository[User]): ...


class Handler(Generic[T]):
    def __init__(self, repo: Repository[T]) -> None:
        self.repo = repo


class UserHandler(Handler[User]): ...


@pytest.mark.parametrize("build", [True, False])
async def test_open_class(build: bool) -> None:
    c = Container()
    c.register(Repository, SQLRepository)
    c.register(Handler)
    c.register(UserHandler)
    assert c.has_provider_for(Repository[User])
    assert not c.is_registered(Repository[User])
    if build:
        c.build()
    repo = c.resolve(UserHandler).repo
    assert isinstance(repo, SQLRepository)
    assert c.resolve(Repository[User]) is repo
    assert (await c.aresolve(Handler[User])).repo is repo
    assert (await c.acreate(Handler[User])).repo is repo
    assert c.create(Handler[User]) is not c.resolve(Handler[User])
    order_repo = c.resolve(Handler[Order]).repo
    assert order_repo is not repo
    assert isinstance(order_repo, SQLRepository)
    assert c.resolve(Repository) is not repo
    c.release(Repository[User])
    assert c.resolve(Repository[User]) is not repo
    assert c.resolve(Repository[Order]) is order_repo


def test_nested_renamed_and_multiple_parameters() -> None:
    class Base(Generic[T]):
        def __init__(self, items: Annotated[list[T], "db.replica"]) -> None:
            self.items = items

    class Batch(Base[tuple[U, ...]]): ...

    class Pair(Generic[T, U]):
        def __init__(self, left: Batch[T], right: Batch[U]) -> None:
            self.left = left
            self.right = right

    c = Container()
    c.register(Batch)
    c.register(Pair)
    c.register(Annotated[list[tuple[User, ...]], "db.replica"], lambda: [(User(),)])
    c.register(Annotated[list[tuple[Order, ...]], "db.replica"], lambda: [(Order(),)])
    c.build()
    pair = c.resolve(Pair[User, Order])
    assert isinstance(pair.left.items[0][0], User)
    assert isinstance(pair.right.items[0][0], Order)


@pytest.mark.parametrize("alias", [True, False])
def test_closed_registration_wins(alias: bool) -> None:
    c = Container()
    if alias:
        c.register(UserRepository, alias=Repository[User])
    c.register(Repository, SQLRepository)
    if not alias:
        c.register(Repository[User], UserRepository)
    c.register(UserHandler)
    c.build()
    assert isinstance(c.resolve(UserHandler).repo, UserRepository)
    assert isinstance(c.resolve(Repository[Order]), SQLRepository)
    c.unregister(Repository)
    assert isinstance(c.resolve(Repository[User]), UserRepository)
    with pytest.raises(LookupError):
        c.resolve(Repository[Order])


def test_override_template_and_closed_provider() -> None:
    class MemoryRepository(Repository[T]): ...

    c = Container()
    c.register(Repository, SQLRepository)
    c.register(UserHandler, scope="transient")
    c.build()
    assert isinstance(c.resolve(UserHandler).repo, SQLRepository)
    c.register(Repository, MemoryRepository, override=True)
    assert isinstance(c.resolve(UserHandler).repo, MemoryRepository)
    c.register(Repository[User], UserRepository, override=True)
    assert isinstance(c.resolve(UserHandler).repo, UserRepository)
    c.register(Repository, SQLRepository, override=True)
    assert isinstance(c.resolve(UserHandler).repo, UserRepository)
    assert isinstance(c.resolve(Repository[Order]), SQLRepository)


def test_ref_injection_and_overrides() -> None:
    c = Container()
    c.register(Repository, SQLRepository)
    c.register(Handler)
    ref = c.ref(Handler[User])

    @c.inject
    def load(repo: Provide[Repository[Order]]) -> Repository[Order]:
        return repo

    assert not c.check()
    assert not c.is_registered(Handler[User])
    c.build()
    assert c.is_registered(Repository[Order])
    with c.test_mode():
        user = c.resolve(Repository[User])
        orders = c.resolve(Repository[Order])
        mock = UserRepository()
        with c.override(Repository[User], mock):
            assert ref.repo is mock
            assert load() is orders  # ty: ignore[missing-argument]
        assert isinstance(ref.repo, SQLRepository)
        assert c.resolve(Repository[User]) is user


def test_inspection_and_diagnostics() -> None:
    c = Container()
    c.register(Handler)
    c.ref(Handler[User])
    (error,) = c.check()
    assert error.code == "MISSING_DEPENDENCY"
    assert error.requires is not None
    assert error.requires.endswith(".Repository[tests.test_open_generics.User]")
    assert Handler[User] not in c.providers
    c.register(Repository, SQLRepository)
    assert not c.check()
    c.build()
    index = GraphIndex(c)
    assert index.select("Handler[User]") == Handler[User]
    assert index.related(Handler[User], reverse=False)["direct"] == [
        index.ids[Repository[User]]
    ]
    assert "Repository[User]" in c.graph()
    assert Handler not in c.providers


def test_scope_and_lazy_validation() -> None:
    c = Container()
    c.register(Repository, scope="request")
    c.register(Handler)
    assert c.check(sync_entry_points=[Handler[User]])[0].code == "INVALID_SCOPE"
    c.build()
    for _ in range(2):
        with pytest.raises(ValueError, match="scope"):
            c.resolve(Handler[User])
    assert Handler[User] not in c.providers
    c.register(Handler, scope="transient", override=True)
    with pytest.raises(TypeError, match="transient"):
        c.ref(Handler[User])


async def test_generic_resource() -> None:
    c = Container()
    events = []
    c.register(Handler, scope="request")

    @c.provider(scope="request")
    async def repo() -> AsyncIterator[Repository[T]]:
        item = SQLRepository[T]()
        try:
            yield item
        finally:
            events.append(item)

    assert c.check(sync_entry_points=[Handler[User]])[0].code == "ASYNC_DEPENDENCY"
    assert not c.is_registered(Repository[User])
    c.build()
    async with c.arequest_context():
        first = (await c.aresolve(Handler[User])).repo
        assert first is await c.aresolve(Repository[User])
        second = await c.aresolve(Repository[Order])
        assert first is not second
    assert events == [second, first]
    async with c.arequest_context():
        assert await c.aresolve(Repository[User]) is not first


def test_decorated_and_generic_factory() -> None:
    @singleton
    class Cache(Generic[U]): ...

    c = Container()

    @c.provider(scope="singleton")
    def handler(repo: Repository[U], cache: Cache[U]) -> Handler[U]:
        assert isinstance(cache, Cache)
        return Handler(repo)

    c.register(Repository)
    c.ref(Handler[User])
    c.build()
    assert c.resolve(Handler[User]).repo is c.resolve(Repository[User])
    assert c.resolve(Cache[User]) is not c.resolve(Cache[Order])


def test_no_implicit_builtin_or_unregistered_specialization() -> None:
    c = Container()
    c.register(list, lambda: [])
    c.register(Repository, SQLRepository)
    assert not c.has_provider_for(Handler[User])
    assert not c.has_provider_for(list[User])
    assert not c.has_provider_for(Annotated[Repository[User], "primary"])
    assert not c.has_provider_for(Repository[T])


def test_recursive_generic() -> None:
    class Recursive(Generic[T]): ...

    c = Container()

    @c.provider(scope="singleton")
    def cycle(child: Recursive[T]) -> Recursive[T]:
        return child

    assert c.check(sync_entry_points=[Recursive[User]])[0].code == "CYCLIC_DEPENDENCY"
    c.build()
    with pytest.raises(ValueError, match="Circular dependency"):
        c.resolve(Recursive[User])


def test_expanding_generic_is_bounded() -> None:
    c = Container()

    @c.provider(scope="singleton")
    def expand(child: Repository[list[T]]) -> Repository[T]:
        return Repository()

    assert c.check(sync_entry_points=[Repository[User]])[0].code == "INVALID_PROVIDER"
    with pytest.raises(ValueError, match="expansion"):
        c.resolve(Repository[User])


def test_concurrent_first_specialization() -> None:
    c = Container()
    c.register(Handler)
    c.register(Repository, SQLRepository)
    c.build()
    barrier = threading.Barrier(8)

    def get(_: int) -> Handler[User]:
        barrier.wait(timeout=5)
        return c.resolve(Handler[User])

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(get, range(8)))
    assert all(item is results[0] for item in results)


def test_explicit_closed_constructor() -> None:
    c = Container()
    c.register(Handler[User])
    c.register(Repository[User], SQLRepository)
    c.build()
    assert c.resolve(Handler[User]).repo is c.resolve(Repository[User])
    assert not c.has_provider_for(Handler[Order])


def test_override_rechecks_parent_scope() -> None:
    c = Container()
    c.register(Repository, SQLRepository)
    c.register(UserHandler)
    c.build()
    with pytest.raises(ValueError, match="scope"):
        c.register(Repository, SQLRepository, scope="request", override=True)


def test_generic_arity_diagnostic() -> None:
    class Two(Generic[T, U]): ...

    c = Container()
    c.register(Repository, Two)
    assert c.check(sync_entry_points=[Repository[User]])[0].code == "INVALID_PROVIDER"
    with pytest.raises(TypeError, match="arity"):
        c.resolve(Repository[User])


def test_explicit_template() -> None:
    c = Container()
    c.register(Repository[T], SQLRepository)
    with pytest.raises(LookupError, match="already registered"):
        c.register(Repository)
    assert isinstance(c.resolve(Repository[User]), SQLRepository)
    c.unregister(Repository[T])
    assert not c.has_provider_for(Repository[User])


def test_reused_typevar_is_substituted_once() -> None:
    class Base(Generic[T]):
        def __init__(self, value: T) -> None:
            self.value = value

    class Batch(Base[list[T]]): ...

    c = Container()
    c.register(Batch)
    c.register(list[int], lambda: [1])
    c.register(list[str], lambda: ["hello"])
    c.register(Batch[str])
    c.build()
    assert c.resolve(Batch[int]).value == [1]
    assert c.resolve(Batch[str]).value == ["hello"]


def test_inspection_keeps_decorated_specializations_alive() -> None:
    @singleton
    class Cache(Generic[T]): ...

    class Consumer:
        def __init__(self, cache: Cache) -> None:
            self.cache = cache

    c = Container()
    users = c.resolve(Cache[User])
    c.register(Consumer)
    assert c.check() == ()
    assert not c.is_registered(Cache)
    assert c.resolve(Cache[User]) is users
    c.build()
    assert c.resolve(Cache[User]) is users


def test_empty_generic_preserves_inherited_signature_and_checks_arity() -> None:
    class Base(Generic[T]):
        __signature__ = inspect.Signature(
            [inspect.Parameter("item", inspect.Parameter.KEYWORD_ONLY, annotation=T)]
        )

    class Derived(Base[T]): ...

    class Pair(Generic[T, U]): ...

    c = Container()
    provider = c.register(Repository[User], Derived)
    assert provider.parameters[0].dependency_type is User
    with pytest.raises(TypeError, match="arity"):
        c.register(Repository[Order], Pair)
