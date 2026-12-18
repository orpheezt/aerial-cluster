# aerial-cluster

Deploy and manage a minimal Slurm research HPC cluster with observability from a single `clusty.toml`.

## Prerequisites

- Linux host with KVM/libvirt (`virsh`, `virt-install`), `podman`, `ansible-playbook`, and `uv` (Python `>=3.15`)
- Ansible collections: `ansible-galaxy collection install -r iac/requirements.yml`
- An Ubuntu 26.04 (Resolute) amd64 cloud image (required for OpenSSL 3.5 PQC, OpenSSH 9.9+, and Slurm 25.11)

## Install

```bash
uv tool install -e ./control/packages/clusty-cli
# Optional standalone MCP server entry point:
uv tool install -e ./control/packages/clusty-mcp
```

Or run without installing globally via `uv run --directory control clusty`.

## Quickstart

```bash
clusty init
# Edit clusty.toml and set cluster.base_image to your Ubuntu 26.04 cloud image path
# (see clusty.toml.example for all options)
clusty up --with-obs
clusty status
clusty verify
```

## Documentation

- [Architecture](docs/architecture.md)
- [Tailscale](docs/tailscale.md)
- [Standalone Ansible & Roles (`iac/`)](iac/README.md)
- [Sharing & Workshops](docs/sharing.md)
- [MCP & Agent Skills](docs/mcp-and-skills.md)

## Agent Skills

- [HPC User Skill](skills/hpc-user/SKILL.md)
- [HPC Admin Skill](skills/hpc-admin/SKILL.md)
