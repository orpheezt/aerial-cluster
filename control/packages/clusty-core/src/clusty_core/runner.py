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
    known_hosts_file: Path | None = None,
    batch_mode: bool = False,
) -> list[str]:
    if not ssh_key.is_file():
        msg = f"Cluster SSH key not found at {ssh_key}. Run 'clusty up' first."
        raise FileNotFoundError(msg)
    if known_hosts_file is not None:
        known_hosts_file.parent.mkdir(parents=True, exist_ok=True)
        known_hosts_opt = str(known_hosts_file)
    else:
        known_hosts_opt = "/dev/null"
    cmd = [
        "ssh",
        "-i",
        str(ssh_key),
        "-o",
        "StrictHostKeyChecking=accept-new",
        "-o",
        f"UserKnownHostsFile={known_hosts_opt}",
        "-o",
        f"ConnectTimeout={connect_timeout}",
        "-o",
        "LogLevel=ERROR",
    ]
    if batch_mode:
        cmd.extend(["-o", "BatchMode=yes"])
    cmd.append(f"{admin_user}@{host_ip}")
    return cmd


def ssh_run(
    ssh_key: Path,
    admin_user: str,
    host_ip: str,
    remote_cmd: str,
    *,
    known_hosts_file: Path | None = None,
    stdin_data: str | None = None,
    check: bool = True,
    timeout: int = 30,
) -> subprocess.CompletedProcess[str]:
    cmd = [
        *build_ssh_base_cmd(
            ssh_key,
            admin_user,
            host_ip,
            known_hosts_file=known_hosts_file,
            batch_mode=True,
        ),
        remote_cmd,
    ]
    return run_cmd(cmd, stdin_data=stdin_data, capture=True, check=check, timeout=timeout)


def virsh_readonly_states(uri: str) -> dict[str, str]:
    try:
        proc = run_cmd(
            ["virsh", "-c", uri, "--readonly", "list", "--all"],
            capture=True,
            check=False,
            timeout=10,
        )
    except FileNotFoundError, subprocess.TimeoutExpired:
        return {}
    if proc.returncode != 0:
        return {}
    states: dict[str, str] = {}
    for line in proc.stdout.splitlines()[2:]:
        parts = line.split(None, 2)
        if len(parts) >= 3:
            states[parts[1].strip()] = parts[2].strip()
    return states
