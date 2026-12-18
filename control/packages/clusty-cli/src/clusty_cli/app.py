from typing import Annotated

import typer

from clusty_cli.display import (
    cli_errors,
    console,
    print_error,
    print_success,
    render_cluster_status,
    render_verify_results,
)
from clusty_cli.obs_cmd import obs_app
from clusty_cli.share_cmd import share_app
from clusty_cli.users_cmd import users_app
from clusty_core.cluster import (
    cluster_destroy,
    cluster_down,
    cluster_up,
    exec_ssh,
    get_cluster_status,
)
from clusty_core.config import McpMode, ObservabilityMode, default_config_toml, load_context
from clusty_core.observability import obs_status, obs_up
from clusty_core.render import render_all
from clusty_core.runner import CommandError
from clusty_core.verify import verify_cluster

app = typer.Typer(
    name="clusty",
    help=(
        "[bold cyan]aerial-cluster[/bold cyan] — Declarative research HPC cluster "
        "(Slurm 25.11 + Libvirt + NIST PQC + Observability)."
    ),
    no_args_is_help=True,
    rich_markup_mode="rich",
)

app.add_typer(obs_app, name="obs")
app.add_typer(users_app, name="users")
app.add_typer(share_app, name="share")


@app.command("init")
def cmd_init(
    force: Annotated[bool, typer.Option("--force", help="Overwrite existing clusty.toml")] = False,
) -> None:
    """Create a local `clusty.toml` from built-in defaults."""
    with cli_errors(OSError, ValueError):
        ctx = load_context()
        if ctx.paths.config_file.is_file() and not force:
            print_error(f"{ctx.paths.config_file} already exists. Pass --force to overwrite.")
            raise typer.Exit(1)
        ctx.paths.config_file.write_text(default_config_toml(), encoding="utf-8")
    print_success(
        f"Created {ctx.paths.config_file}. Edit it and run 'clusty render' or 'clusty up'."
    )


@app.command("render")
def cmd_render() -> None:
    """Validate `clusty.toml` and generate Ansible + observability files in `.state/generated/`."""
    with cli_errors(ValueError, OSError):
        result = render_all(load_context())
    print_success(f"Rendered inventory   -> {result.inventory_file}")
    print_success(f"Rendered vars        -> {result.vars_file}")
    print_success(f"Rendered Alloy conf  -> {result.alloy_config_file}")
    print_success(f"Rendered Podman YAML -> {result.pod_manifest_file}")


@app.command("up")
def cmd_up(
    provision_only: Annotated[
        bool, typer.Option("--provision-only", help="Only provision/start VMs via libvirt")
    ] = False,
    configure_only: Annotated[
        bool, typer.Option("--configure-only", help="Only run Ansible site.yml")
    ] = False,
    with_obs: Annotated[
        bool, typer.Option("--with-obs", help="Also start the standalone observability Podman pod")
    ] = False,
    tags: Annotated[
        str | None, typer.Option("--tags", help="Optional Ansible --tags filter")
    ] = None,
) -> None:
    """Provision VMs (if needed) and converge the HPC cluster."""
    if provision_only and configure_only:
        print_error("Cannot combine --provision-only and --configure-only.")
        raise typer.Exit(1)

    extra = ["--tags", tags] if tags else None
    with cli_errors(CommandError, RuntimeError, ValueError, OSError):
        ctx = load_context()
        cluster_up(
            ctx,
            provision=not configure_only,
            configure=not provision_only,
            ansible_args=extra,
        )
        if with_obs:
            if ctx.config.observability.mode is ObservabilityMode.STANDALONE:
                obs_up(ctx)
                print_success(
                    f"Observability pod started ({ctx.config.observability.grafana_root_url})."
                )
            else:
                console.print(
                    f"[yellow]Note:[/yellow] --with-obs skipped because observability.mode is "
                    f"'{ctx.config.observability.mode}'."
                )
    print_success("Cluster converged.")


@app.command("down")
def cmd_down(
    destroy: Annotated[
        bool,
        typer.Option(
            "--destroy",
            help="Destroy VMs, overlay disks, and virtual network (keeps base image)",
        ),
    ] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Skip confirmation prompt")] = False,
) -> None:
    """Gracefully shut down VMs, or tear down the cluster with `--destroy`."""
    with cli_errors(ValueError, OSError, CommandError):
        ctx = load_context()
        if destroy:
            if not yes and not typer.confirm(
                f"Destroy all VMs, overlay disks, and network for '{ctx.config.cluster.name}'?"
            ):
                console.print("Aborted.")
                return
            cluster_destroy(ctx)
            print_success("Cluster destroyed (cached base image preserved).")
            return

        results = cluster_down(ctx)
    for name, state in results:
        console.print(f"  [cyan]{name}[/cyan]: {state}")


@app.command("status")
def cmd_status() -> None:
    """Display VM states, Tailscale gateway, Slurm partitions/queue, and observability health."""
    with cli_errors(ValueError, OSError):
        ctx = load_context()
        render_cluster_status(get_cluster_status(ctx), obs_status(ctx.config))


@app.command("verify")
def cmd_verify() -> None:
    """Verify PQC SSH/TLS hardening, Slurm auth key, UFW firewalls, and OpenMetrics."""
    with cli_errors(ValueError, OSError):
        results = verify_cluster(load_context())
    render_verify_results(results)
    if not all(r.passed for r in results):
        raise typer.Exit(1)


@app.command("ssh")
def cmd_ssh(
    node: Annotated[
        str, typer.Argument(help="Node name (gateway, controller, node01, ...)")
    ] = "gateway",
    command: Annotated[list[str] | None, typer.Argument(help="Optional remote command")] = None,
) -> None:
    """Open an SSH session or run a command on a cluster node."""
    with cli_errors(KeyError, FileNotFoundError, ValueError, OSError):
        ctx = load_context()
        exec_ssh(ctx, node, command)


@app.command("mcp")
def cmd_mcp(
    mode: Annotated[
        McpMode,
        typer.Option("--mode", help="MCP toolset mode: admin (operator) or user (researcher)"),
    ] = McpMode.ADMIN,
) -> None:
    """Start the aerial-cluster MCP stdio server for AI agents."""
    from clusty_mcp.server import run_mcp_server

    run_mcp_server(mode=mode)
