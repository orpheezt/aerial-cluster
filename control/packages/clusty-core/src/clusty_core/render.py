import os
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from clusty_core.config import ClusterContext, ObservabilityMode, WorkspacePaths


@dataclass(frozen=True, slots=True)
class RenderResult:
    inventory_file: Path
    vars_file: Path
    alloy_config_file: Path
    pod_manifest_file: Path


def _write_secret_file(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except Exception:
        os.close(fd)
        raise
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(content)


def ensure_grafana_password(paths: WorkspacePaths) -> str:
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    if paths.grafana_pass_file.is_file() and (
        existing := paths.grafana_pass_file.read_text(encoding="utf-8").strip()
    ):
        return existing
    password = secrets.token_urlsafe(24)
    _write_secret_file(paths.grafana_pass_file, f"{password}\n")
    return password


def build_inventory_dict(ctx: ClusterContext) -> dict[str, Any]:
    config, paths = ctx.config, ctx.paths
    compute_hosts = {
        n.name: {
            "ansible_host": n.ip,
            "slurm_cpus": n.vcpus,
            "slurm_memory_mb": n.memory_mb,
        }
        for n in config.compute_nodes
    }
    return {
        "all": {
            "hosts": {
                "localhost": {
                    "ansible_connection": "local",
                    "ansible_python_interpreter": "{{ ansible_playbook_python }}",
                }
            },
            "children": {
                "cluster": {
                    "vars": {
                        "ansible_user": config.cluster.admin_user,
                        "ansible_ssh_private_key_file": str(paths.ssh_key),
                        "ansible_become": True,
                    },
                    "children": {
                        "gateway": {
                            "vars": {
                                "pqc_ssh_allow_tcp_forwarding": True,
                            },
                            "hosts": {
                                config.gateway_node.name: {"ansible_host": config.gateway_node.ip}
                            },
                        },
                        "controller": {
                            "hosts": {
                                config.controller_node.name: {
                                    "ansible_host": config.controller_node.ip
                                }
                            }
                        },
                        "compute": {"hosts": compute_hosts},
                    },
                }
            },
        }
    }


def build_vars_dict(ctx: ClusterContext) -> dict[str, Any]:
    config, paths = ctx.config, ctx.paths
    return {
        "cluster_state_dir": str(paths.state_dir),
        "cluster_name": config.cluster.name,
        "cluster_domain": config.cluster.domain,
        "cluster_admin_user": config.cluster.admin_user,
        "cluster_admin_uid": config.cluster.admin_uid,
        "cluster_cidr": config.libvirt.subnet,
        "cluster_management_ip": config.libvirt.host_gateway_ip,
        "slurm_partition_name": config.slurm.partition,
        "slurm_db_name": config.slurm.db_name,
        "slurm_db_user": config.slurm.db_user,
        "observability_syslog_enabled": config.observability.mode is not ObservabilityMode.DISABLED,
        "observability_syslog_port": config.observability.syslog_port,
        "tailscale_hostname": config.gateway_access.hostname,
        "tailscale_tags": list(config.gateway_access.tags),
        "libvirt_cluster_uri": config.libvirt.uri,
        "libvirt_cluster_pool_name": config.libvirt.pool_name,
        "libvirt_cluster_pool_path": config.libvirt.pool_path,
        "libvirt_cluster_base_image_src": (
            str(Path(base).expanduser()) if (base := config.cluster.base_image.strip()) else ""
        ),
        "libvirt_cluster_base_vol_name": "resolute-base.qcow2",
        "libvirt_cluster_network": {
            "name": config.libvirt.network_name,
            "bridge": config.libvirt.bridge,
            "gateway": config.libvirt.host_gateway_ip,
            "netmask": config.libvirt.netmask,
            "cidr": config.libvirt.subnet,
            "dhcp_start": config.libvirt.dhcp_start,
            "dhcp_end": config.libvirt.dhcp_end,
        },
        "libvirt_cluster_nodes": [node.to_ansible_dict() for node in config.node_specs],
    }


def render_all(ctx: ClusterContext) -> RenderResult:
    config, paths = ctx.config, ctx.paths
    paths.state_dir.mkdir(parents=True, exist_ok=True)
    paths.generated_dir.mkdir(parents=True, exist_ok=True)

    inventory_data = build_inventory_dict(ctx)
    paths.inventory_file.write_text(
        yaml.safe_dump(inventory_data, sort_keys=False),
        encoding="utf-8",
    )

    vars_data = build_vars_dict(ctx)
    paths.vars_file.write_text(
        yaml.safe_dump(vars_data, sort_keys=False),
        encoding="utf-8",
    )

    jinja_env = Environment(  # noqa: S701
        loader=FileSystemLoader(str(paths.observability_dir)),
        undefined=StrictUndefined,
        keep_trailing_newline=True,
    )

    alloy_tpl = jinja_env.get_template("alloy.conf.j2")
    alloy_rendered = alloy_tpl.render(
        cluster_name=config.cluster.name,
        nodes=config.node_specs,
        controller=config.controller_node,
        obs=config.observability,
    )
    paths.alloy_config_file.write_text(alloy_rendered, encoding="utf-8")

    ensure_grafana_password(paths)
    pod_tpl = jinja_env.get_template("pod.yaml.j2")
    pod_rendered = pod_tpl.render(
        cluster_name=config.cluster.name,
        host_gateway_ip=config.libvirt.host_gateway_ip,
        obs=config.observability,
        obs_dir=str(paths.observability_dir),
        obs_data_dir=str(paths.obs_data_dir),
        alloy_config_file=str(paths.alloy_config_file),
        grafana_pass_file=str(paths.grafana_pass_file),
    )
    _write_secret_file(paths.pod_manifest_file, pod_rendered)

    return RenderResult(
        inventory_file=paths.inventory_file,
        vars_file=paths.vars_file,
        alloy_config_file=paths.alloy_config_file,
        pod_manifest_file=paths.pod_manifest_file,
    )
