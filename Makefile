.PHONY: check static test

check: static

check test:
	uv run --locked --offline pytest -m 'not live and not benchmark and not services and not dataset'

static:
	uv run --locked --offline ruff format --check .
	uv run --locked --offline ruff check .
	uv run --locked --offline mypy
	uv run --locked --offline pyright

.PHONY: test-data test-data-long test-data-verify test-data-status test-data-review test-data-clean
.PHONY: test-unit test-offline test-integration test-e2e

DATA_ARGS ?=
DATA_CLI = uv run --locked --offline podcast-ai test-data

test-data:
	uv run --locked --offline --extra test-data podcast-ai test-data $(DATA_ARGS)

test-data-long:
	$(DATA_CLI) --dataset cs-dialogue $(DATA_ARGS)

test-data-verify:
	$(DATA_CLI) --verify $(DATA_ARGS)

test-data-status:
	$(DATA_CLI) --status $(DATA_ARGS)

test-data-review:
	$(DATA_CLI) --review $(DATA_ARGS)

test-data-clean:
	$(DATA_CLI) --clean $(DATA_ARGS)

test-unit test-offline: test

test-integration:
	uv run --locked --offline pytest -m 'dataset and not benchmark and not live'

test-e2e:
	uv run --locked --offline --extra asr pytest -m 'dataset and benchmark and not live'

.PHONY: db-up db-down db-shell test-compose
db-up db-down db-shell test-compose:
	bash infrastructure/dev-db.sh $@
