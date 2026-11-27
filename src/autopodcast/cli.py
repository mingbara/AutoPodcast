"""Entry point for the future podcast processing CLI."""

import typer

app = typer.Typer(no_args_is_help=True, help="Local-first podcast intelligence tools.")


@app.callback()
def callback() -> None:
    """Manage podcast processing tasks."""


@app.command()
def version() -> None:
    """Display the installed application version."""
    from importlib.metadata import version as package_version

    typer.echo(f"autopodcast {package_version('autopodcast')}")


def main() -> None:
    app()
