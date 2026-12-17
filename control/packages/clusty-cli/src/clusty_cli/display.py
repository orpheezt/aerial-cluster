from collections.abc import Generator
from contextlib import contextmanager

import typer
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from clusty_core.cluster import ClusterStatus
from clusty_core.config import ObservabilityMode
from clusty_core.grafana import PublicDashboardState
from clusty_core.observability import ObsStatus
from clusty_core.users import ClusterUserRecord
from clusty_core.verify import CheckResult

console = Console()
err_console = Console(stderr=True)


def print_error(message: str) -> None:
    err_console.print(f"[bold red]Error:[/bold red] {message}")


def print_success(message: str) -> None:
    console.print(f"[bold green]✓[/bold green] {message}")


@contextmanager
def cli_errors(*exc_types: type[Exception]) -> Generator[None]:
    try:
        yield
    except typer.Exit:
        raise
    except exc_types as exc:
        print_error(str(exc))
        raise typer.Exit(1) from exc


def vm_state_color(state: str) -> str:
    match state:
        case "running":
            return "green"
        case s if "paused" in s:
            return "yellow"
        case _:
            return "dim"


def render_cluster_status(status: ClusterStatus, obs: ObsStatus) -> None:
    vm_table = Table(title="HPC Cluster VMs", show_lines=False)
    vm_table.add_column("Node", style="bold cyan")
    vm_table.add_column("Role")
    vm_table.add_column("IP")
    vm_table.add_column("vCPU / RAM", justify="right")
    vm_table.add_column("State")

    for node, state in status.nodes:
        color = vm_state_color(state)
        vm_table.add_row(
            node.name,
            node.role,
            node.ip,
            f"{node.vcpus} / {node.memory_mb // 1024} GiB",
            f"[{color}]{state}[/{color}]",
        )
    console.print(vm_table)

    if status.tailscale is not None:
        ts = status.tailscale
        ts_color = "green" if ts.state == "Running" else "yellow"
        ts_body = (
            f"State : [{ts_color}]{ts.state}[/{ts_color}]\n"
            f"DNS   : {ts.dns_name}\n"
            f"IPs   : {', '.join(ts.ips) if ts.ips else '-'}"
        )
        console.print(Panel(ts_body, title="Tailscale Gateway (PQC OpenSSH)", expand=False))

    if status.sinfo:
        console.print(Panel(status.sinfo, title="Slurm Partitions (sinfo)", expand=False))
    if status.squeue:
        console.print(Panel(status.squeue, title="Slurm Queue (squeue)", expand=False))

    render_obs_status(obs)


def render_obs_status(obs: ObsStatus) -> None:
    obs_table = Table(title=f"Observability ({obs.mode})", show_lines=False)
    obs_table.add_column("Component", style="bold")
    obs_table.add_column("Status")
    obs_table.add_column("Endpoint")

    def _badge(ready: bool) -> str:
        return "[green]ready[/green]" if ready else "[red]down[/red]"

    if obs.mode == ObservabilityMode.STANDALONE:
        pod_color = "green" if obs.pod_state.lower() == "running" else "yellow"
        obs_table.add_row("Podman Pod", f"[{pod_color}]{obs.pod_state}[/{pod_color}]", obs.pod_name)
    obs_table.add_row("Prometheus", _badge(obs.prometheus_ready), obs.prometheus_url)
    obs_table.add_row("Loki", _badge(obs.loki_ready), obs.loki_url)
    obs_table.add_row("Grafana", _badge(obs.grafana_ready), obs.grafana_url)
    console.print(obs_table)


def render_users_table(records: list[ClusterUserRecord]) -> None:
    if not records:
        console.print("[dim]No workshop/guest users configured (UID >= 2100).[/dim]")
        return

    table = Table(title="HPC Cluster Users", show_lines=False)
    table.add_column("User", style="bold cyan")
    table.add_column("UID", justify="right")
    table.add_column("Account")
    table.add_column("MaxTRES")
    table.add_column("MaxJobs", justify="right")
    table.add_column("Active Jobs", justify="right")

    for rec in records:
        table.add_row(
            rec.username,
            str(rec.uid),
            rec.account,
            rec.max_tres,
            rec.max_jobs,
            str(rec.active_jobs),
        )
    console.print(table)


def render_dashboard_state(state: PublicDashboardState) -> None:
    if state.enabled and state.share_url:
        body = (
            "[bold green]ENABLED[/bold green] (read-only)\n"
            f"Share URL : [cyan]{state.share_url}[/cyan]"
        )
    else:
        body = "[yellow]DISABLED[/yellow]"
    console.print(Panel(body, title="Grafana Public Dashboard (hpc-slurm)", expand=False))


def render_verify_results(results: list[CheckResult]) -> None:
    table = Table(title="Cluster Verification", show_lines=False)
    table.add_column("Check", style="bold cyan")
    table.add_column("Status")
    table.add_column("Detail")

    for res in results:
        status = "[green]PASS[/green]" if res.passed else "[red]FAIL[/red]"
        table.add_row(res.name, status, res.detail)
    console.print(table)
