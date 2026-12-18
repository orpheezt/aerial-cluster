# MCP Server & Agent Skills

`clusty-mcp` connects AI agents to the cluster in two modes: `admin` for read-only operations and `user` for running jobs. Install the MCP server (`uv tool install -e ./control/packages/clusty-mcp`, or run `clusty mcp --mode <admin|user>`) and set `CLUSTY_ROOT` to your checkout path.

> **Security note**: `clusty-mcp --mode user` runs on the operator's host and connects to `gateway` via `.state/id_ed25519` as `cluster.admin_user`. Use `stdio` transport (default) for local agent sessions; if using `--transport sse` or `streamable-http`, bind to localhost or front with an authenticated proxy.

## MCP Setup

Works in Antigravity, Claude Desktop, and Cursor:

```json
{
  "mcpServers": {
    "aerial-cluster-admin": {
      "command": "clusty-mcp",
      "args": ["--mode", "admin"],
      "env": { "CLUSTY_ROOT": "/path/to/aerial-cluster" }
    },
    "aerial-cluster-user": {
      "command": "clusty-mcp",
      "args": ["--mode", "user"],
      "env": { "CLUSTY_ROOT": "/path/to/aerial-cluster" }
    }
  }
}
```

Or register a profile in Claude Code:

```bash
claude mcp add aerial-cluster-admin -e CLUSTY_ROOT=/path/to/aerial-cluster -- clusty-mcp --mode admin
```

## Tools

**Admin (`--mode admin`)** — also includes `slurm_info`, `slurm_queue`, and `slurm_accounting`:
- `cluster_status` — Show VM, Tailscale, Slurm, and monitoring health.
- `cluster_users` — List cluster users, quotas, and active jobs.

**User (`--mode user`)**
- `slurm_info` — Show available partitions and nodes.
- `slurm_queue` — List running and pending jobs.
- `slurm_accounting` — Show recent job history and exit states.
- `list_modules` — List installed software modules.
- `validate_sbatch` — Check a batch script against cluster limits.
- `submit_job` — Submit a Slurm batch script.
- `inspect_job` — Show job history alongside its latest log output.

## Resources

- `aerial://config` — Cluster topology, compute limits, and network CIDR from `clusty.toml` (both modes).
- `aerial://slurm/partitions` — Live Slurm partition and node status from `sinfo` (both modes).
- `aerial://modules` — Installed Lmod software modules (`user` mode).

## Prompts

- `cluster_health_audit` (`admin` mode) — Walk through cluster health, Slurm state, and user quota capacity.
- `write_sbatch_job` (`user` mode) — Draft an `#SBATCH` script grounded in live cluster compute limits.
- `triage_failed_job` (`user` mode) — Diagnose a failed, OOM, or timed-out job using `inspect_job` and `slurm_accounting`.

## Skills

- [skills/hpc-user/SKILL.md](../skills/hpc-user/SKILL.md) — Guide for researchers running jobs on the cluster.
- [skills/hpc-admin/SKILL.md](../skills/hpc-admin/SKILL.md) — Guide for operators managing and auditing the cluster.

```bash
ln -s /path/to/aerial-cluster/skills/hpc-user ~/.agents/skills/hpc-user
ln -s /path/to/aerial-cluster/skills/hpc-admin ~/.agents/skills/hpc-admin
```
