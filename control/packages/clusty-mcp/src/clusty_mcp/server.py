import argparse
import sys
from typing import Literal

from mcp.server import MCPServer

from clusty_core.config import McpMode
from clusty_mcp.prompts import register_prompts
from clusty_mcp.resources import register_resources
from clusty_mcp.tools_admin import register_admin_tools
from clusty_mcp.tools_common import register_common_tools
from clusty_mcp.tools_user import register_user_tools

ADMIN_INSTRUCTIONS = (
    "Read-only operator server for aerial-cluster. Inspect VM states, Tailscale, "
    "observability health, Slurm partitions/queues/accounting, and user quotas. "
    "Read aerial://config and aerial://slurm/partitions for topology and live capacity."
)

USER_INSTRUCTIONS = (
    "Researcher server for aerial-cluster Slurm HPC jobs. Check partitions and Lmod "
    "modules, validate every #SBATCH script with validate_sbatch before calling "
    "submit_job, and diagnose runs with inspect_job and slurm_accounting."
)


def create_mcp_server(mode: McpMode | str = McpMode.ADMIN) -> MCPServer:
    try:
        resolved = McpMode(mode)
    except ValueError as exc:
        msg = f"Unsupported MCP mode: {mode!r}. Expected 'admin' or 'user'."
        raise ValueError(msg) from exc

    match resolved:
        case McpMode.ADMIN:
            mcp = MCPServer(f"aerial-cluster-{resolved}", instructions=ADMIN_INSTRUCTIONS)
            register_common_tools(mcp)
            register_admin_tools(mcp)
        case McpMode.USER:
            mcp = MCPServer(f"aerial-cluster-{resolved}", instructions=USER_INSTRUCTIONS)
            register_common_tools(mcp)
            register_user_tools(mcp)

    register_resources(mcp, resolved)
    register_prompts(mcp, resolved)
    return mcp


def run_mcp_server(
    mode: McpMode | str = McpMode.ADMIN,
    transport: Literal["stdio", "sse", "streamable-http"] = "stdio",
) -> None:
    if transport != "stdio":
        print(
            f"WARNING: Running clusty-mcp over '{transport}' transport without built-in "
            "authentication or TLS. Bind only to localhost or front with an authenticated proxy.",
            file=sys.stderr,
        )
    server = create_mcp_server(mode=mode)
    server.run(transport=transport)


def main() -> None:
    parser = argparse.ArgumentParser(description="aerial-cluster MCP stdio server")
    parser.add_argument(
        "--mode",
        choices=[m.value for m in McpMode],
        default=McpMode.ADMIN.value,
        help="Tool profile: admin (cluster operator) or user (researcher)",
    )
    parser.add_argument(
        "--transport",
        choices=["stdio", "sse", "streamable-http"],
        default="stdio",
        help="MCP transport protocol (default: stdio)",
    )
    args = parser.parse_args()
    run_mcp_server(mode=McpMode(args.mode), transport=args.transport)


if __name__ == "__main__":
    main()
