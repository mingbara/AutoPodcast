"""Safety gates for tests that may contact external providers."""

import pytest


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        "--run-live", action="store_true", default=False, help="Enable live provider tests"
    )
    parser.addoption(
        "--cloud-consent",
        action="store_true",
        default=False,
        help="Confirm authorization to send the live test fixture to the provider",
    )


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--run-live") and config.getoption("--cloud-consent"):
        return
    skip_live = pytest.mark.skip(reason="live tests require --run-live and --cloud-consent")
    for item in items:
        if item.get_closest_marker("live"):
            item.add_marker(skip_live)
