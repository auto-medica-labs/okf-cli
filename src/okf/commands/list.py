"""okf list command."""

import json as jsonlib
from datetime import date, datetime
from pathlib import Path

import typer
from rich.table import Table

from okf import api
from okf.core import console, err_console


def cmd_list(
    directory: str = typer.Argument(..., help="Directory of the OKF bundle"),
    current: bool = typer.Option(
        False, "--current", help="Show only concepts with status 'stable'"
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print full concept metadata as JSON"
    ),
) -> None:
    """List concepts with trust, freshness, and lifecycle metadata."""
    try:
        entries = api.list_details(
            directory,
            current_only=current,
            include_frontmatter=json_output,
        )
    except (ValueError, NotADirectoryError) as e:
        err_console.print(f"Error: {e}", style="red")
        raise typer.Exit(code=1)

    if not entries:
        err_console.print("No concepts found", style="yellow")
        raise typer.Exit(code=1)

    if json_output:
        try:
            output = jsonlib.dumps(
                entries,
                ensure_ascii=False,
                allow_nan=False,
                indent=2,
                default=lambda value: (
                    value.isoformat()
                    if isinstance(value, (date, datetime))
                    else str(value)
                ),
            )
        except (TypeError, ValueError) as exc:
            typer.echo(
                f"Error: cannot serialize concept metadata as JSON: {exc}", err=True
            )
            raise typer.Exit(code=1) from exc
        typer.echo(output)
        return

    table = Table(
        "ID",
        "Type",
        "Title",
        "Description",
        "Status",
        "Attestable",
        caption="Use the ID column with: okf read <bundle> <id>",
    )
    table.columns[0].no_wrap = True
    table.columns[-1].no_wrap = True

    for entry in entries:
        title = entry["title"] if entry["title"] else Path(entry["id"]).stem
        table.add_row(
            entry["id"],
            entry["type"],
            title,
            entry["description"],
            entry["status"],
            (
                "—"
                if entry.get("attestable") is None
                else "yes"
                if entry["attestable"]
                else "no"
            ),
        )

    console.print(table)
