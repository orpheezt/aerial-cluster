import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from clusty_core.config import (
    ClusterContext,
    ClusterSettings,
    ClustyConfig,
    ComputeNodesResources,
    DashboardAction,
    LibvirtSettings,
    McpMode,
    NodeRole,
    NodesSettings,
    ObservabilityMode,
    ObservabilitySettings,
    SlurmSettings,
    WorkspacePaths,
    default_config_toml,
    find_repo_root,
    load_config,
    load_context,
)


def test_default_config_values() -> None:
    cfg = ClustyConfig()
    assert cfg.cluster.name == "aerial"
    assert cfg.cluster.domain == "aerial.internal"
    assert cfg.cluster.admin_user == "hpc"
    assert cfg.cluster.admin_uid == 2000
    assert cfg.cluster.base_image == ""

    assert cfg.libvirt.pool_name == "aerial-pool"
    assert cfg.libvirt.pool_path == "/var/lib/libvirt/images/aerial-cluster"
    assert cfg.libvirt.network_name == "aerial-net"
    assert cfg.libvirt.bridge == "virbr-aerial"
    assert cfg.libvirt.subnet == "10.43.0.0/24"
    assert cfg.libvirt.host_gateway_ip == "10.43.0.1"
    assert cfg.libvirt.netmask == "255.255.255.0"
    assert cfg.libvirt.dhcp_start == "10.43.0.100"
    assert cfg.libvirt.dhcp_end == "10.43.0.200"

    assert cfg.nodes.gateway.vcpus == 2
    assert cfg.nodes.gateway.memory_mb == 2048
    assert cfg.nodes.controller.disk_gb == 30
    assert cfg.nodes.compute.count == 2
    assert cfg.nodes.compute.vcpus == 4
    assert cfg.nodes.compute.memory_mb == 8192

    assert cfg.gateway_access.hostname == "aerial-gateway"
    assert cfg.gateway_access.tags == ["tag:homelab"]
    assert not hasattr(cfg.gateway_access, "provider")

    assert cfg.observability.mode == "standalone"
    assert cfg.observability.grafana_local_url == "http://127.0.0.1:3010"
    assert cfg.observability.prometheus_local_url == "http://127.0.0.1:9091"
    assert cfg.observability.loki_local_url == "http://127.0.0.1:3101"


def test_default_ip_and_mac_derivation() -> None:
    cfg = ClustyConfig()
    specs = cfg.node_specs
    assert len(specs) == 4

    assert cfg.gateway_node.name == "aerial-gateway"
    assert cfg.gateway_node.short_name == "gateway"
    assert cfg.gateway_node.role == "gateway"
    assert cfg.gateway_node.ip == "10.43.0.10"
    assert cfg.gateway_node.mac == "52:54:00:00:00:10"

    assert cfg.controller_node.name == "aerial-controller"
    assert cfg.controller_node.short_name == "controller"
    assert cfg.controller_node.role == "controller"
    assert cfg.controller_node.ip == "10.43.0.11"
    assert cfg.controller_node.mac == "52:54:00:00:00:11"

    assert [n.name for n in cfg.compute_nodes] == ["aerial-node01", "aerial-node02"]
    assert [n.ip for n in cfg.compute_nodes] == ["10.43.0.21", "10.43.0.22"]
    assert [n.mac for n in cfg.compute_nodes] == [
        "52:54:00:00:00:15",
        "52:54:00:00:00:16",
    ]


def test_custom_compute_count_and_subnet_scaling() -> None:
    cfg = ClustyConfig(
        cluster=ClusterSettings(name="alpaca", domain="alpaca.local"),
        libvirt=LibvirtSettings(subnet="10.99.43.0/24"),
        nodes=NodesSettings(
            compute=ComputeNodesResources(count=4, vcpus=8, memory_mb=16384, disk_gb=40)
        ),
    )

    assert len(cfg.node_specs) == 6
    assert len(cfg.compute_nodes) == 4
    assert cfg.libvirt.host_gateway_ip == "10.99.43.1"

    assert cfg.gateway_node.ip == "10.99.43.10"
    assert cfg.gateway_node.mac == "52:54:00:2b:00:10"
    assert cfg.controller_node.ip == "10.99.43.11"
    assert cfg.controller_node.mac == "52:54:00:2b:00:11"

    expected_compute = [
        ("alpaca-node01", "node01", "10.99.43.21", "52:54:00:2b:00:15"),
        ("alpaca-node02", "node02", "10.99.43.22", "52:54:00:2b:00:16"),
        ("alpaca-node03", "node03", "10.99.43.23", "52:54:00:2b:00:17"),
        ("alpaca-node04", "node04", "10.99.43.24", "52:54:00:2b:00:18"),
    ]
    for node, (name, short, ip, mac) in zip(cfg.compute_nodes, expected_compute, strict=True):
        assert node.name == name
        assert node.short_name == short
        assert node.ip == ip
        assert node.mac == mac
        assert node.vcpus == 8
        assert node.memory_mb == 16384
        assert node.disk_gb == 40
        assert node.to_ansible_dict() == {
            "name": name,
            "role": "compute",
            "ip": ip,
            "mac": mac,
            "vcpus": 8,
            "memory_mb": 16384,
            "disk_gb": 40,
        }


@pytest.mark.parametrize(
    "bad_subnet",
    [
        "10.43.0.0/25",
        "10.43.0.0/30",
        "10.43.0.1/24",
        "not-a-subnet",
        "2001:db8::/64",
    ],
)
def test_invalid_subnet_rejected(bad_subnet: str) -> None:
    with pytest.raises(ValidationError):
        LibvirtSettings(subnet=bad_subnet)


@pytest.mark.parametrize(
    "bad_name",
    [
        "",
        "a",
        "Aerial",
        "1cluster",
        "bad_name",
        "has space",
        "a" * 22,
    ],
)
def test_invalid_cluster_name_rejected(bad_name: str) -> None:
    with pytest.raises(ValidationError):
        ClusterSettings(name=bad_name)


@pytest.mark.parametrize("bad_user", ["", "A", "HPC", "1user", "user.name"])
def test_invalid_admin_user_rejected(bad_user: str) -> None:
    with pytest.raises(ValidationError):
        ClusterSettings(admin_user=bad_user)


@pytest.mark.parametrize("bad_partition", ["", "Compute", "1part", "part.one"])
def test_invalid_slurm_partition_rejected(bad_partition: str) -> None:
    with pytest.raises(ValidationError):
        SlurmSettings(partition=bad_partition)


def test_invalid_compute_count_rejected() -> None:
    with pytest.raises(ValidationError):
        ComputeNodesResources(count=0)
    with pytest.raises(ValidationError):
        ComputeNodesResources(count=65)


def test_resolve_node_by_full_and_short_name() -> None:
    cfg = ClustyConfig()

    assert cfg.resolve_node("gateway") == cfg.gateway_node
    assert cfg.resolve_node("aerial-gateway") == cfg.gateway_node
    assert cfg.resolve_node("controller") == cfg.controller_node
    assert cfg.resolve_node("aerial-controller") == cfg.controller_node
    assert cfg.resolve_node("node01") == cfg.compute_nodes[0]
    assert cfg.resolve_node("aerial-node02") == cfg.compute_nodes[1]

    with pytest.raises(KeyError, match="Unknown node 'node99'"):
        cfg.resolve_node("node99")


def test_find_repo_root_and_load_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "iac").mkdir()
    (tmp_path / "observability").mkdir()
    nested = tmp_path / "control" / "packages"
    nested.mkdir(parents=True)

    monkeypatch.delenv("CLUSTY_ROOT", raising=False)
    assert find_repo_root(nested) == tmp_path

    cfg_default, paths = load_config(repo_root=nested)
    assert paths == WorkspacePaths(root=tmp_path)
    assert cfg_default.cluster.name == "aerial"

    alt = tmp_path / "alt-repo"
    (alt / "iac").mkdir(parents=True)
    (alt / "clusty.toml").write_text(
        '[cluster]\nname = "llama"\n\n[nodes.compute]\ncount = 3\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("CLUSTY_ROOT", str(alt))
    cfg_loaded, loaded_paths = load_config()
    assert loaded_paths.root == alt
    assert cfg_loaded.cluster.name == "llama"
    assert cfg_loaded.nodes.compute.count == 3

    ctx = load_context()
    assert ctx == ClusterContext(config=cfg_loaded, paths=loaded_paths)


def test_default_config_toml_roundtrip() -> None:
    raw = default_config_toml()
    parsed = tomllib.loads(raw)
    cfg = ClustyConfig.model_validate(parsed)
    assert cfg == ClustyConfig()
    assert not hasattr(WorkspacePaths, "example_config_file")


def test_strenums_and_backwards_compatible_serialization() -> None:
    assert list(NodeRole) == ["gateway", "controller", "compute"]
    assert list(ObservabilityMode) == ["standalone", "external", "disabled"]
    assert list(DashboardAction) == ["status", "enable", "disable"]
    assert list(McpMode) == ["admin", "user"]

    cfg = ClustyConfig.model_validate({"observability": {"mode": "external"}})
    assert cfg.observability.mode is ObservabilityMode.EXTERNAL
    assert cfg.observability.mode == "external"
    assert f"{cfg.observability.mode}" == "external"

    with pytest.raises(ValidationError):
        ObservabilitySettings.model_validate({"mode": "invalid"})

    assert cfg.gateway_node.role is NodeRole.GATEWAY
    assert cfg.controller_node.role is NodeRole.CONTROLLER
    assert all(node.role is NodeRole.COMPUTE for node in cfg.compute_nodes)
    assert type(cfg.gateway_node.to_ansible_dict()["role"]) is str
