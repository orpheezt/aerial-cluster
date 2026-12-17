from mcp.server import MCPServer
from mcp.types import ToolAnnotations

from clusty_core.cluster import (
    JobDiagnosis,
    SbatchValidation,
    diagnose_job,
    list_lmod_modules,
    submit_sbatch,
    validate_sbatch_script,
)
from clusty_core.config import load_context
from clusty_mcp.models import JobSubmissionResult
from clusty_mcp.tools_common import READ_ONLY_ANNOTATIONS

SUBMIT_JOB_ANNOTATIONS = ToolAnnotations(
    read_only_hint=False,
    destructive_hint=False,
    idempotent_hint=False,
    open_world_hint=False,
)


def register_user_tools(mcp: MCPServer) -> None:
    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def list_modules() -> str:
        """List available Lmod software modules on the HPC cluster."""
        return list_lmod_modules(load_context())

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def validate_sbatch(script_content: str) -> SbatchValidation:
        """Validate a Slurm #SBATCH script against configured CPU/RAM/node limits."""
        return validate_sbatch_script(load_context().config, script_content)

    @mcp.tool(annotations=SUBMIT_JOB_ANNOTATIONS)
    def submit_job(remote_script_path: str) -> JobSubmissionResult:
        """Submit an existing Slurm batch script via sbatch and return its Job ID."""
        job_id = submit_sbatch(load_context(), remote_script_path)
        return JobSubmissionResult(job_id=job_id, script=remote_script_path)

    @mcp.tool(annotations=READ_ONLY_ANNOTATIONS)
    def inspect_job(job_id: str) -> JobDiagnosis:
        """Diagnose a Slurm job using sacct accounting data and its output log tail."""
        return diagnose_job(load_context(), job_id)
