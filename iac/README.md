# Ansible IaC (`iac/`)

Standalone Ansible playbooks and reusable roles for deploying a Slurm HPC cluster.

## Setup

```bash
cd iac && ansible-galaxy collection install -r requirements.yml
```

## Usage

### Libvirt VMs

Edit `inventory/hosts.yml` and `inventory/group_vars/all.yml`, then run:

```bash
ansible-playbook provision.yml  # create the libvirt pool, network, and cloud-init VMs
ansible-playbook site.yml       # configure Slurm, NFS, hardening, toolchain, and Tailscale
ansible-playbook destroy.yml    # tear down VMs, overlay disks, and virtual network (keeps base image)
```

### Existing Hosts

Define `gateway`, `controller`, and `compute` under `cluster` in your inventory:

```yaml
all:
  vars:
    cluster_name: mylab
    cluster_domain: mylab.internal
    cluster_cidr: 192.168.50.0/24
  children:
    cluster:
      vars:
        ansible_user: ubuntu
        ansible_become: true
      children:
        gateway:
          hosts:
            gw01:
              ansible_host: 192.168.50.10
        controller:
          hosts:
            ctrl01:
              ansible_host: 192.168.50.11
        compute:
          hosts:
            c01:
              ansible_host: 192.168.50.21
```

```bash
ansible-playbook -i hosts.yml site.yml
```

Set `cluster_manage_firewall: false` to manage firewalls externally, or pass your own `slurm_db_password` with `cluster_secrets_generate_db_password: false`.

### Reuse Roles

Point `roles_path` at `iac/roles`, then use any role in your own playbook.

```ini
# ansible.cfg
[defaults]
roles_path = /path/to/aerial-cluster/iac/roles:roles
```

```yaml
- hosts: compute
  become: true
  roles:
    - pqc_hardening
    - role: slurm_compute
      slurm_controller_host: ctrl01
      slurm_network_cidr: 192.168.50.0/24
```

## Roles

| Role | Target | Purpose |
|---|---|---|
| `libvirt_cluster` | `localhost` | Provision and destroy libvirt VMs |
| `cluster_secrets` | `localhost` | Generate Slurm keys and SSH credentials |
| `base_node` | `cluster` | Base packages, `/etc/hosts`, time sync |
| `pqc_hardening` | `cluster` | Kernel hardening and post-quantum SSH/TLS |
| `firewall_ufw` | `cluster` | Host firewall rules via UFW |
| `observability_agent` | `cluster` | Node metrics and optional syslog forwarding |
| `nfs_server` | `controller` | Export `/shared` and `/home` over NFS |
| `nfs_client` | `gateway, compute` | Mount `/shared` and `/home` over NFS |
| `slurm_common` | `cluster` | Shared Slurm user and auth key |
| `slurm_controller` | `controller` | Slurm scheduler, accounting DB, metrics |
| `slurm_compute` | `compute` | Configless Slurm compute daemon |
| `slurm_gateway` | `gateway` | Slurm client and submission gateway |
| `hpc_toolchain` | `cluster` | Compilers, MPI, Lmod modules, `uv` |
| `tailscale_gateway` | `gateway` | Tailscale VPN access for gateway |
