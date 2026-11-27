.PHONY: check static test

check: static

check test:
	uv run --locked --offline pytest -m 'not live and not benchmark and not services'

static:
	uv run --locked --offline ruff format --check .
	uv run --locked --offline ruff check .
	uv run --locked --offline mypy
