from mcp.server import MCPServer

from clusty_core.cluster import get_cluster_status
from clusty_core.config import load_context
from clusty_core.observability import obs_status
from clusty_core.users import ClusterUserRecord, list_users
from clusty_mcp.models import ClusterStatusResult, NodeStatusItem
from clusty_mcp.tools_common import READ_ONLY_ANNOTATIONS


def register_admin_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def cluster_status() -> ClusterStatusResult:
        """Return VM states, Tailscale status, Slurm summary, and observability health."""
        ctx = load_context()
        status = get_cluster_status(ctx)
        return ClusterStatusResult(
            cluster=ctx.config.cluster.name,
            nodes=[
                NodeStatusItem(name=n.name, role=n.role, ip=n.ip, state=st)
                for n, st in status.nodes
            ],
            tailscale=status.tailscale,
            sinfo=status.sinfo,
            squeue=status.squeue,
            observability=obs_status(ctx.config),
        )

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def cluster_users() -> list[ClusterUserRecord]:
        """List non-admin cluster users (UID >= 2100), Slurm quotas, and active jobs."""
        return list_users(load_context())
