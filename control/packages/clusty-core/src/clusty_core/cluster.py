import json
import os
import re
import shlex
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
    results: list[tuple[str, str]] = []
    ordered = [*reversed(config.compute_nodes), config.gateway_node, config.controller_node]

    for node in ordered:
        match states.get(node.name):
            case None:
                results.append((node.name, "not defined"))
            case "running":
                run_cmd(["virsh", "-c", config.libvirt.uri, "shutdown", node.name], check=False)
                results.append((node.name, "shutdown requested"))
            case state:
                results.append((node.name, state))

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
            results.append((node.name, "forced off"))
    return results


def cluster_destroy(ctx: ClusterContext) -> None:
    render_all(ctx)
    _run_ansible_playbook(ctx.paths, "destroy.yml")


def _gateway_stdout_or_none(
    ctx: ClusterContext,
    remote_cmd: str,
    *,
    timeout: int = 6,
) -> str | None:
    proc = ctx.gateway_ssh(remote_cmd, check=False, timeout=timeout)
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
    cmd = build_ssh_base_cmd(ctx.paths.ssh_key, ctx.config.cluster.admin_user, node.ip)
    if command:
        cmd.extend(command)
    os.execvp(cmd[0], cmd)


def slurm_sinfo(ctx: ClusterContext) -> str:
    return ctx.gateway_ssh("sinfo -o '%P|%a|%l|%D|%T|%C|%m|%N'").stdout.strip()


def slurm_squeue(ctx: ClusterContext, *, user: str | None = None) -> str:
    user_flag = f"-u {shlex.quote(user)}" if user else ""
    return ctx.gateway_ssh(f"squeue {user_flag} -o '%i|%P|%j|%u|%T|%M|%D|%C|%R'").stdout.strip()


def slurm_sacct(
    ctx: ClusterContext,
    *,
    job_id: str | None = None,
    hours: int = 24,
) -> str:
    selector = f"-j {shlex.quote(job_id)}" if job_id else f"--starttime=now-{max(1, hours)}hours"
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


def validate_sbatch_script(config: ClustyConfig, script_content: str) -> SbatchValidation:
    issues: list[str] = []
    warnings: list[str] = []
    directives: dict[str, str] = {}

    lines = script_content.splitlines()
    if not lines or not lines[0].startswith("#!"):
        issues.append("Missing shebang on line 1 (e.g. '#!/usr/bin/env bash').")

    for line in lines:
        if m := re.match(r"^#SBATCH\s+--([a-zA-Z0-9_-]+)(?:=|\s+)(.+)$", line.strip()):
            directives[m.group(1)] = m.group(2).strip()

    max_nodes = config.nodes.compute.count
    max_cpus_per_node = config.nodes.compute.vcpus
    max_mem_mb = int(config.nodes.compute.memory_mb * 0.85)

    if (req_nodes := _int_directive(directives, "nodes")) is not None and req_nodes > max_nodes:
        issues.append(f"Requested --nodes={req_nodes} exceeds cluster capacity ({max_nodes}).")

    if (
        req_tasks := _int_directive(directives, "ntasks-per-node")
    ) is not None and req_tasks > max_cpus_per_node:
        issues.append(
            f"Requested --ntasks-per-node={req_tasks} exceeds per-node vCPUs ({max_cpus_per_node})."
        )

    if (
        req_cpus := _int_directive(directives, "cpus-per-task")
    ) is not None and req_cpus > max_cpus_per_node:
        issues.append(
            f"Requested --cpus-per-task={req_cpus} exceeds per-node vCPUs ({max_cpus_per_node})."
        )

    if (
        (mem_spec := directives.get("mem")) is not None
        and (mb := _parse_mem_mb(mem_spec)) is not None
        and mb > max_mem_mb
    ):
        issues.append(f"Requested --mem={mem_spec} exceeds allocatable node RAM (~{max_mem_mb}M).")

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
    return ctx.gateway_ssh(f"sbatch --parsable {shlex.quote(remote_script_path)}").stdout.strip()


def diagnose_job(ctx: ClusterContext, job_id: str) -> JobDiagnosis:
    acct = slurm_sacct(ctx, job_id=job_id)
    scontrol_proc = ctx.gateway_ssh(f"scontrol show job {shlex.quote(job_id)}", check=False)
    stdout_path: str | None = None
    stderr_tail = ""
    if scontrol_proc.returncode == 0 and (m := re.search(r"StdOut=(\S+)", scontrol_proc.stdout)):
        stdout_path = m.group(1)
        tail_proc = ctx.gateway_ssh(
            f"tail -n 40 {shlex.quote(stdout_path)} 2>/dev/null || true",
            check=False,
        )
        stderr_tail = tail_proc.stdout.strip()
    return JobDiagnosis(
        job_id=job_id,
        sacct=acct,
        stdout_path=stdout_path,
        output_tail=stderr_tail,
    )
