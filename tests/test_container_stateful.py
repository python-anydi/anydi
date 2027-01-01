"""Model a generic binding through registration, graph linking and cache changes."""

from typing import Generic, TypeVar

from hypothesis import settings, strategies as st
from hypothesis.stateful import (
    RuleBasedStateMachine,
    invariant,
    precondition,
    rule,
    run_state_machine_as_test,
)

from anydi import Container

T = TypeVar("T")


class Repository(Generic[T]):
    def __init__(self) -> None:
        self.token = object()


class Store(Repository[T]): ...


class Replica(Store[T]): ...


class Special(Repository[int]): ...


class Consumer:
    def __init__(self, repo: Repository[int]) -> None:
        self.repo = repo


class ContainerMachine(RuleBasedStateMachine):
    """The open alias shares Store[int] unless an explicit binding masks it."""

    def __init__(self) -> None:
        super().__init__()
        self.container = Container()
        self.container.register(Store, alias=Repository)
        self.container.register(Consumer, scope="transient")
        self.ref = self.container.ref(Repository[int])
        self.factory = Store
        self.explicit = False
        self.store: Repository[int] | None = None
        self.special: Repository[int] | None = None

    @precondition(lambda self: not self.explicit)
    @rule(alias=st.booleans())
    def register(self, alias: bool) -> None:
        if self.container.ready:
            self.container.register(Repository[int], Special, override=True)
        elif alias:
            self.container.register(Special, alias=Repository[int])
        else:
            self.container.register(Repository[int], Special)
        self.explicit = True

    @rule()
    def replace_template(self) -> None:
        self.factory = Replica if self.factory is Store else Store
        self.container.register(Store, self.factory, override=True)
        self.store = None

    @precondition(lambda self: self.container.is_registered(Repository[int]))
    @rule()
    def unregister(self) -> None:
        self.container.unregister(Repository[int])
        if self.explicit:
            self.explicit = False
            self.special = None
        else:
            self.store = None

    @precondition(lambda self: self.container.is_registered(Store[int]))
    @rule()
    def unregister_store(self) -> None:
        self.container.unregister(Store[int])
        self.store = None

    @rule()
    def link(self) -> None:
        if self.container.ready:
            self.container.rebuild()
        else:
            self.container.build()

    @rule()
    def reset(self) -> None:
        self.container.reset()
        self.store = self.special = None

    @precondition(lambda self: self.container.is_registered(Repository[int]))
    @rule()
    def release(self) -> None:
        self.container.release(Repository[int])
        if self.explicit:
            self.special = None
        else:
            self.store = None

    @rule()
    def resolve_store(self) -> None:
        instance = self.container.resolve(Store[int])
        assert type(instance) is self.factory
        if self.store is not None:
            assert instance is self.store
        self.store = instance

    @rule()
    def resolve_consumer(self) -> None:
        # Resolve the consumer first so a direct lookup cannot repair its edge.
        instance = self.container.resolve(Consumer).repo
        assert instance is self.container.resolve(Repository[int])
        assert instance.token is self.ref.token
        if self.explicit:
            assert isinstance(instance, Special)
            if self.special is not None:
                assert instance is self.special
            self.special = instance
        else:
            self.resolve_store()
            assert instance is self.store

    @rule(nested=st.booleans())
    def override(self, nested: bool) -> None:
        fake = Special()
        with self.container.test_mode(), self.container.override(Repository[int], fake):
            assert self.ref.token is fake.token
            assert self.container.resolve(Consumer).repo is fake
            if not self.explicit:
                assert self.container.resolve(Store[int]) is fake
            if nested:
                other = Special()
                with self.container.override(Repository[int], other):
                    assert self.container.resolve(Consumer).repo is other
                    assert self.ref.token is other.token
                assert self.ref.token is fake.token
        assert self.ref.token is not fake.token
        self.resolve_consumer()

    @invariant()
    def consistent(self) -> None:
        c = self.container
        aliases = c.aliases.copy()
        providers = c.providers.copy()
        assert not c.check()
        assert c.aliases == aliases
        assert c.providers == providers
        assert c.has_provider_for(Repository[int])
        assert c.has_provider_for(Store[int])
        if self.explicit:
            assert Repository[int] not in c.get_aliases_for(Store[int])
        elif c.is_registered(Store[int]):
            assert c.aliases[Repository[int]] == Store[int]
        assert c.is_resolved(Store[int]) == (self.store is not None)
        current = self.special if self.explicit else self.store
        assert c.is_resolved(Repository[int]) == (current is not None)
        if current is not None:
            assert self.ref.token is current.token
        for alias, key in aliases.items():
            assert key in providers
            assert alias in c.get_aliases_for(key)

    def teardown(self) -> None:
        self.container.close()


def test_container_state() -> None:
    run_state_machine_as_test(
        ContainerMachine,
        settings=settings(max_examples=80, stateful_step_count=25, deadline=None),
    )
