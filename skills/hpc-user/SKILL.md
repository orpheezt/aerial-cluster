---
name: hpc-user
description: Run and troubleshoot Slurm jobs on an aerial-cluster HPC environment. Use for checking resources and modules, staging files, writing or validating batch scripts (MPI or Python uv), and diagnosing job failures.
---

# HPC User Workflow

## Rules

- Use `gateway` only for staging, small compiles, and `sbatch`—run workloads on compute nodes.
- Keep code, `uv` environments, and job logs under `/shared/workspaces/$USER` (shared over NFS).
- When `clusty-mcp` (`--mode user`) is available, use its tools, resources, and prompts, and always validate scripts with `validate_sbatch` before submitting.

## MCP (`clusty-mcp --mode user`)

- **Tools**: `slurm_info`, `slurm_queue`, `slurm_accounting`, `list_modules`, `validate_sbatch`, `submit_job`, `inspect_job`
- **Resources**: `aerial://config`, `aerial://slurm/partitions`, `aerial://modules`
- **Prompts**: `write_sbatch_job`, `triage_failed_job`

## Quick Commands

```bash
sinfo                  # partitions and node availability
squeue -u $USER        # your active and pending jobs
sacct -j <id>          # job status, exit code, and memory used
scancel <id>           # cancel a job
module avail           # available software modules
rsync -avz ./proj/ <user>@aerial-gateway:/shared/workspaces/<user>/proj/
```

## Job Templates

**MPI** (starter example in `/shared/examples/`; compile on `gateway` with `module load gcc openmpi && mpicc -O3 -o app app.c`):
```bash
#!/usr/bin/env bash
#SBATCH --nodes=2
#SBATCH --ntasks-per-node=2
#SBATCH --mem=2G
#SBATCH --time=00:15:00
#SBATCH --output=/shared/workspaces/%u/proj/logs/%j.out
source /etc/profile.d/lmod.sh && source /etc/profile.d/z99-hpc-lmod.sh
module load gcc openmpi
srun --mpi=pmix "/shared/workspaces/$USER/proj/app"
```

**Python (`uv`)** (sync once on `gateway` with `cd /shared/workspaces/$USER/proj && uv sync`):
```bash
#!/usr/bin/env bash
#SBATCH --cpus-per-task=2
#SBATCH --mem=4G
#SBATCH --time=00:30:00
#SBATCH --output=/shared/workspaces/%u/proj/logs/%j.out
cd "/shared/workspaces/$USER/proj"
srun uv run --frozen python train.py
```

## Common Fixes

| Symptom | Cause | Fix |
| --- | --- | --- |
| `OUT_OF_MEMORY` / exit `137` | Exceeded `--mem` limit | Raise `--mem` or reduce batch size / tasks |
| `TIMEOUT` | Hit `--time` limit | Raise `--time` or checkpoint to `/shared/workspaces/$USER` |
| `PENDING` (`AssocMax*` / `MaxJobs*`) | Account or user quota reached | Lower requested resources or wait for active jobs |
| `module: command not found` | Non-login batch shell | Source `/etc/profile.d/lmod.sh` and `z99-hpc-lmod.sh` |
| `No such file` on compute node | File in `/tmp` or missing log dir | Stage under `/shared/workspaces/$USER` and `mkdir -p` log dir |
