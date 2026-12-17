from pydantic import BaseModel

from clusty_core.cluster import TailscaleStatus
from clusty_core.observability import ObsStatus


class NodeStatusItem(BaseModel):
    name: str
    role: str
    ip: str
    state: str


class ClusterStatusResult(BaseModel):
    cluster: str
    nodes: list[NodeStatusItem]
    tailscale: TailscaleStatus | None
    sinfo: str | None
    squeue: str | None
    observability: ObsStatus


class JobSubmissionResult(BaseModel):
    job_id: str
    script: str
