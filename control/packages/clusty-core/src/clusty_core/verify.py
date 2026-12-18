import re
import subprocess
from collections.abc import Callable
from dataclasses import dataclass

from clusty_core.config import ClusterContext, ObservabilityMode
from clusty_core.observability import syslog_firewall_open
from clusty_core.runner import CommandError, run_cmd

PQC_KEX_ALGORITHMS = (
    "mlkem768x25519-sha256",
    "sntrup761x25519-sha512@openssh.com",
)
EXPECTED_SLURM_KEY_STAT = "600 slurm:slurm 32"
_SSH_ERRORS = (CommandError, subprocess.TimeoutExpired)
_PROBE_ERRORS = (FileNotFoundError, *_SSH_ERRORS)


@dataclass(frozen=True, slots=True)
class CheckResult:
    name: str
    passed: bool
    detail: str


def _check_ssh_pqc_kex(ctx: ClusterContext) -> CheckResult:
    name = "SSH PQC KEX"
    issues: list[str] = []
    kex_alg: str | None = None

    try:
        ctx.paths.known_hosts.parent.mkdir(parents=True, exist_ok=True)
        probe = run_cmd(
            [
                "ssh",
                "-vv",
                "-o",
                "PreferredAuthentications=none",
                "-o",
                "BatchMode=yes",
                "-o",
                "StrictHostKeyChecking=accept-new",
                "-o",
                f"UserKnownHostsFile={ctx.paths.known_hosts}",
                "-o",
                "ConnectTimeout=5",
                f"{ctx.config.cluster.admin_user}@{ctx.config.gateway_node.ip}",
            ],
            capture=True,
            check=False,
            timeout=10,
        )
        combined = f"{probe.stdout}\n{probe.stderr}"
        if match := re.search(r"kex:\s+algorithm:\s+(\S+)", combined, re.IGNORECASE):
            kex_alg = match.group(1)
            if kex_alg not in PQC_KEX_ALGORITHMS:
                issues.append(f"non-PQC kex={kex_alg}")
        else:
            issues.append("no kex algorithm negotiated")
    except _PROBE_ERRORS as exc:
        issues.append(f"kex probe failed: {exc}")

    try:
        sshd_out = ctx.gateway_ssh("sudo sshd -T", timeout=10).stdout
        sshd_lines = {line.strip().lower() for line in sshd_out.splitlines()}
        if "passwordauthentication no" not in sshd_lines:
            issues.append("passwordauthentication != no")
        if "permitrootlogin no" not in sshd_lines:
            issues.append("permitrootlogin != no")
    except _PROBE_ERRORS as exc:
        issues.append(f"sshd -T failed: {exc}")

    if issues:
        return CheckResult(name=name, passed=False, detail="; ".join(issues))
    return CheckResult(
        name=name,
        passed=True,
        detail=f"kex={kex_alg}, passwordauthentication=no, permitrootlogin=no",
    )


def _check_openssl_pqc_tls(ctx: ClusterContext) -> CheckResult:
    name = "OpenSSL PQC TLS"
    try:
        kem_out = ctx.gateway_ssh("openssl list -kem-algorithms", timeout=10).stdout
        cnf_out = ctx.gateway_ssh(
            "cat /etc/ssl/openssl.cnf /etc/ssl/openssl.conf.d/*.cnf 2>/dev/null "
            "|| cat /etc/ssl/openssl.cnf",
            timeout=10,
        ).stdout
    except _PROBE_ERRORS as exc:
        return CheckResult(name=name, passed=False, detail=str(exc))

    active_cnf = "\n".join(
        line.split("#", 1)[0] for line in cnf_out.splitlines() if line.split("#", 1)[0].strip()
    )
    missing: list[str] = []
    if "MLKEM" not in kem_out:
        missing.append("MLKEM in openssl list -kem-algorithms")
    if "X25519MLKEM768" not in active_cnf:
        missing.append("X25519MLKEM768 in OpenSSL config")
    if "TLSv1.3" not in active_cnf:
        missing.append("TLSv1.3 in OpenSSL config")

    if missing:
        return CheckResult(name=name, passed=False, detail=f"missing {', '.join(missing)}")
    return CheckResult(
        name=name,
        passed=True,
        detail="MLKEM available; OpenSSL config enables X25519MLKEM768 + TLSv1.3",
    )


def _check_slurm_auth_key(ctx: ClusterContext) -> CheckResult:
    name = "Slurm Auth Key"
    try:
        stat_out = ctx.controller_ssh(
            "sudo stat -c '%a %U:%G %s' /etc/slurm/slurm.key",
            timeout=10,
        ).stdout.strip()
    except _PROBE_ERRORS as exc:
        return CheckResult(name=name, passed=False, detail=str(exc))

    if stat_out != EXPECTED_SLURM_KEY_STAT:
        return CheckResult(
            name=name,
            passed=False,
            detail=f"expected '{EXPECTED_SLURM_KEY_STAT}', got '{stat_out}'",
        )
    return CheckResult(name=name, passed=True, detail=f"/etc/slurm/slurm.key ({stat_out})")


def _check_ufw_firewall(ctx: ClusterContext) -> CheckResult:
    name = "UFW Firewall"
    failed: list[str] = []

    try:
        for node in ctx.config.node_specs:
            try:
                out = ctx.ssh(node.ip, "sudo ufw status", timeout=10).stdout
            except CommandError as exc:
                failed.append(f"{node.short_name} (rc={exc.returncode})")
                continue
            except subprocess.TimeoutExpired:
                failed.append(f"{node.short_name} (timeout)")
                continue

            if "Status: active" not in out:
                failed.append(node.short_name)
    except FileNotFoundError as exc:
        return CheckResult(name=name, passed=False, detail=str(exc))

    if failed:
        return CheckResult(name=name, passed=False, detail=f"failed on: {', '.join(failed)}")
    return CheckResult(
        name=name,
        passed=True,
        detail=f"active on all {len(ctx.config.node_specs)} nodes",
    )


def _check_slurm_openmetrics(ctx: ClusterContext) -> CheckResult:
    name = "Slurm & OpenMetrics"
    issues: list[str] = []
    checks: tuple[tuple[str, str, str, Callable[[str], bool], str], ...] = (
        (
            ctx.config.gateway_node.ip,
            "scontrol ping",
            "scontrol ping",
            lambda out: bool(re.search(r"\bUP\b", out)),
            "scontrol ping not UP",
        ),
        (
            ctx.config.gateway_node.ip,
            "sinfo -h",
            "sinfo -h",
            lambda out: bool(out.strip()),
            "sinfo -h returned empty output",
        ),
        (
            ctx.config.controller_node.ip,
            "curl -sf http://127.0.0.1:6817/metrics/nodes",
            "OpenMetrics scrape",
            lambda out: "slurm_node_cpus" in out,
            "OpenMetrics missing slurm_node_cpus",
        ),
    )

    try:
        for host_ip, remote_cmd, label, predicate, fail_msg in checks:
            try:
                out = ctx.ssh(host_ip, remote_cmd, timeout=10).stdout
                if not predicate(out):
                    issues.append(fail_msg)
            except _SSH_ERRORS as exc:
                issues.append(f"{label} failed: {exc}")
    except FileNotFoundError as exc:
        return CheckResult(name=name, passed=False, detail=str(exc))

    if issues:
        return CheckResult(name=name, passed=False, detail="; ".join(issues))
    return CheckResult(
        name=name,
        passed=True,
        detail="slurmctld UP, sinfo ok, OpenMetrics exporting slurm_node_cpus",
    )


def _check_syslog_firewall(ctx: ClusterContext) -> CheckResult:
    name = "Host Syslog Firewall"
    port = ctx.config.observability.syslog_port
    status = syslog_firewall_open(port)
    if status is None:
        return CheckResult(name, True, "firewalld not active")
    if status:
        return CheckResult(name, True, f"libvirt zone allows {port}/tcp")
    return CheckResult(name, False, f"libvirt zone blocks {port}/tcp; run 'clusty obs up'")


def verify_cluster(ctx: ClusterContext) -> list[CheckResult]:
    results = [
        _check_ssh_pqc_kex(ctx),
        _check_openssl_pqc_tls(ctx),
        _check_slurm_auth_key(ctx),
        _check_ufw_firewall(ctx),
        _check_slurm_openmetrics(ctx),
    ]
    if ctx.config.observability.mode is not ObservabilityMode.DISABLED:
        results.append(_check_syslog_firewall(ctx))
    return results
