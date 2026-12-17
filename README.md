# aerial-cluster

Deploy and manage a minimal Slurm research HPC cluster with observability from a single `clusty.toml`.

## Install

```bash
uv tool install -e ./control/packages/clusty-cli
```

Or run without installing globally via `uv run --directory control clusty`.

## Quickstart

```bash
clusty init
clusty up --with-obs
clusty status
```

## Documentation

- [Architecture](docs/architecture.md)
- [Standalone Ansible & Roles (`iac/`)](iac/README.md)
- [Sharing & Workshops](docs/sharing.md)
- [MCP & Agent Skills](docs/mcp-and-skills.md)

## Agent Skills

- [HPC User Skill](skills/hpc-user/SKILL.md)
- [HPC Admin Skill](skills/hpc-admin/SKILL.md)
