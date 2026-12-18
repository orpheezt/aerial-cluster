import subprocess
from pathlib import Path
from typing import Any

import pytest

from clusty_core import cluster, grafana, observability, runner
from clusty_core.config import (
    ClusterContext,
    ClustyConfig,
    ObservabilityMode,
    ObservabilitySettings,
    WorkspacePaths,
)
from clusty_core.users import validate_account, validate_username


def test_observability_root_url_tracks_custom_port() -> None:
    obs = ObservabilitySettings(grafana_port=3099)
    assert obs.grafana_root_url == "http://127.0.0.1:3099"

    explicit = ObservabilitySettings(
        grafana_port=3099,
        grafana_root_url="https://grafana.example.ts.net",
    )
    assert explicit.grafana_root_url == "https://grafana.example.ts.net"


def test_build_ssh_base_cmd_known_hosts_and_batch_mode(tmp_path: Path) -> None:
    key = tmp_path / "id_ed25519"
    with pytest.raises(FileNotFoundError, match="Cluster SSH key not found"):
        runner.build_ssh_base_cmd(key, "hpc", "10.43.0.10")

    key.write_text("dummy", encoding="utf-8")
    kh = tmp_path / ".state" / "known_hosts"
    cmd = runner.build_ssh_base_cmd(key, "hpc", "10.43.0.10", known_hosts_file=kh, batch_mode=True)
    assert "StrictHostKeyChecking=accept-new" in cmd
    assert f"UserKnownHostsFile={kh}" in cmd
    assert "BatchMode=yes" in cmd


def test_virsh_readonly_states_handles_missing_binary_and_parses_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise_missing(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("virsh")

    monkeypatch.setattr(runner, "run_cmd", _raise_missing)
    assert runner.virsh_readonly_states("qemu:///system") == {}

    output = (
        " Id   Name                State\n"
        "------------------------------------\n"
        " 1    aerial-gateway      running\n"
        " -    aerial-node01       shut off\n"
    )
    monkeypatch.setattr(
        runner,
        "run_cmd",
        lambda *_a, **_kw: subprocess.CompletedProcess(["virsh"], 0, output, ""),
    )
    assert runner.virsh_readonly_states("qemu:///system") == {
        "aerial-gateway": "running",
        "aerial-node01": "shut off",
    }


def test_submit_sbatch_and_diagnose_job_reject_injection(tmp_path: Path) -> None:
    ctx = ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path))

    for bad_path in ("--wrap=id", "-J foo", "/etc/passwd", "/shared/../etc/passwd", "rel.sbatch"):
        with pytest.raises(ValueError, match="script path"):
            cluster.submit_sbatch(ctx, bad_path)

    for bad_job in ("--all", "123; id", "abc", "-j 1"):
        with pytest.raises(ValueError, match="Invalid Slurm job_id"):
            cluster.diagnose_job(ctx, bad_job)

    with pytest.raises(ValueError, match="Invalid Slurm username"):
        cluster.slurm_squeue(ctx, user="--all")


def test_validate_sbatch_script_short_flags_product_comments_and_invalid_mem() -> None:
    cfg = ClustyConfig()
    script = """#!/usr/bin/env bash
#SBATCH -N 4 # inline comment
#SBATCH --ntasks-per-node=2
#SBATCH -c 3
#SBATCH --mem=8GB
#SBATCH -p wrongpart
#SBATCH -t 00:10:00
#SBATCH -o out.log

echo hi
"""
    res = cluster.validate_sbatch_script(cfg, script)
    assert res.valid is False
    joined = "\n".join(res.issues)
    assert "--nodes=4" in joined
    assert "--ntasks-per-node=2 * --cpus-per-task=3" in joined
    assert "Invalid --mem='8GB'" in joined
    assert "--partition=wrongpart" in joined
    assert res.warnings == []


def test_grafana_dashboard_status_handles_404_and_raises_on_500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path))

    monkeypatch.setattr(grafana, "_grafana_request", lambda *_a, **_kw: (404, {}))
    state = grafana.dashboard_status(ctx)
    assert state.enabled is False
    assert state.share_url is None

    monkeypatch.setattr(
        grafana,
        "_grafana_request",
        lambda *_a, **_kw: (200, {"isEnabled": True, "accessToken": "tok123", "uid": "pub1"}),
    )
    enabled = grafana.dashboard_status(ctx)
    assert enabled.enabled is True
    assert enabled.share_url == "http://127.0.0.1:3010/public-dashboards/tok123"

    monkeypatch.setattr(
        grafana, "_grafana_request", lambda *_a, **_kw: (401, {"message": "Unauthorized"})
    )
    with pytest.raises(RuntimeError, match="HTTP 401"):
        grafana.dashboard_status(ctx)


def test_obs_logs_and_obs_down_validation(tmp_path: Path) -> None:
    cfg = ClustyConfig(observability=ObservabilitySettings(mode=ObservabilityMode.DISABLED))
    ctx = ClusterContext(config=cfg, paths=WorkspacePaths(root=tmp_path))

    assert observability.obs_down(ctx) is False
    with pytest.raises(ValueError, match="Unknown observability container"):
        observability.obs_logs(cfg, container="redis")
    with pytest.raises(ValueError, match="tail must be >= 1"):
        observability.obs_logs(cfg, container="alloy", tail=0)


def test_wait_for_http_ok_polls_until_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = iter([False, False, True])
    monkeypatch.setattr(observability, "_http_ok", lambda _url: next(attempts))
    monkeypatch.setattr(observability.time, "sleep", lambda _s: None)

    assert observability._wait_for_http_ok("http://127.0.0.1:3010/api/health", timeout=5.0) is True


def test_validate_account_and_custom_reserved_admin() -> None:
    assert validate_account("workshop") == "workshop"
    with pytest.raises(ValueError, match="Invalid Slurm account"):
        validate_account(".*")
    with pytest.raises(ValueError, match="reserved"):
        validate_username("clusteradm", extra_reserved=("clusteradm",))
