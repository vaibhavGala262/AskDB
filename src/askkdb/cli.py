"""Command line entry point."""

import typer
from rich.console import Console

from askkdb.config import DbRole, get_settings
from askkdb.db.seed import reset_database

app = typer.Typer(no_args_is_help=True, help="Ask a database questions in plain English.")
db_app = typer.Typer(no_args_is_help=True, help="Manage the demo database.")
app.add_typer(db_app, name="db")
console = Console()


@app.callback()
def main() -> None:
    """Keeps subcommand names explicit."""


@db_app.command("reset")
def db_reset() -> None:
    """Drop and rebuild the demo data."""
    counts = reset_database(get_settings().conninfo(DbRole.OWNER))
    for table, count in counts.items():
        console.print(f"{table:<15}{count:>7,}")
