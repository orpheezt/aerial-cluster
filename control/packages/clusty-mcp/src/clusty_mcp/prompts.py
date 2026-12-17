from jinja2 import Environment, PackageLoader, StrictUndefined
from mcp.server import MCPServer

from clusty_core.config import McpMode, load_context

_env = Environment(
    loader=PackageLoader("clusty_mcp", "templates"),
    autoescape=False,
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
)


def _render(name: str, **context: object) -> str:
    return _env.get_template(f"{name}.j2").render(**context).rstrip("\n")


def register_prompts(mcp: MCPServer, mode: McpMode) -> None:
    match mode:
        case McpMode.USER:

            @mcp.prompt()
            def write_sbatch_job(
                workload: str,
                nodes: int = 1,
                runtime: str = "00:30:00",
            ) -> str:
                """Build an #SBATCH script prompt grounded in live aerial-cluster compute limits."""
                config = load_context().config
                compute = config.nodes.compute
                return _render(
                    "write_sbatch_job",
                    cluster_name=config.cluster.name,
                    partition=config.slurm.partition,
                    workload=workload,
                    compute=compute,
                    alloc_mem_mb=int(compute.memory_mb * 0.85),
                    nodes=nodes,
                    runtime=runtime,
                )

            @mcp.prompt()
            def triage_failed_job(job_id: str) -> str:
                """Guide diagnosing a failed, OOM, or timed-out Slurm job."""
                return _render("triage_failed_job", job_id=job_id)

        case McpMode.ADMIN:

            @mcp.prompt()
            def cluster_health_audit(hours: int = 24) -> str:
                """Guide auditing aerial-cluster health, Slurm state, and user quota capacity."""
                return _render("cluster_health_audit", hours=hours)
