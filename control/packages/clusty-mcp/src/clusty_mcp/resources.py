import json

from mcp.server import MCPServer

from clusty_core.cluster import list_lmod_modules, slurm_sinfo
from clusty_core.config import McpMode, load_context


def register_resources(mcp: MCPServer, mode: McpMode) -> None:
    @mcp.resource("aerial://config", mime_type="application/json")
    def cluster_config() -> str:
        """Read-only cluster topology, compute limits, and network CIDR from clusty.toml."""
        config = load_context().config
        compute = config.nodes.compute
        payload = {
            "cluster": {
                "name": config.cluster.name,
                "domain": config.cluster.domain,
            },
            "network": {
                "name": config.libvirt.network_name,
                "bridge": config.libvirt.bridge,
                "cidr": config.libvirt.subnet,
                "host_gateway_ip": config.libvirt.host_gateway_ip,
            },
            "slurm": {
                "partition": config.slurm.partition,
            },
            "compute_limits": {
                "compute_nodes": compute.count,
                "vcpus_per_node": compute.vcpus,
                "memory_mb_per_node": compute.memory_mb,
                "allocatable_mem_mb_per_node": int(compute.memory_mb * 0.85),
                "disk_gb_per_node": compute.disk_gb,
            },
            "topology": [
                {
                    "name": node.name,
                    "role": node.role,
                    "ip": node.ip,
                    "vcpus": node.vcpus,
                    "memory_mb": node.memory_mb,
                    "disk_gb": node.disk_gb,
                }
                for node in config.node_specs
            ],
        }
        return json.dumps(payload, indent=2)

    @mcp.resource("aerial://slurm/partitions", mime_type="text/plain")
    def slurm_partitions() -> str:
        """Live Slurm partition and node status from sinfo."""
        return slurm_sinfo(load_context())

    if mode is McpMode.USER:

        @mcp.resource("aerial://modules", mime_type="text/plain")
        def lmod_modules() -> str:
            """Available Lmod software modules installed on the HPC cluster."""
            return list_lmod_modules(load_context())
