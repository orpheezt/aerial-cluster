import os
import subprocess
from pathlib import Path


class CommandError(RuntimeError):
    def __init__(self, cmd: list[str], returncode: int, stderr: str) -> None:
        self.cmd = cmd
        self.returncode = returncode
        self.stderr = stderr
        super().__init__(f"Command failed (rc={returncode}): {' '.join(cmd)}\n{stderr}".strip())


def run_cmd(
    cmd: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    stdin_data: str | None = None,
    capture: bool = True,
    check: bool = True,
    timeout: int | None = None,
) -> subprocess.CompletedProcess[str]:
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=merged_env,
        input=stdin_data,
        capture_output=capture,
        text=True,
        timeout=timeout,
    )
    if check and proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise CommandError(cmd, proc.returncode, err)
    return proc


def build_ssh_base_cmd(
    ssh_key: Path,
    admin_user: str,
    host_ip: str,
    *,
    connect_timeout: int = 5,
) -> list[str]:
    if not ssh_key.is_file():
        msg = f"Cluster SSH key not found at {ssh_key}. Run 'clusty up' first."
        raise FileNotFoundError(msg)
    return [
        "ssh",
        "-i",
        str(ssh_key),
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        f"ConnectTimeout={connect_timeout}",
        "-o",
        "LogLevel=ERROR",
        f"{admin_user}@{host_ip}",
    ]


def ssh_run(
    ssh_key: Path,
    admin_user: str,
    host_ip: str,
    remote_cmd: str,
    *,
    stdin_data: str | None = None,
    check: bool = True,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    cmd = [*build_ssh_base_cmd(ssh_key, admin_user, host_ip), remote_cmd]
    return run_cmd(cmd, stdin_data=stdin_data, capture=True, check=check, timeout=timeout)


def virsh_readonly_states(uri: str) -> dict[str, str]:
    proc = run_cmd(
        ["virsh", "-c", uri, "--readonly", "list", "--all"],
        capture=True,
        check=False,
        timeout=10,
    )
    if proc.returncode != 0:
        return {}
    states: dict[str, str] = {}
    for line in proc.stdout.splitlines()[2:]:
        parts = line.split(None, 2)
        if len(parts) >= 3:
            states[parts[1].strip()] = parts[2].strip()
    return states
