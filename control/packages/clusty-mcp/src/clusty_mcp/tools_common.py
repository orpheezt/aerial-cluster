from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from clusty_core.cluster import slurm_sacct, slurm_sinfo, slurm_squeue
from clusty_core.config import load_context

READ_ONLY_ANNOTATIONS = ToolAnnotations(
    read_only_hint=True,
    destructive_hint=False,
    idempotent_hint=True,
    open_world_hint=False,
)


def register_common_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def slurm_info() -> str:
        """Return Slurm partition and node availability (sinfo) from the cluster gateway."""
        return slurm_sinfo(load_context())

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def slurm_queue(user: str | None = None) -> str:
        """Return current Slurm job queue (squeue), optionally filtered by username."""
        return slurm_squeue(load_context(), user=user)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def slurm_accounting(job_id: str | None = None, hours: int = 24) -> str:
        """Return Slurm job accounting history (sacct) for a job ID or recent time window."""
        return slurm_sacct(load_context(), job_id=job_id, hours=hours)
