import json
import os
import posixpath
import re
import shlex
import subprocess
import time
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel, ConfigDict

from clusty_core.config import ClusterContext, ClustyConfig, NodeSpec, WorkspacePaths
from clusty_core.render import render_all
from clusty_core.runner import build_ssh_base_cmd, run_cmd, virsh_readonly_states


class TailscaleStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    state: str
    dns_name: str
    ips: list[str]


class ClusterLimits(BaseModel):
    model_config = ConfigDict(frozen=True)

    compute_nodes: int
    vcpus_per_node: int
    allocatable_mem_mb_per_node: int


class SbatchValidation(BaseModel):
    model_config = ConfigDict(frozen=True)

    valid: bool
    directives: dict[str, str]
    issues: list[str]
    warnings: list[str]
    cluster_limits: ClusterLimits


class JobDiagnosis(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: str
    sacct: str
    stdout_path: str | None
    output_tail: str


@dataclass(frozen=True, slots=True)
class ClusterStatus:
    nodes: list[tuple[NodeSpec, str]]
    tailscale: TailscaleStatus | None
    sinfo: str | None
    squeue: str | None


def _run_ansible_playbook(
    paths: WorkspacePaths,
    playbook: str,
    extra_args: list[str] | None = None,
) -> None:
    cmd = [
        "ansible-playbook",
        "-i",
        str(paths.inventory_file),
        "-e",
        f"@{paths.vars_file}",
        str(paths.iac_dir / playbook),
        *(extra_args or []),
    ]
    run_cmd(
        cmd,
        cwd=paths.iac_dir,
        env={"ANSIBLE_CONFIG": str(paths.iac_dir / "ansible.cfg")},
        capture=False,
        check=True,
    )


def cluster_up(
    ctx: ClusterContext,
    *,
    provision: bool = True,
    configure: bool = True,
    ansible_args: list[str] | None = None,
) -> None:
    if provision and not ctx.config.cluster.base_image.strip():
        msg = "cluster.base_image must be set in clusty.toml before provisioning VMs."
        raise ValueError(msg)
    render_all(ctx)
    if provision:
        _run_ansible_playbook(ctx.paths, "provision.yml", ansible_args)
    if configure:
        _run_ansible_playbook(ctx.paths, "site.yml", ansible_args)


def cluster_down(
    ctx: ClusterContext,
    *,
    timeout_seconds: int = 45,
) -> list[tuple[str, str]]:
    config = ctx.config
    states = virsh_readonly_states(config.libvirt.uri)
    status_by_name: dict[str, str] = {}
    ordered = [*reversed(config.compute_nodes), config.gateway_node, config.controller_node]

    for node in ordered:
        match states.get(node.name):
            case None:
                status_by_name[node.name] = "not defined"
            case "running":
                run_cmd(["virsh", "-c", config.libvirt.uri, "shutdown", node.name], check=False)
                status_by_name[node.name] = "shutdown requested"
            case state:
                status_by_name[node.name] = state

    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        live = virsh_readonly_states(config.libvirt.uri)
        if not any(live.get(n.name) == "running" for n in ordered):
            break
        time.sleep(2)

    final_states = virsh_readonly_states(config.libvirt.uri)
    for node in ordered:
        if final_states.get(node.name) == "running":
            run_cmd(["virsh", "-c", config.libvirt.uri, "destroy", node.name], check=False)
            status_by_name[node.name] = "forced off"
    return [(node.name, status_by_name[node.name]) for node in ordered]


def cluster_destroy(ctx: ClusterContext) -> None:
    render_all(ctx)
    _run_ansible_playbook(ctx.paths, "destroy.yml")
    if ctx.paths.known_hosts.is_file():
        ctx.paths.known_hosts.unlink()


def _gateway_stdout_or_none(
    ctx: ClusterContext,
    remote_cmd: str,
    *,
    timeout: int = 6,
) -> str | None:
    try:
        proc = ctx.gateway_ssh(remote_cmd, check=False, timeout=timeout)
    except subprocess.TimeoutExpired, FileNotFoundError:
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def get_cluster_status(ctx: ClusterContext) -> ClusterStatus:
    config = ctx.config
    states = virsh_readonly_states(config.libvirt.uri)
    node_rows = [(node, states.get(node.name, "not defined")) for node in config.node_specs]

    ts_status: TailscaleStatus | None = None
    sinfo_out: str | None = None
    squeue_out: str | None = None

    if ctx.paths.ssh_key.is_file() and states.get(config.gateway_node.name) == "running":
        if ts_raw := _gateway_stdout_or_none(ctx, "tailscale status --json"):
            try:
                raw: dict[str, Any] = json.loads(ts_raw)
                self_node = raw.get("Self") or {}
                ts_status = TailscaleStatus(
                    state=str(raw.get("BackendState", "Unknown")),
                    dns_name=str(self_node.get("DNSName") or "-").rstrip("."),
                    ips=[str(ip) for ip in (self_node.get("TailscaleIPs") or [])],
                )
            except json.JSONDecodeError:
                ts_status = None

        sinfo_out = _gateway_stdout_or_none(ctx, "sinfo")
        squeue_out = _gateway_stdout_or_none(ctx, "squeue")

    return ClusterStatus(
        nodes=node_rows,
        tailscale=ts_status,
        sinfo=sinfo_out,
        squeue=squeue_out,
    )


def exec_ssh(
    ctx: ClusterContext,
    target: str,
    command: list[str] | None = None,
) -> None:
    node = ctx.config.resolve_node(target)
    cmd = build_ssh_base_cmd(
        ctx.paths.ssh_key,
        ctx.config.cluster.admin_user,
        node.ip,
        known_hosts_file=ctx.paths.known_hosts,
    )
    if command:
        cmd.extend(command)
    os.execvp(cmd[0], cmd)  # noqa: S606


_JOB_ID_RE = re.compile(r"^\d+(?:_\d+)?(?:\.[A-Za-z0-9_+]+)?$")
_SLURM_USER_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,31}$")
_ALLOWED_SCRIPT_PREFIXES = ("/shared/", "/home/")
_MAX_SACCT_HOURS = 24 * 365


def _validate_job_id(job_id: str) -> str:
    cleaned = job_id.strip()
    if not _JOB_ID_RE.fullmatch(cleaned):
        msg = f"Invalid Slurm job_id '{job_id}'. Expected numeric ID (e.g. '42' or '42_1')."
        raise ValueError(msg)
    return cleaned


def _validate_slurm_user(user: str) -> str:
    cleaned = user.strip()
    if not _SLURM_USER_RE.fullmatch(cleaned):
        msg = f"Invalid Slurm username filter '{user}'."
        raise ValueError(msg)
    return cleaned


def _validate_remote_script_path(remote_script_path: str) -> str:
    raw = remote_script_path.strip()
    if not raw or raw.startswith("-") or any(ch in raw for ch in ("\n", "\r", "\x00")):
        msg = f"Invalid remote script path '{remote_script_path}'."
        raise ValueError(msg)
    normalized = posixpath.normpath(raw)
    if not normalized.startswith(_ALLOWED_SCRIPT_PREFIXES) or normalized in ("/shared", "/home"):
        msg = (
            f"Remote script path '{remote_script_path}' must be an absolute path under "
            "/shared/ or /home/."
        )
        raise ValueError(msg)
    return normalized


def slurm_sinfo(ctx: ClusterContext) -> str:
    return ctx.gateway_ssh("sinfo -o '%P|%a|%l|%D|%T|%C|%m|%N'").stdout.strip()


def slurm_squeue(ctx: ClusterContext, *, user: str | None = None) -> str:
    user_flag = f"-u {shlex.quote(_validate_slurm_user(user))}" if user else ""
    return ctx.gateway_ssh(f"squeue {user_flag} -o '%i|%P|%j|%u|%T|%M|%D|%C|%R'").stdout.strip()


def slurm_sacct(
    ctx: ClusterContext,
    *,
    job_id: str | None = None,
    hours: int = 24,
) -> str:
    clamped_hours = min(max(1, hours), _MAX_SACCT_HOURS)
    selector = (
        f"-j {shlex.quote(_validate_job_id(job_id))}"
        if job_id
        else f"--starttime=now-{clamped_hours}hours"
    )
    cmd = (
        f"sacct {selector} -P --format="
        "JobID,JobName,User,Account,State,ExitCode,AllocCPUS,MaxRSS,Elapsed,NodeList"
    )
    return ctx.gateway_ssh(cmd).stdout.strip()


def list_lmod_modules(ctx: ClusterContext) -> str:
    return ctx.gateway_ssh("bash -lc 'module -t avail 2>&1'").stdout.strip()


def _parse_mem_mb(spec: str) -> int | None:
    mem_match = re.fullmatch(r"(\d+)([KMGT]?)", spec.strip().upper())
    if not mem_match:
        return None
    val = int(mem_match.group(1))
    match mem_match.group(2):
        case "" | "M":
            return val
        case "K":
            return val // 1024
        case "G":
            return val * 1024
        case "T":
            return val * 1024 * 1024
        case _:
            return None


def _int_directive(directives: dict[str, str], key: str) -> int | None:
    raw = directives.get(key)
    return int(raw) if raw is not None and raw.isdigit() else None


_SHORT_SBATCH_MAP = {
    "N": "nodes",
    "n": "ntasks",
    "c": "cpus-per-task",
    "t": "time",
    "o": "output",
    "p": "partition",
    "J": "job-name",
}


def _strip_sbatch_comment(value: str) -> str:
    return re.split(r"\s+#", value, maxsplit=1)[0].strip()


def validate_sbatch_script(config: ClustyConfig, script_content: str) -> SbatchValidation:
    issues: list[str] = []
    warnings: list[str] = []
    directives: dict[str, str] = {}

    lines = script_content.splitlines()
    if not lines or not lines[0].startswith("#!"):
        issues.append("Missing shebang on line 1 (e.g. '#!/usr/bin/env bash').")

    for line in lines:
        stripped = line.strip()
        if m := re.match(r"^#SBATCH\s+--([a-zA-Z0-9_-]+)(?:=|\s+)(.+)$", stripped):
            directives[m.group(1)] = _strip_sbatch_comment(m.group(2))
        elif (m := re.match(r"^#SBATCH\s+-([A-Za-z])(?:\s+|=)?(.+)$", stripped)) and (
            mapped := _SHORT_SBATCH_MAP.get(m.group(1))
        ):
            directives[mapped] = _strip_sbatch_comment(m.group(2))

    max_nodes = config.nodes.compute.count
    max_cpus_per_node = config.nodes.compute.vcpus
    max_mem_mb = config.nodes.compute.allocatable_memory_mb
    max_total_cpus = max_nodes * max_cpus_per_node

    if (req_nodes := _int_directive(directives, "nodes")) is not None and req_nodes > max_nodes:
        issues.append(f"Requested --nodes={req_nodes} exceeds cluster capacity ({max_nodes}).")

    req_tasks = _int_directive(directives, "ntasks-per-node")
    if req_tasks is not None and req_tasks > max_cpus_per_node:
        issues.append(
            f"Requested --ntasks-per-node={req_tasks} exceeds per-node vCPUs ({max_cpus_per_node})."
        )

    req_cpus = _int_directive(directives, "cpus-per-task")
    if req_cpus is not None and req_cpus > max_cpus_per_node:
        issues.append(
            f"Requested --cpus-per-task={req_cpus} exceeds per-node vCPUs ({max_cpus_per_node})."
        )

    if req_tasks is not None and req_cpus is not None and req_tasks * req_cpus > max_cpus_per_node:
        issues.append(
            f"Requested --ntasks-per-node={req_tasks} * --cpus-per-task={req_cpus} "
            f"({req_tasks * req_cpus}) exceeds per-node vCPUs ({max_cpus_per_node})."
        )

    if (req_total_tasks := _int_directive(directives, "ntasks")) is not None and req_total_tasks * (
        req_cpus or 1
    ) > max_total_cpus:
        issues.append(
            f"Requested --ntasks={req_total_tasks} (with cpus-per-task={req_cpus or 1}) "
            f"exceeds total cluster vCPUs ({max_total_cpus})."
        )

    if (mem_spec := directives.get("mem")) is not None:
        mb = _parse_mem_mb(mem_spec)
        if mb is None:
            issues.append(f"Invalid --mem='{mem_spec}'. Use Slurm units like 4G, 4096M, or 2048.")
        elif mb > max_mem_mb:
            issues.append(
                f"Requested --mem={mem_spec} exceeds allocatable node RAM (~{max_mem_mb}M)."
            )

    if (mem_per_cpu := directives.get("mem-per-cpu")) is not None:
        mb_per_cpu = _parse_mem_mb(mem_per_cpu)
        if mb_per_cpu is None:
            issues.append(
                f"Invalid --mem-per-cpu='{mem_per_cpu}'. Use Slurm units like 1G or 1024M."
            )
        else:
            cpus_on_node = (req_tasks or 1) * (req_cpus or 1)
            if mb_per_cpu * cpus_on_node > max_mem_mb:
                issues.append(
                    f"Requested --mem-per-cpu={mem_per_cpu} * {cpus_on_node} CPUs "
                    f"exceeds allocatable node RAM (~{max_mem_mb}M)."
                )

    if (
        partition := directives.get("partition")
    ) is not None and partition != config.slurm.partition:
        issues.append(
            f"Requested --partition={partition} does not match configured partition "
            f"'{config.slurm.partition}'."
        )

    if "time" not in directives:
        warnings.append("No --time limit specified; recommended for fair backfill scheduling.")
    if "output" not in directives:
        warnings.append("No --output log path specified; Slurm will default to slurm-%j.out.")
    if (
        "srun" in script_content
        and "--mpi=" not in script_content
        and "mpi" in script_content.lower()
    ):
        warnings.append(
            "MPI job detected without explicit '--mpi=pmix' (default is pmix, explicit is clearer)."
        )

    return SbatchValidation(
        valid=len(issues) == 0,
        directives=directives,
        issues=issues,
        warnings=warnings,
        cluster_limits=ClusterLimits(
            compute_nodes=max_nodes,
            vcpus_per_node=max_cpus_per_node,
            allocatable_mem_mb_per_node=max_mem_mb,
        ),
    )


def submit_sbatch(ctx: ClusterContext, remote_script_path: str) -> str:
    safe_path = _validate_remote_script_path(remote_script_path)
    quoted = shlex.quote(safe_path)
    return ctx.gateway_ssh(f"test -f {quoted} && sbatch --parsable -- {quoted}").stdout.strip()


def diagnose_job(ctx: ClusterContext, job_id: str) -> JobDiagnosis:
    safe_job_id = _validate_job_id(job_id)
    acct = slurm_sacct(ctx, job_id=safe_job_id)
    scontrol_proc = ctx.gateway_ssh(f"scontrol show job {shlex.quote(safe_job_id)}", check=False)
    stdout_path: str | None = None
    stderr_tail = ""
    if scontrol_proc.returncode == 0 and (m := re.search(r"StdOut=(\S+)", scontrol_proc.stdout)):
        candidate = m.group(1)
        if candidate.startswith(_ALLOWED_SCRIPT_PREFIXES) and not candidate.startswith("-"):
            stdout_path = candidate
            tail_proc = ctx.gateway_ssh(
                f"tail -n 40 -- {shlex.quote(stdout_path)} 2>/dev/null || true",
                check=False,
            )
            stderr_tail = tail_proc.stdout.strip()
    return JobDiagnosis(
        job_id=safe_job_id,
        sacct=acct,
        stdout_path=stdout_path,
        output_tail=stderr_tail,
    )
