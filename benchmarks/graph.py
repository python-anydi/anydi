"""Shared ten-level dependency graph for AnyDI and framework benchmarks."""


class Config:
    __slots__ = ("message",)

    def __init__(self) -> None:
        self.message = "hello world"


class Repository:
    def __init__(self, config: Config) -> None:
        self._config = config

    def read(self) -> str:
        return self._config.message


class Service:
    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def handle(self) -> str:
        return self._repository.read()


class UseCase:
    def __init__(self, service: Service) -> None:
        self._service = service

    def execute(self) -> str:
        return self._service.handle()


class Controller:
    def __init__(self, use_case: UseCase) -> None:
        self._use_case = use_case

    def run(self) -> str:
        return self._use_case.execute()


class Handler:
    def __init__(self, controller: Controller) -> None:
        self._controller = controller

    def handle(self) -> str:
        return self._controller.run()


class Middleware:
    def __init__(self, handler: Handler) -> None:
        self._handler = handler

    def process(self) -> str:
        return self._handler.handle()


class Gateway:
    def __init__(self, middleware: Middleware) -> None:
        self._middleware = middleware

    def execute(self) -> str:
        return self._middleware.process()


class Facade:
    def __init__(self, gateway: Gateway) -> None:
        self._gateway = gateway

    def run(self) -> str:
        return self._gateway.execute()


class Application:
    def __init__(self, facade: Facade) -> None:
        self._facade = facade

    def start(self) -> str:
        return self._facade.run()


GRAPH: tuple[type, ...] = (
    Config,
    Repository,
    Service,
    UseCase,
    Controller,
    Handler,
    Middleware,
    Gateway,
    Facade,
    Application,
)


def manual_application() -> Application:
    handler = Handler(Controller(UseCase(Service(Repository(Config())))))
    return Application(Facade(Gateway(Middleware(handler))))


def provider_tree(size: int) -> tuple[type, ...]:
    """Each service depends on its parent in a balanced binary tree."""

    def service(index: int, parent_type: type) -> type:
        def init(self, parent):
            self.parent = parent

        init.__annotations__ = {"parent": parent_type}
        return type(f"Service{index}", (), {"__init__": init})

    nodes: list[type] = [Config]
    for i in range(1, size):
        nodes.append(service(i, nodes[(i - 1) // 2]))
    return tuple(nodes)
