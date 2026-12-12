"""Offline CLI smoke tests."""

from typer.testing import CliRunner

from autopodcast.cli import app

runner = CliRunner()


def test_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "version" in result.output


def test_version() -> None:
    result = runner.invoke(app, ["version"])
    assert result.exit_code == 0
    assert "autopodcast 0.1.0" in result.output
