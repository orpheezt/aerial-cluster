import subprocess
from pathlib import Path
from typing import Any

import pytest

from clusty_core import observability
from clusty_core.cluster import ClusterLimits, _parse_mem_mb, validate_sbatch_script
from clusty_core.config import (
    ClustyConfig,
    ComputeNodesResources,
    NodesSettings,
    ObservabilityMode,
    ObservabilitySettings,
)
from clusty_core.users import (
    RESERVED_USERS,
    _delete_linux_user_script,
    _ensure_linux_user_script,
    format_slurm_mem,
    parse_keys_dir,
    resolve_pubkey,
    resolve_pubkeys,
    validate_username,
)

SAMPLE_ED25519 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleKeyDataForTesting123456 alice@laptop"
SAMPLE_RSA = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCExampleRsaKey bob@workstation"


@pytest.mark.parametrize("username", ["alice", "ws_01", "bio-lab2", "a1", "u" * 32])
def test_validate_username_valid(username: str) -> None:
    assert validate_username(username) == username


@pytest.mark.parametrize("reserved", sorted(RESERVED_USERS))
def test_validate_username_reserved_rejected(reserved: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        validate_username(reserved)


@pytest.mark.parametrize(
    "bad_username",
    ["", "a", "Alice", "1alice", "-alice", "alice.smith", "alice bob", "a" * 33],
)
def test_validate_username_invalid_pattern(bad_username: str) -> None:
    with pytest.raises(ValueError, match="Invalid username"):
        validate_username(bad_username)


def test_resolve_pubkey_inline_and_file(tmp_path: Path) -> None:
    assert resolve_pubkey(pubkey=f"  {SAMPLE_ED25519}  \n") == SAMPLE_ED25519
    assert resolve_pubkey(pubkey=SAMPLE_RSA) == SAMPLE_RSA
    assert resolve_pubkey(pubkey="ecdsa-sha2-nistp256 AAAAE2VjZHNh key@host").startswith(
        "ecdsa-sha2-nistp256 "
    )

    key_file = tmp_path / "alice.pub"
    key_file.write_text(f"# comment line\n\n{SAMPLE_ED25519}\n", encoding="utf-8")
    assert resolve_pubkey(pubkey_file=key_file) == SAMPLE_ED25519


def test_resolve_pubkey_errors(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Provide either pubkey or pubkey_file"):
        resolve_pubkey()

    with pytest.raises(FileNotFoundError, match="Public key file not found"):
        resolve_pubkey(pubkey_file=tmp_path / "missing.pub")

    with pytest.raises(ValueError, match="Invalid SSH public key"):
        resolve_pubkey(pubkey="not-an-ssh-key")

    with pytest.raises(ValueError, match="Invalid SSH public key"):
        resolve_pubkey(pubkey=f"{SAMPLE_ED25519}\n{SAMPLE_RSA}")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2G", "2G"),
        ("4096m", "4096M"),
        (" 512k ", "512K"),
        ("1t", "1T"),
        ("2048", "2048"),
    ],
)
def test_format_slurm_mem_valid(raw: str, expected: str) -> None:
    assert format_slurm_mem(raw) == expected


@pytest.mark.parametrize("bad_mem", ["", "4GB", "-2G", "2.5G", "abc", "8P"])
def test_format_slurm_mem_invalid(bad_mem: str) -> None:
    with pytest.raises(ValueError, match="Invalid memory specification"):
        format_slurm_mem(bad_mem)


def test_resolve_pubkeys_multi_and_comments(tmp_path: Path) -> None:
    key_file = tmp_path / "alice.pub"
    key_file.write_text(
        f"# Alice laptop\n\n{SAMPLE_ED25519}\n# Backup key\n{SAMPLE_RSA}\n",
        encoding="utf-8",
    )
    assert resolve_pubkeys(pubkey_file=key_file) == [SAMPLE_ED25519, SAMPLE_RSA]
    assert resolve_pubkeys(pubkey=f"{SAMPLE_ED25519}\n{SAMPLE_RSA}") == [
        SAMPLE_ED25519,
        SAMPLE_RSA,
    ]


def test_parse_keys_dir_valid(tmp_path: Path) -> None:
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    (keys_dir / "ws-alice.pub").write_text(
        f"# Alice keys\n\n{SAMPLE_ED25519}\n{SAMPLE_RSA}\n", encoding="utf-8"
    )
    (keys_dir / "bob_02.pub").write_text(f"{SAMPLE_RSA}\n", encoding="utf-8")
    (keys_dir / "README.txt").write_text("ignored\n", encoding="utf-8")

    entries = parse_keys_dir(keys_dir)
    assert entries == [
        ("bob_02", [SAMPLE_RSA]),
        ("ws-alice", [SAMPLE_ED25519, SAMPLE_RSA]),
    ]


def test_parse_keys_dir_empty(tmp_path: Path) -> None:
    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    assert parse_keys_dir(empty_dir) == []


def test_parse_keys_dir_errors(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="Keys directory not found"):
        parse_keys_dir(tmp_path / "missing")

    not_a_dir = tmp_path / "alice.pub"
    not_a_dir.write_text(f"{SAMPLE_ED25519}\n", encoding="utf-8")
    with pytest.raises(NotADirectoryError, match="Not a directory"):
        parse_keys_dir(not_a_dir)

    bad_user_dir = tmp_path / "bad_user"
    bad_user_dir.mkdir()
    (bad_user_dir / "root.pub").write_text(f"{SAMPLE_ED25519}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="reserved"):
        parse_keys_dir(bad_user_dir)

    bad_stem_dir = tmp_path / "bad_stem"
    bad_stem_dir.mkdir()
    (bad_stem_dir / "Alice.pub").write_text(f"{SAMPLE_ED25519}\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid username"):
        parse_keys_dir(bad_stem_dir)

    bad_key_dir = tmp_path / "bad_key"
    bad_key_dir.mkdir()
    (bad_key_dir / "alice.pub").write_text("invalid-key-value\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Invalid SSH public key"):
        parse_keys_dir(bad_key_dir)


def test_validate_sbatch_script_valid_no_warnings() -> None:
    cfg = ClustyConfig()
    script = """#!/usr/bin/env bash
#SBATCH --job-name=mpi-heat
#SBATCH --nodes=2
#SBATCH --ntasks-per-node=4
#SBATCH --cpus-per-task=1
#SBATCH --mem=6G
#SBATCH --time=00:15:00
#SBATCH --output=logs/%x-%j.out

srun --mpi=pmix ./mpi_heat
"""
    res = validate_sbatch_script(cfg, script)
    assert res.valid is True
    assert res.issues == []
    assert res.warnings == []
    assert res.directives["nodes"] == "2"
    assert res.directives["mem"] == "6G"
    assert res.cluster_limits == ClusterLimits(
        compute_nodes=2,
        vcpus_per_node=4,
        allocatable_mem_mb_per_node=int(8192 * 0.85),
    )


def test_validate_sbatch_script_exceeds_limits_and_missing_shebang() -> None:
    cfg = ClustyConfig(
        nodes=NodesSettings(compute=ComputeNodesResources(count=2, vcpus=4, memory_mb=8192))
    )
    script = """#SBATCH --nodes=4
#SBATCH --ntasks-per-node=8
#SBATCH --cpus-per-task=6
#SBATCH --mem=8G

srun ./mpi_solver
"""
    res = validate_sbatch_script(cfg, script)
    assert res.valid is False
    issues_joined = "\n".join(res.issues)
    assert "Missing shebang" in issues_joined
    assert "--nodes=4" in issues_joined
    assert "--ntasks-per-node=8" in issues_joined
    assert "--cpus-per-task=6" in issues_joined
    assert "--mem=8G" in issues_joined

    warnings_joined = "\n".join(res.warnings)
    assert "--time" in warnings_joined
    assert "--output" in warnings_joined
    assert "--mpi=pmix" in warnings_joined


@pytest.mark.parametrize(
    ("spec", "expected_mb"),
    [
        ("2048", 2048),
        ("2048M", 2048),
        ("2048m", 2048),
        ("2048K", 2),
        ("4G", 4096),
        ("1T", 1024 * 1024),
        ("invalid", None),
        ("4GB", None),
    ],
)
def test_parse_mem_mb_units(spec: str, expected_mb: int | None) -> None:
    assert _parse_mem_mb(spec) == expected_mb


def test_linux_user_script_helpers() -> None:
    ctrl = _ensure_linux_user_script("alice", 2100, create_home=True)
    node = _ensure_linux_user_script("alice", 2100, create_home=False)
    assert "useradd -m -u 2100 -g 2100" in ctrl
    assert "useradd -M -u 2100 -g 2100" in node

    keep_home = _delete_linux_user_script("alice", purge_home=False)
    purge = _delete_linux_user_script("alice", purge_home=True)
    assert "sudo userdel alice" in keep_home
    assert "sudo rm -rf" not in keep_home
    assert "sudo rm -rf /home/alice /shared/workspaces/alice" in purge


@pytest.mark.parametrize(
    ("mode", "expected_pod_state"),
    [
        (ObservabilityMode.STANDALONE, "Running"),
        (ObservabilityMode.EXTERNAL, "external"),
        (ObservabilityMode.DISABLED, "disabled"),
    ],
)
def test_obs_status_modes(
    monkeypatch: pytest.MonkeyPatch,
    mode: ObservabilityMode,
    expected_pod_state: str,
) -> None:
    def fake_run_cmd(*_args: Any, **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(
            args=["podman"], returncode=0, stdout="Running\n", stderr=""
        )

    monkeypatch.setattr(observability, "run_cmd", fake_run_cmd)
    monkeypatch.setattr(observability, "_http_ok", lambda _url: True)

    cfg = ClustyConfig(observability=ObservabilitySettings(mode=mode))
    status = observability.obs_status(cfg)
    assert status.mode is mode
    assert status.pod_state == expected_pod_state
    expected_ready = mode is not ObservabilityMode.DISABLED
    assert status.prometheus_ready is expected_ready
    assert status.loki_ready is expected_ready
    assert status.grafana_ready is expected_ready
