import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

from clusty_core.cluster import cluster_up
from clusty_core.config import (
    ClusterContext,
    ClusterSettings,
    ClustyConfig,
    ComputeNodesResources,
    GatewayAccessSettings,
    LibvirtSettings,
    NodesSettings,
    ObservabilitySettings,
    WorkspacePaths,
)
from clusty_core.render import ensure_grafana_password, render_all

REPO_ROOT = Path(__file__).resolve().parents[4]
IAC_DIR = REPO_ROOT / "iac"


def _prepare_tmp_repo(tmp_path: Path) -> WorkspacePaths:
    (tmp_path / "iac").mkdir(parents=True, exist_ok=True)
    obs_dst = tmp_path / "observability"
    obs_dst.mkdir(parents=True, exist_ok=True)
    for tpl_name in ("alloy.conf.j2", "pod.yaml.j2"):
        shutil.copyfile(REPO_ROOT / "observability" / tpl_name, obs_dst / tpl_name)
    return WorkspacePaths(root=tmp_path)


def test_render_all_defaults(tmp_path: Path) -> None:
    paths = _prepare_tmp_repo(tmp_path)
    config = ClustyConfig()

    result = render_all(ClusterContext(config=config, paths=paths))
    assert result.inventory_file == paths.inventory_file
    assert result.vars_file == paths.vars_file
    assert result.alloy_config_file == paths.alloy_config_file
    assert result.pod_manifest_file == paths.pod_manifest_file

    inv = yaml.safe_load(result.inventory_file.read_text(encoding="utf-8"))
    cluster_group = inv["all"]["children"]["cluster"]
    assert cluster_group["vars"]["ansible_user"] == "hpc"
    assert cluster_group["vars"]["ansible_ssh_private_key_file"] == str(paths.ssh_key)
    assert cluster_group["vars"]["ansible_become"] is True

    children = cluster_group["children"]
    assert children["gateway"]["vars"] == {"pqc_ssh_allow_tcp_forwarding": True}
    assert children["gateway"]["hosts"] == {"aerial-gateway": {"ansible_host": "10.43.0.10"}}
    assert children["controller"]["hosts"] == {"aerial-controller": {"ansible_host": "10.43.0.11"}}
    assert children["compute"]["hosts"] == {
        "aerial-node01": {
            "ansible_host": "10.43.0.21",
            "slurm_cpus": 4,
            "slurm_memory_mb": 8192,
        },
        "aerial-node02": {
            "ansible_host": "10.43.0.22",
            "slurm_cpus": 4,
            "slurm_memory_mb": 8192,
        },
    }

    vars_data = yaml.safe_load(result.vars_file.read_text(encoding="utf-8"))
    assert vars_data["cluster_name"] == "aerial"
    assert vars_data["cluster_domain"] == "aerial.internal"
    assert vars_data["cluster_admin_user"] == "hpc"
    assert vars_data["cluster_admin_uid"] == 2000
    assert vars_data["cluster_cidr"] == "10.43.0.0/24"
    assert vars_data["cluster_management_ip"] == "10.43.0.1"
    assert vars_data["slurm_partition_name"] == "compute"
    assert vars_data["slurm_db_name"] == "slurm_acct_db"
    assert vars_data["slurm_db_user"] == "slurm"
    assert vars_data["observability_syslog_enabled"] is True
    assert vars_data["observability_syslog_port"] == 1515
    assert vars_data["tailscale_hostname"] == "aerial-gateway"
    assert vars_data["tailscale_tags"] == ["tag:homelab"]
    assert vars_data["libvirt_cluster_base_image_src"] == ""
    assert vars_data["libvirt_cluster_network"]["cidr"] == "10.43.0.0/24"
    assert vars_data["libvirt_cluster_network"]["gateway"] == "10.43.0.1"
    assert [n["name"] for n in vars_data["libvirt_cluster_nodes"]] == [
        "aerial-gateway",
        "aerial-controller",
        "aerial-node01",
        "aerial-node02",
    ]
    assert not any(k.startswith("hpc_") for k in vars_data)

    alloy_text = result.alloy_config_file.read_text(encoding="utf-8")
    for ip, name in [
        ("10.43.0.10", "aerial-gateway"),
        ("10.43.0.11", "aerial-controller"),
        ("10.43.0.21", "aerial-node01"),
        ("10.43.0.22", "aerial-node02"),
    ]:
        assert f'"{ip}:9100"' in alloy_text
        assert f'"node" = "{name}"' in alloy_text
    assert '"10.43.0.11:6817"' in alloy_text
    assert 'address       = "0.0.0.0:1515"' in alloy_text
    assert 'cluster = "aerial"' in alloy_text

    pod = yaml.safe_load(result.pod_manifest_file.read_text(encoding="utf-8"))
    assert pod["kind"] == "Pod"
    assert pod["metadata"]["name"] == "aerial-obs"

    containers = {c["name"]: c for c in pod["spec"]["containers"]}
    assert set(containers) == {"prometheus", "loki", "alloy", "grafana"}
    assert containers["prometheus"]["ports"][0]["hostPort"] == 9091
    assert containers["loki"]["ports"][0]["hostPort"] == 3101
    assert [p["hostPort"] for p in containers["alloy"]["ports"]] == [12346, 1515]
    assert containers["alloy"]["ports"][1]["hostIP"] == "10.43.0.1"
    assert containers["grafana"]["ports"][0]["hostPort"] == 3010

    grafana_env = {item["name"]: item["value"] for item in containers["grafana"]["env"]}
    saved_password = paths.grafana_pass_file.read_text(encoding="utf-8").strip()
    assert len(saved_password) >= 16
    assert "GF_SECURITY_ADMIN_PASSWORD" not in grafana_env
    assert grafana_env["GF_SECURITY_ADMIN_PASSWORD__FILE"] == "/run/secrets/grafana_admin_password"
    assert grafana_env["GF_SERVER_ROOT_URL"] == "http://127.0.0.1:3010"
    assert grafana_env["GF_PUBLIC_DASHBOARDS_ENABLED"] == "true"

    assert stat.S_IMODE(paths.grafana_pass_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(paths.pod_manifest_file.stat().st_mode) == 0o600


def test_render_all_custom_topology_and_idempotent_password(tmp_path: Path) -> None:
    paths = _prepare_tmp_repo(tmp_path)
    config = ClustyConfig(
        cluster=ClusterSettings(name="vicuna", admin_user="clusteradm"),
        libvirt=LibvirtSettings(subnet="10.88.5.0/24"),
        nodes=NodesSettings(compute=ComputeNodesResources(count=3, vcpus=8, memory_mb=16384)),
        gateway_access=GatewayAccessSettings(
            hostname="vicuna-gw",
            tags=["tag:hpc", "tag:workshop"],
        ),
        observability=ObservabilitySettings(
            mode="standalone",
            grafana_port=3099,
            prometheus_port=9099,
            loki_port=3199,
            alloy_port=12399,
            syslog_port=1599,
            grafana_root_url="https://grafana.example.ts.net",
        ),
    )

    first_pw = ensure_grafana_password(paths)
    result = render_all(ClusterContext(config=config, paths=paths))
    second_pw = ensure_grafana_password(paths)
    assert first_pw == second_pw

    inv = yaml.safe_load(result.inventory_file.read_text(encoding="utf-8"))
    compute_hosts = inv["all"]["children"]["cluster"]["children"]["compute"]["hosts"]
    assert compute_hosts == {
        "vicuna-node01": {
            "ansible_host": "10.88.5.21",
            "slurm_cpus": 8,
            "slurm_memory_mb": 16384,
        },
        "vicuna-node02": {
            "ansible_host": "10.88.5.22",
            "slurm_cpus": 8,
            "slurm_memory_mb": 16384,
        },
        "vicuna-node03": {
            "ansible_host": "10.88.5.23",
            "slurm_cpus": 8,
            "slurm_memory_mb": 16384,
        },
    }

    vars_data = yaml.safe_load(result.vars_file.read_text(encoding="utf-8"))
    assert vars_data["tailscale_hostname"] == "vicuna-gw"
    assert vars_data["tailscale_tags"] == ["tag:hpc", "tag:workshop"]
    assert vars_data["observability_syslog_port"] == 1599
    assert vars_data["cluster_cidr"] == "10.88.5.0/24"
    assert vars_data["cluster_management_ip"] == "10.88.5.1"

    alloy_text = result.alloy_config_file.read_text(encoding="utf-8")
    assert '"10.88.5.23:9100"' in alloy_text
    assert '"10.88.5.11:6817"' in alloy_text
    assert 'address       = "0.0.0.0:1599"' in alloy_text

    pod = yaml.safe_load(result.pod_manifest_file.read_text(encoding="utf-8"))
    assert pod["metadata"]["name"] == "vicuna-obs"
    containers = {c["name"]: c for c in pod["spec"]["containers"]}
    assert containers["prometheus"]["ports"][0]["hostPort"] == 9099
    assert containers["loki"]["ports"][0]["hostPort"] == 3199
    assert [p["hostPort"] for p in containers["alloy"]["ports"]] == [12399, 1599]
    assert containers["alloy"]["ports"][1]["hostIP"] == "10.88.5.1"
    assert containers["grafana"]["ports"][0]["hostPort"] == 3099
    grafana_env = {item["name"]: item["value"] for item in containers["grafana"]["env"]}
    assert grafana_env["GF_SERVER_ROOT_URL"] == "https://grafana.example.ts.net"
    assert grafana_env["GF_SECURITY_ADMIN_PASSWORD__FILE"] == "/run/secrets/grafana_admin_password"


def test_render_all_disabled_observability_sets_syslog_flag(tmp_path: Path) -> None:
    paths = _prepare_tmp_repo(tmp_path)
    config = ClustyConfig(
        observability=ObservabilitySettings(mode="disabled"),
    )

    result = render_all(ClusterContext(config=config, paths=paths))
    vars_data = yaml.safe_load(result.vars_file.read_text(encoding="utf-8"))
    assert vars_data["observability_syslog_enabled"] is False


def test_cluster_up_requires_base_image_for_provision(tmp_path: Path) -> None:
    paths = _prepare_tmp_repo(tmp_path)
    ctx = ClusterContext(config=ClustyConfig(), paths=paths)
    with pytest.raises(ValueError, match=r"cluster\.base_image must be set"):
        cluster_up(ctx, provision=True, configure=False)


@pytest.mark.skipif(
    shutil.which("ansible-playbook") is None, reason="ansible-playbook not installed"
)
def test_ansible_playbooks_syntax_check_all_modes(tmp_path: Path) -> None:
    env = {**os.environ, "ANSIBLE_CONFIG": str(IAC_DIR / "ansible.cfg")}

    # 1. Standalone default inventory in iac/ (zero clusty artifacts)
    for playbook in ("provision.yml", "site.yml", "destroy.yml"):
        proc = subprocess.run(
            ["ansible-playbook", "--syntax-check", str(IAC_DIR / playbook)],
            cwd=IAC_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"standalone {playbook} failed:\n{proc.stdout}\n{proc.stderr}"

    # 2. clusty-rendered inventory + vars
    paths = _prepare_tmp_repo(tmp_path)
    render_res = render_all(ClusterContext(config=ClustyConfig(), paths=paths))
    for playbook in ("provision.yml", "site.yml", "destroy.yml"):
        proc = subprocess.run(
            [
                "ansible-playbook",
                "-i",
                str(render_res.inventory_file),
                "-e",
                f"@{render_res.vars_file}",
                "--syntax-check",
                str(IAC_DIR / playbook),
            ],
            cwd=IAC_DIR,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, f"clusty {playbook} failed:\n{proc.stdout}\n{proc.stderr}"

    # 3. External minimal bare-metal inventory (no clusty, no libvirt vars)
    minimal_inv = tmp_path / "baremetal.yml"
    minimal_inv.write_text(
        yaml.safe_dump(
            {
                "all": {
                    "hosts": {"localhost": {"ansible_connection": "local"}},
                    "children": {
                        "cluster": {
                            "children": {
                                "gateway": {
                                    "vars": {"pqc_ssh_allow_tcp_forwarding": True},
                                    "hosts": {"gw01": {"ansible_host": "192.168.10.10"}},
                                },
                                "controller": {
                                    "hosts": {"ctrl01": {"ansible_host": "192.168.10.11"}}
                                },
                                "compute": {
                                    "hosts": {
                                        "c01": {
                                            "ansible_host": "192.168.10.21",
                                            "slurm_cpus": 16,
                                            "slurm_memory_mb": 32768,
                                        }
                                    }
                                },
                            }
                        }
                    },
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    proc = subprocess.run(
        ["ansible-playbook", "-i", str(minimal_inv), "--syntax-check", str(IAC_DIR / "site.yml")],
        cwd=IAC_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"bare-metal site.yml failed:\n{proc.stdout}\n{proc.stderr}"
