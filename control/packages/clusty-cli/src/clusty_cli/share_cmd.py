from typing import Annotated

import typer

from clusty_cli.display import cli_errors, render_dashboard_state
from clusty_core.config import DashboardAction, load_context
from clusty_core.grafana import dashboard_disable, dashboard_enable, dashboard_status
from clusty_core.runner import CommandError

share_app = typer.Typer(
    help="Manage read-only Grafana Public Dashboard sharing.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)


@share_app.command("dashboard")
def cmd_dashboard(
    action: Annotated[
        DashboardAction,
        typer.Argument(help="Action: status, enable, or disable"),
    ] = DashboardAction.STATUS,
) -> None:
    """Check, enable, or disable the read-only Grafana Public Dashboard."""
    with cli_errors(FileNotFoundError, RuntimeError, CommandError, ValueError, OSError):
        ctx = load_context()
        match action:
            case DashboardAction.ENABLE:
                state = dashboard_enable(ctx)
            case DashboardAction.DISABLE:
                state = dashboard_disable(ctx)
            case DashboardAction.STATUS:
                state = dashboard_status(ctx)
    render_dashboard_state(state)
