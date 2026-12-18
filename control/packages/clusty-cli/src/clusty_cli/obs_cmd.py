from typing import Annotated

import typer

from clusty_cli.display import cli_errors, console, print_success, render_obs_status
from clusty_core.config import load_context
from clusty_core.observability import obs_down, obs_logs, obs_status, obs_up
from clusty_core.runner import CommandError

obs_app = typer.Typer(
    help="Manage the standalone Podman observability pod (Alloy, Prometheus, Loki, Grafana).",
    no_args_is_help=True,
    rich_markup_mode="rich",
)


@obs_app.command("up")
def cmd_obs_up() -> None:
    """Start or recreate the standalone observability Podman pod."""
    with cli_errors(RuntimeError, CommandError, ValueError, OSError):
        ctx = load_context()
        obs_up(ctx)
    print_success(
        f"Observability pod started. Grafana: {ctx.config.observability.grafana_root_url}"
    )


@obs_app.command("down")
def cmd_obs_down() -> None:
    """Stop and remove the standalone observability Podman pod (preserves data)."""
    with cli_errors(ValueError, OSError, CommandError):
        ctx = load_context()
        stopped = obs_down(ctx)
    if stopped:
        print_success("Observability pod stopped.")
    else:
        console.print(
            f"[yellow]Note:[/yellow] No local pod to stop (observability.mode is "
            f"'{ctx.config.observability.mode}')."
        )


@obs_app.command("status")
def cmd_obs_status() -> None:
    """Show readiness of Prometheus, Loki, and Grafana."""
    with cli_errors(ValueError, OSError):
        render_obs_status(obs_status(load_context().config))


@obs_app.command("logs")
def cmd_obs_logs(
    container: Annotated[
        str, typer.Argument(help="Container name inside the pod (alloy, prometheus, loki, grafana)")
    ] = "alloy",
    tail: Annotated[int, typer.Option("--tail", "-n", help="Number of lines to display")] = 50,
) -> None:
    """Show recent logs from an observability container."""
    with cli_errors(ValueError, OSError, CommandError):
        output = obs_logs(load_context().config, container=container, tail=tail)
    console.print(output or "[dim](no logs)[/dim]")
