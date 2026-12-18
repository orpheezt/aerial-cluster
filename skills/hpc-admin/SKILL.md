---
name: hpc-admin
description: Operate and maintain an aerial-cluster HPC environment and its observability stack. Use for deploying or scaling nodes, checking cluster health, managing users and workshops, and sharing read-only dashboards.
---

# HPC Admin Workflow

## Rules

- Always edit `clusty.toml` and run `clusty up` or `clusty render`—never hand-edit generated files or `slurm.conf`.
- Confirm with the user before running destructive operations (`clusty down --destroy`, `--purge-home`).
- Run `clusty` from the repo root (or set `CLUSTY_ROOT`).

## MCP (`clusty-mcp --mode admin`)

- **Tools**: `cluster_status`, `cluster_users`, `slurm_info`, `slurm_queue`, `slurm_accounting`
- **Resources**: `aerial://config`, `aerial://slurm/partitions`
- **Prompt**: `cluster_health_audit`

## Cluster Lifecycle & Scaling

```bash
clusty init                     # generate clusty.toml from defaults
clusty up --with-obs            # provision VMs, configure Slurm, start observability
clusty status                   # show VM, Tailscale, Slurm, and observability status
clusty verify                   # check PQC SSH hardening, firewall, and Slurm health
clusty ssh gateway              # SSH into gateway, controller, or compute nodes
clusty down                     # shut down VMs cleanly; add --destroy to remove them
```

To scale compute nodes **up**, edit `[nodes.compute]` in `clusty.toml` and re-run `clusty up --with-obs`. To scale **down**, drain the node first (`clusty ssh controller -- sudo scontrol update NodeName=<node> State=DRAIN Reason="scale-down"`), edit `[nodes.compute]`, re-run `clusty up --with-obs` to update Slurm/Alloy, and then manually undefine the removed VM and delete its `.qcow2` overlay with `virsh`.

> Note: `clusty down --destroy` tears down VMs and the libvirt network, but does not stop the local observability pod (`clusty obs down`).

## Observability

```bash
clusty obs up | status | down   # manage the local observability stack
clusty obs logs alloy           # inspect logs for alloy, prometheus, loki, or grafana
```

On hosts with `firewalld` active, `clusty obs up` automatically opens `<observability.syslog_port>/tcp` (default `1515/tcp`) on the `libvirt` zone for VM syslog traffic. On hosts using UFW instead of `firewalld`, allow `<observability.syslog_port>/tcp` on the libvirt bridge (`virbr-aerial`).

Observability supports three modes in `clusty.toml`: `standalone` (local Podman pod), `external` (existing Prometheus/Loki/Grafana with `external_grafana_secret`), and `disabled`.

## Users, Workshops & Sharing

```bash
# Connect gateway to Tailscale for external SSH access
clusty ssh gateway -- sudo tailscale up --ssh=false --hostname=aerial-gateway --advertise-tags=tag:homelab

# Manage individual users
clusty users add alice --pubkey-file ~/keys/alice.pub --account friends
clusty users list
clusty users remove alice       # add --purge-home to delete home and workspace

# Manage workshop batches (directory of <username>.pub files)
clusty users workshop-init --keys-dir ./keys
clusty users workshop-clean --keys-dir ./keys --purge-home

# Toggle the read-only Grafana dashboard
clusty share dashboard enable | status | disable
```
