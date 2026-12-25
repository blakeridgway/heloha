.PHONY: install run test lint

install:
	test -x .venv/bin/pip || python3 -m venv .venv
	.venv/bin/pip install -e '.[dev]'

run:
	.venv/bin/heloha

test:
	.venv/bin/pytest

lint:
	.venv/bin/ruff check .
	.venv/bin/ruff format --check .
