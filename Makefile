.PHONY: help lint fmt test benchmark-frameworks benchmark-overhead benchmark-scaling benchmark-runtime benchmark-load benchmark-pressure benchmark-generics
.DEFAULT_GOAL := help

help:
	@fgrep -h "##" $(MAKEFILE_LIST) | fgrep -v fgrep | sort | awk 'BEGIN {FS = ":.*?## "}; {printf "\033[36m%-30s\033[0m %s\n", $$1, $$2}'

lint: ## Run code linters
	uv run --group benchmarks ty check
	uv run ruff format --check
	uv run ruff check

fmt: ## Run code formatters
	uv run ruff format
	uv run ruff check --fix

test:  ## Run unit tests
	uv run pytest -vv tests --cov=anydi
	uv run pytest -vv tests/ext/test_pytest_plugin.py --cov=anydi --cov-append -p anydi -p pytester

benchmark-frameworks: ## Compare resolution across Python DI frameworks
	uv run --locked --group benchmarks pytest benchmarks/frameworks.py \
		--benchmark-group-by=scenario --benchmark-sort=name --benchmark-warmup=on \
		--benchmark-min-time=0.0001 --benchmark-columns=median,iqr,rounds

benchmark-overhead: ## Measure overhead for AnyDI and four popular frameworks
	uv run --locked --group benchmarks python -m benchmarks.scaling --overhead

benchmark-scaling: ## Compare total construction times at six chain lengths
	uv run --locked --group benchmarks python -m benchmarks.scaling

benchmark-runtime: ## Measure startup, peak memory, resolution and FastAPI throughput
	uv run --locked --group benchmarks python -m benchmarks.runtime $(VERSIONS)

benchmark-load: ## Measure concurrent FastAPI latency and retained memory
	@uv run --locked --group benchmarks python -m benchmarks.load

benchmark-pressure: ## Measure lazy reference creation and resolver cache reuse
	@uv run --locked --group benchmarks python -m benchmarks.pressure $(VERSIONS)

benchmark-generics: ## Measure generic registration, specialization and memory
	@uv run --locked --group benchmarks python -m benchmarks.generics $(VERSIONS)
