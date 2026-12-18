import ipaddress
import json
import os
import subprocess
import tomllib
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator, model_validator

from clusty_core.runner import ssh_run


class NodeRole(StrEnum):
    GATEWAY = "gateway"
    CONTROLLER = "controller"
    COMPUTE = "compute"


class ObservabilityMode(StrEnum):
    STANDALONE = "standalone"
    EXTERNAL = "external"
    DISABLED = "disabled"


class DashboardAction(StrEnum):
    STATUS = "status"
    ENABLE = "enable"
    DISABLE = "disable"


class McpMode(StrEnum):
    ADMIN = "admin"
    USER = "user"


class ClusterSettings(BaseModel):
    name: str = Field(default="aerial", pattern=r"^[a-z][a-z0-9-]{1,20}$")
    domain: str = "aerial.internal"
    admin_user: str = Field(default="hpc", pattern=r"^[a-z][a-z0-9_-]{1,31}$")
    admin_uid: int = Field(default=2000, ge=1000, le=60000)
    base_image: str = ""


class LibvirtSettings(BaseModel):
    uri: str = "qemu:///system"
    pool_name: str = "aerial-pool"
    pool_path: str = "/var/lib/libvirt/images/aerial-cluster"
    network_name: str = "aerial-net"
    bridge: str = "virbr-aerial"
    subnet: str = "10.43.0.0/24"

    @field_validator("subnet")
    @classmethod
    def _validate_subnet(cls, value: str) -> str:
        net = ipaddress.IPv4Network(value, strict=True)
        if net.prefixlen > 24:
            msg = "libvirt.subnet must be /24 or larger to fit gateway, controller, and compute IPs"
            raise ValueError(msg)
        return str(net)

    @property
    def network(self) -> ipaddress.IPv4Network:
        return ipaddress.IPv4Network(self.subnet, strict=True)

    @property
    def host_gateway_ip(self) -> str:
        return str(self.network.network_address + 1)

    @property
    def netmask(self) -> str:
        return str(self.network.netmask)

    @property
    def dhcp_start(self) -> str:
        return str(self.network.network_address + 100)

    @property
    def dhcp_end(self) -> str:
        return str(self.network.network_address + 200)


class SingleNodeResources(BaseModel):
    vcpus: int = Field(default=2, ge=1, le=128)
    memory_mb: int = Field(default=2048, ge=512, le=524288)
    disk_gb: int = Field(default=20, ge=8, le=4096)


class ComputeNodesResources(SingleNodeResources):
    count: int = Field(default=2, ge=1, le=64)
    vcpus: int = Field(default=4, ge=1, le=128)
    memory_mb: int = Field(default=8192, ge=512, le=524288)
    disk_gb: int = Field(default=20, ge=8, le=4096)

    @property
    def allocatable_memory_mb(self) -> int:
        return int(self.memory_mb * 0.85)


class NodesSettings(BaseModel):
    gateway: SingleNodeResources = Field(default_factory=SingleNodeResources)
    controller: SingleNodeResources = Field(
        default_factory=lambda: SingleNodeResources(vcpus=2, memory_mb=2048, disk_gb=30)
    )
    compute: ComputeNodesResources = Field(default_factory=ComputeNodesResources)


class SlurmSettings(BaseModel):
    partition: str = Field(default="compute", pattern=r"^[a-z][a-z0-9_-]{0,31}$")
    db_name: str = "slurm_acct_db"
    db_user: str = "slurm"


class GatewayAccessSettings(BaseModel):
    hostname: str = "aerial-gateway"
    tags: list[str] = Field(default_factory=lambda: ["tag:homelab"])


class ObservabilitySettings(BaseModel):
    mode: ObservabilityMode = ObservabilityMode.STANDALONE
    grafana_port: int = Field(default=3010, ge=1024, le=65535)
    prometheus_port: int = Field(default=9091, ge=1024, le=65535)
    loki_port: int = Field(default=3101, ge=1024, le=65535)
    alloy_port: int = Field(default=12346, ge=1024, le=65535)
    syslog_port: int = Field(default=1515, ge=1024, le=65535)
    grafana_root_url: str = "http://127.0.0.1:3010"
    external_grafana_secret: str = ""

    @model_validator(mode="after")
    def _sync_default_grafana_root_url(self) -> ObservabilitySettings:
        if "grafana_root_url" not in self.model_fields_set:
            self.grafana_root_url = f"http://127.0.0.1:{self.grafana_port}"
        return self

    @property
    def grafana_local_url(self) -> str:
        return f"http://127.0.0.1:{self.grafana_port}"

    @property
    def prometheus_local_url(self) -> str:
        return f"http://127.0.0.1:{self.prometheus_port}"

    @property
    def loki_local_url(self) -> str:
        return f"http://127.0.0.1:{self.loki_port}"


@dataclass(frozen=True, slots=True)
class NodeSpec:
    name: str
    short_name: str
    role: NodeRole
    ip: str
    mac: str
    vcpus: int
    memory_mb: int
    disk_gb: int

    def to_ansible_dict(self) -> dict[str, str | int]:
        return {
            "name": self.name,
            "role": self.role.value,
            "ip": self.ip,
            "mac": self.mac,
            "vcpus": self.vcpus,
            "memory_mb": self.memory_mb,
            "disk_gb": self.disk_gb,
        }


class ClustyConfig(BaseModel):
    cluster: ClusterSettings = Field(default_factory=ClusterSettings)
    libvirt: LibvirtSettings = Field(default_factory=LibvirtSettings)
    nodes: NodesSettings = Field(default_factory=NodesSettings)
    slurm: SlurmSettings = Field(default_factory=SlurmSettings)
    gateway_access: GatewayAccessSettings = Field(default_factory=GatewayAccessSettings)
    observability: ObservabilitySettings = Field(default_factory=ObservabilitySettings)

    @property
    def _mac_prefix(self) -> str:
        addr = int(self.libvirt.network.network_address)
        second_octet = (addr >> 16) & 0xFF
        third_octet = (addr >> 8) & 0xFF
        return f"52:54:00:{second_octet:02x}:{third_octet:02x}"

    @property
    def node_specs(self) -> list[NodeSpec]:
        base = self.libvirt.network.network_address
        prefix = self.cluster.name
        specs: list[NodeSpec] = [
            NodeSpec(
                name=f"{prefix}-gateway",
                short_name="gateway",
                role=NodeRole.GATEWAY,
                ip=str(base + 10),
                mac=f"{self._mac_prefix}:10",
                vcpus=self.nodes.gateway.vcpus,
                memory_mb=self.nodes.gateway.memory_mb,
                disk_gb=self.nodes.gateway.disk_gb,
            ),
            NodeSpec(
                name=f"{prefix}-controller",
                short_name="controller",
                role=NodeRole.CONTROLLER,
                ip=str(base + 11),
                mac=f"{self._mac_prefix}:11",
                vcpus=self.nodes.controller.vcpus,
                memory_mb=self.nodes.controller.memory_mb,
                disk_gb=self.nodes.controller.disk_gb,
            ),
        ]
        for idx in range(1, self.nodes.compute.count + 1):
            host_num = 20 + idx
            specs.append(
                NodeSpec(
                    name=f"{prefix}-node{idx:02d}",
                    short_name=f"node{idx:02d}",
                    role=NodeRole.COMPUTE,
                    ip=str(base + host_num),
                    mac=f"{self._mac_prefix}:{host_num:02x}",
                    vcpus=self.nodes.compute.vcpus,
                    memory_mb=self.nodes.compute.memory_mb,
                    disk_gb=self.nodes.compute.disk_gb,
                )
            )
        return specs

    @property
    def gateway_node(self) -> NodeSpec:
        return self.node_specs[0]

    @property
    def controller_node(self) -> NodeSpec:
        return self.node_specs[1]

    @property
    def compute_nodes(self) -> list[NodeSpec]:
        return [n for n in self.node_specs if n.role is NodeRole.COMPUTE]

    def resolve_node(self, target: str) -> NodeSpec:
        for spec in self.node_specs:
            if target in (spec.name, spec.short_name):
                return spec
        valid = ", ".join(s.short_name for s in self.node_specs)
        msg = f"Unknown node '{target}'. Expected one of: {valid}"
        raise KeyError(msg)


@dataclass(frozen=True, slots=True)
class WorkspacePaths:
    root: Path

    @property
    def config_file(self) -> Path:
        return self.root / "clusty.toml"

    @property
    def state_dir(self) -> Path:
        return self.root / ".state"

    @property
    def generated_dir(self) -> Path:
        return self.state_dir / "generated"

    @property
    def ssh_key(self) -> Path:
        return self.state_dir / "id_ed25519"

    @property
    def known_hosts(self) -> Path:
        return self.state_dir / "known_hosts"

    @property
    def grafana_pass_file(self) -> Path:
        return self.state_dir / "grafana.pass"

    @property
    def obs_data_dir(self) -> Path:
        return self.state_dir / "obs-data"

    @property
    def iac_dir(self) -> Path:
        return self.root / "iac"

    @property
    def observability_dir(self) -> Path:
        return self.root / "observability"

    @property
    def inventory_file(self) -> Path:
        return self.generated_dir / "inventory.yml"

    @property
    def vars_file(self) -> Path:
        return self.generated_dir / "vars.yml"

    @property
    def alloy_config_file(self) -> Path:
        return self.generated_dir / "alloy.conf"

    @property
    def pod_manifest_file(self) -> Path:
        return self.generated_dir / "pod.yaml"


@dataclass(frozen=True, slots=True)
class ClusterContext:
    config: ClustyConfig
    paths: WorkspacePaths

    def ssh(
        self,
        host_ip: str,
        remote_cmd: str,
        *,
        stdin_data: str | None = None,
        check: bool = True,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        return ssh_run(
            self.paths.ssh_key,
            self.config.cluster.admin_user,
            host_ip,
            remote_cmd,
            known_hosts_file=self.paths.known_hosts,
            stdin_data=stdin_data,
            check=check,
            timeout=timeout,
        )

    def gateway_ssh(
        self,
        remote_cmd: str,
        *,
        check: bool = True,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        return self.ssh(
            self.config.gateway_node.ip,
            remote_cmd,
            check=check,
            timeout=timeout,
        )

    def controller_ssh(
        self,
        remote_cmd: str,
        *,
        stdin_data: str | None = None,
        check: bool = True,
        timeout: int = 30,
    ) -> subprocess.CompletedProcess[str]:
        return self.ssh(
            self.config.controller_node.ip,
            remote_cmd,
            stdin_data=stdin_data,
            check=check,
            timeout=timeout,
        )


def _toml_value(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | float):
        return str(value)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    msg = f"Unsupported TOML value type: {type(value).__name__}"
    raise TypeError(msg)


def _dump_toml_section(data: dict[str, Any], prefix: str = "") -> list[str]:
    scalars = [(k, v) for k, v in data.items() if not isinstance(v, dict)]
    tables = [(k, v) for k, v in data.items() if isinstance(v, dict)]
    lines: list[str] = []
    if prefix and scalars:
        lines.append(f"[{prefix}]")
    for k, v in scalars:
        lines.append(f"{k} = {_toml_value(v)}")
    if lines and tables:
        lines.append("")
    for idx, (k, v) in enumerate(tables):
        section = f"{prefix}.{k}" if prefix else k
        lines.extend(_dump_toml_section(v, section))
        if idx < len(tables) - 1:
            lines.append("")
    return lines


def default_config_toml() -> str:
    header = [
        "# aerial-cluster — Single Source of Truth Cluster & Observability Configuration",
        "# Edit and run `clusty render` or `clusty up --with-obs`.",
        "",
    ]
    body = _dump_toml_section(ClustyConfig().model_dump(mode="json"))
    return "\n".join([*header, *body]) + "\n"


def find_repo_root(start: Path | None = None) -> Path:
    env_root = os.environ.get("CLUSTY_ROOT")
    if env_root:
        candidate = Path(env_root).expanduser().resolve()
        if (candidate / "iac").is_dir():
            return candidate

    cur = (start or Path.cwd()).resolve()
    for path in (cur, *cur.parents):
        if (path / "iac").is_dir() and (path / "observability").is_dir():
            return path
    return cur


def load_config(
    config_path: Path | None = None, repo_root: Path | None = None
) -> tuple[ClustyConfig, WorkspacePaths]:
    root = find_repo_root(repo_root)
    paths = WorkspacePaths(root=root)
    target = config_path or paths.config_file
    if target.is_file():
        data = tomllib.loads(target.read_text(encoding="utf-8"))
        return ClustyConfig.model_validate(data), paths
    return ClustyConfig(), paths


def load_context(config_path: Path | None = None, repo_root: Path | None = None) -> ClusterContext:
    config, paths = load_config(config_path=config_path, repo_root=repo_root)
    return ClusterContext(config=config, paths=paths)
