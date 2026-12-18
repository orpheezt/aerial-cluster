import subprocess
from pathlib import Path
from typing import Any

import pytest

from clusty_core import config as config_mod
from clusty_core import verify
from clusty_core.config import (
    ClusterContext,
    ClustyConfig,
    ObservabilityMode,
    ObservabilitySettings,
    WorkspacePaths,
)
from clusty_core.runner import CommandError


def _cp(
    stdout: str = "", stderr: str = "", returncode: int = 0
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=["mock"],
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def _mock_healthy(
    monkeypatch: pytest.MonkeyPatch,
    *,
    kex: str = "mlkem768x25519-sha256",
    syslog_firewall: bool | None = True,
    overrides: dict[tuple[str, str], subprocess.CompletedProcess[str] | Exception] | None = None,
) -> None:
    cfg = ClustyConfig()
    gw = cfg.gateway_node.ip
    ctrl = cfg.controller_node.ip

    def fake_run_cmd(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[0] == "ssh"
        assert "-vv" in cmd
        assert "PreferredAuthentications=none" in cmd
        return _cp(
            stderr=f"debug1: kex: algorithm: {kex}\nPermission denied (publickey).\n",
            returncode=255,
        )

    defaults: dict[tuple[str, str], subprocess.CompletedProcess[str]] = {
        (gw, "sudo sshd -T"): _cp(
            "kexalgorithms mlkem768x25519-sha256\npasswordauthentication no\npermitrootlogin no\n"
        ),
        (gw, "openssl list -kem-algorithms"): _cp("  { MLKEM768 } @ default\n"),
        (
            gw,
            "cat /etc/ssl/openssl.cnf /etc/ssl/openssl.conf.d/*.cnf 2>/dev/null "
            "|| cat /etc/ssl/openssl.cnf",
        ): _cp("MinProtocol = TLSv1.3\nGroups = X25519MLKEM768:X25519\n"),
        (ctrl, "sudo stat -c '%a %U:%G %s' /etc/slurm/slurm.key"): _cp("600 slurm:slurm 32\n"),
        (gw, "scontrol ping"): _cp("Slurmctld(primary) at aerial-controller is UP\n"),
        (gw, "sinfo -h"): _cp("compute* up infinite 2 idle aerial-node[01-02]\n"),
        (ctrl, "curl -sf http://127.0.0.1:6817/metrics/nodes"): _cp(
            '# TYPE slurm_node_cpus gauge\nslurm_node_cpus{node="aerial-node01"} 4\n'
        ),
    }
    for node in cfg.node_specs:
        defaults[(node.ip, "sudo ufw status")] = _cp("Status: active\n")

    def fake_ssh_run(
        _ssh_key: Path,
        _admin_user: str,
        host_ip: str,
        remote_cmd: str,
        **_kwargs: Any,
    ) -> subprocess.CompletedProcess[str]:
        key = (host_ip, remote_cmd)
        if overrides and key in overrides:
            val = overrides[key]
            if isinstance(val, Exception):
                raise val
            return val
        return defaults[key]

    monkeypatch.setattr(verify, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(verify, "syslog_firewall_open", lambda _port: syslog_firewall)
    monkeypatch.setattr(config_mod, "ssh_run", fake_ssh_run)


@pytest.mark.parametrize("kex", ["mlkem768x25519-sha256", "sntrup761x25519-sha512@openssh.com"])
def test_verify_cluster_all_pass(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kex: str) -> None:
    _mock_healthy(monkeypatch, kex=kex)
    ctx = ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path))
    results = verify.verify_cluster(ctx)

    assert [r.name for r in results] == [
        "SSH PQC KEX",
        "OpenSSL PQC TLS",
        "Slurm Auth Key",
        "UFW Firewall",
        "Slurm & OpenMetrics",
        "Host Syslog Firewall",
    ]
    assert all(r.passed for r in results)
    assert kex in results[0].detail
    assert "libvirt zone allows 1515/tcp" in results[-1].detail


def test_verify_cluster_ssh_pqc_and_sshd_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ClustyConfig()
    _mock_healthy(
        monkeypatch,
        kex="curve25519-sha256",
        overrides={
            (cfg.gateway_node.ip, "sudo sshd -T"): _cp(
                "passwordauthentication yes\npermitrootlogin prohibit-password\n"
            ),
        },
    )
    results = verify.verify_cluster(ClusterContext(config=cfg, paths=WorkspacePaths(root=tmp_path)))
    by_name = {r.name: r for r in results}

    assert not by_name["SSH PQC KEX"].passed
    assert "non-PQC kex=curve25519-sha256" in by_name["SSH PQC KEX"].detail
    assert "passwordauthentication != no" in by_name["SSH PQC KEX"].detail
    assert "permitrootlogin != no" in by_name["SSH PQC KEX"].detail
    assert by_name["OpenSSL PQC TLS"].passed


def test_verify_cluster_openssl_slurm_key_ufw_and_metrics_failures(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ClustyConfig()
    gw = cfg.gateway_node.ip
    ctrl = cfg.controller_node.ip
    node01 = cfg.compute_nodes[0]
    node02 = cfg.compute_nodes[1]

    _mock_healthy(
        monkeypatch,
        overrides={
            (gw, "openssl list -kem-algorithms"): _cp("none\n"),
            (
                gw,
                "cat /etc/ssl/openssl.cnf /etc/ssl/openssl.conf.d/*.cnf 2>/dev/null "
                "|| cat /etc/ssl/openssl.cnf",
            ): _cp("MinProtocol = TLSv1.2\n"),
            (ctrl, "sudo stat -c '%a %U:%G %s' /etc/slurm/slurm.key"): _cp("644 root:root 16\n"),
            (node01.ip, "sudo ufw status"): _cp("Status: inactive\n"),
            (node02.ip, "sudo ufw status"): CommandError(["ssh"], 255, "Connection refused"),
            (gw, "scontrol ping"): _cp("Slurmctld(primary) is DOWN\n"),
            (gw, "sinfo -h"): _cp(""),
            (ctrl, "curl -sf http://127.0.0.1:6817/metrics/nodes"): _cp("other_metric 1\n"),
        },
    )

    results = verify.verify_cluster(ClusterContext(config=cfg, paths=WorkspacePaths(root=tmp_path)))
    by_name = {r.name: r for r in results}

    assert by_name["SSH PQC KEX"].passed

    assert not by_name["OpenSSL PQC TLS"].passed
    assert "MLKEM" in by_name["OpenSSL PQC TLS"].detail
    assert "X25519MLKEM768" in by_name["OpenSSL PQC TLS"].detail
    assert "TLSv1.3" in by_name["OpenSSL PQC TLS"].detail

    assert not by_name["Slurm Auth Key"].passed
    assert "644 root:root 16" in by_name["Slurm Auth Key"].detail

    assert not by_name["UFW Firewall"].passed
    assert "node01" in by_name["UFW Firewall"].detail
    assert "node02" in by_name["UFW Firewall"].detail

    assert not by_name["Slurm & OpenMetrics"].passed
    assert "scontrol ping not UP" in by_name["Slurm & OpenMetrics"].detail
    assert "sinfo -h" in by_name["Slurm & OpenMetrics"].detail
    assert "slurm_node_cpus" in by_name["Slurm & OpenMetrics"].detail


def test_verify_cluster_handles_missing_ssh_key_and_command_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def raise_missing_ssh(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("Cluster SSH key not found")

    def raise_cmd_error(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise CommandError(["ssh"], 255, "unreachable")

    monkeypatch.setattr(verify, "run_cmd", raise_cmd_error)
    monkeypatch.setattr(config_mod, "ssh_run", raise_missing_ssh)

    ctx = ClusterContext(
        config=ClustyConfig(observability=ObservabilitySettings(mode=ObservabilityMode.DISABLED)),
        paths=WorkspacePaths(root=tmp_path),
    )
    results = verify.verify_cluster(ctx)
    assert len(results) == 5
    assert all(not r.passed for r in results)
    for res in results:
        assert "Cluster SSH key not found" in res.detail


@pytest.mark.parametrize(
    ("fw_state", "expected_passed", "expected_detail"),
    [
        (True, True, "libvirt zone allows 1515/tcp"),
        (False, False, "libvirt zone blocks 1515/tcp; run 'clusty obs up'"),
        (None, True, "firewalld not active"),
    ],
)
def test_verify_cluster_syslog_firewall_states(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fw_state: bool | None,
    expected_passed: bool,
    expected_detail: str,
) -> None:
    _mock_healthy(monkeypatch, syslog_firewall=fw_state)
    ctx = ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path))
    by_name = {r.name: r for r in verify.verify_cluster(ctx)}

    assert by_name["Host Syslog Firewall"].passed is expected_passed
    assert by_name["Host Syslog Firewall"].detail == expected_detail


def test_verify_cluster_skips_syslog_firewall_when_obs_disabled(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _mock_healthy(monkeypatch, syslog_firewall=False)
    cfg = ClustyConfig(observability=ObservabilitySettings(mode=ObservabilityMode.DISABLED))
    results = verify.verify_cluster(ClusterContext(config=cfg, paths=WorkspacePaths(root=tmp_path)))

    assert "Host Syslog Firewall" not in [r.name for r in results]
    assert all(r.passed for r in results)
