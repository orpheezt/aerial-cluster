from pathlib import Path
from typing import Annotated

import typer

from clusty_cli.display import cli_errors, print_error, print_success, render_users_table
from clusty_core.config import load_context
from clusty_core.runner import CommandError
from clusty_core.users import (
    add_user,
    list_users,
    parse_keys_dir,
    remove_user,
    resolve_pubkeys,
)

users_app = typer.Typer(
    help="Manage non-admin HPC cluster users, Slurm MaxTRES quotas, and workshops.",
    no_args_is_help=True,
    rich_markup_mode="rich",
)

_USER_ERRORS = (ValueError, FileNotFoundError, NotADirectoryError, CommandError, OSError)


@users_app.command("add")
def cmd_add(
    username: Annotated[str, typer.Argument(help="Linux/Slurm username (e.g. alice)")],
    pubkey: Annotated[str | None, typer.Option(help="SSH public key string")] = None,
    pubkey_file: Annotated[Path | None, typer.Option(help="Path to user's .pub file")] = None,
    cpus: Annotated[int, typer.Option(help="Slurm MaxTRES CPU cap")] = 4,
    mem: Annotated[str, typer.Option(help="Slurm MaxTRES memory cap (e.g. 4G)")] = "4G",
    max_jobs: Annotated[int, typer.Option(help="Slurm MaxJobs cap")] = 4,
    account: Annotated[str, typer.Option(help="Slurm accounting account")] = "workshop",
) -> None:
    """Add or update a non-sudo user across all VMs and Slurm."""
    with cli_errors(*_USER_ERRORS):
        ctx = load_context()
        keys = resolve_pubkeys(pubkey=pubkey, pubkey_file=pubkey_file)
        rec = add_user(
            ctx,
            username=username,
            pubkey=keys,
            cpus=cpus,
            mem=mem,
            max_jobs=max_jobs,
            account=account,
        )
    print_success(
        f"{rec.username} (uid={rec.uid}, account={rec.account}, "
        f"MaxTRES={rec.max_tres}, MaxJobs={rec.max_jobs})"
    )


@users_app.command("remove")
def cmd_remove(
    username: Annotated[str, typer.Argument(help="Username to remove")],
    purge_home: Annotated[
        bool, typer.Option("--purge-home", help="Delete /home/<user> and /shared/workspaces/<user>")
    ] = False,
) -> None:
    """Cancel active jobs and remove a user across all VMs and Slurm."""
    with cli_errors(*_USER_ERRORS):
        ctx = load_context()
        remove_user(ctx, username=username, purge_home=purge_home)
    suffix = " (home & workspace purged)" if purge_home else " (home preserved)"
    print_success(f"Removed {username}{suffix}")


@users_app.command("list")
def cmd_list() -> None:
    """List non-admin cluster users, Slurm quotas, and active jobs."""
    with cli_errors(FileNotFoundError, CommandError, ValueError, OSError):
        records = list_users(load_context())
    render_users_table(records)


@users_app.command("workshop-init")
def cmd_workshop_init(
    keys_dir: Annotated[Path, typer.Option("--keys-dir", help="Directory of <username>.pub files")],
    cpus: Annotated[int, typer.Option(help="Per-user Slurm CPU cap")] = 2,
    mem: Annotated[str, typer.Option(help="Per-user Slurm memory cap")] = "4G",
    max_jobs: Annotated[int, typer.Option(help="Per-user Slurm MaxJobs cap")] = 2,
    account: Annotated[str, typer.Option(help="Slurm account name")] = "workshop",
) -> None:
    """Batch-add workshop participants from a directory of <username>.pub files."""
    with cli_errors(*_USER_ERRORS):
        ctx = load_context()
        entries = parse_keys_dir(keys_dir)
        if not entries:
            print_error(f"No .pub files found in {keys_dir}.")
            raise typer.Exit(1)
        for uname, keys in entries:
            rec = add_user(
                ctx,
                username=uname,
                pubkey=keys,
                cpus=cpus,
                mem=mem,
                max_jobs=max_jobs,
                account=account,
            )
            print_success(f"{rec.username} (uid={rec.uid}, MaxTRES={rec.max_tres})")
    print_success(f"Provisioned {len(entries)} workshop user(s).")


@users_app.command("workshop-clean")
def cmd_workshop_clean(
    keys_dir: Annotated[
        Path | None,
        typer.Option(
            "--keys-dir", help="Directory of <username>.pub files used with workshop-init"
        ),
    ] = None,
    prefix: Annotated[
        str | None, typer.Option("--prefix", help="Username prefix to remove")
    ] = None,
    purge_home: Annotated[
        bool, typer.Option("--purge-home", help="Delete /home/<user> and /shared/workspaces/<user>")
    ] = False,
) -> None:
    """Batch-remove workshop users by keys directory or username prefix."""
    if bool(keys_dir) == bool(prefix):
        print_error("Specify exactly one of --keys-dir or --prefix.")
        raise typer.Exit(1)

    with cli_errors(*_USER_ERRORS):
        ctx = load_context()
        if keys_dir is not None:
            usernames = [u for u, _ in parse_keys_dir(keys_dir)]
        elif prefix is not None:
            usernames = [r.username for r in list_users(ctx) if r.username.startswith(prefix)]
        else:
            usernames = []

        if not usernames:
            print_success("No matching users found.")
            return

        for uname in usernames:
            remove_user(ctx, username=uname, purge_home=purge_home)
            print_success(f"Removed {uname}")
    print_success(f"Removed {len(usernames)} user(s).")
