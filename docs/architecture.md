# Architecture

Edit `clusty.toml` to define your cluster, then run `clusty up`. One file drives the VMs, Slurm, and optional local observability (`clusty obs up`).

## Diagrams

### Cluster & Observability Architecture

```mermaid
---
config:
  flowchart:
    rankSpacing: 80
    nodeSpacing: 50
    padding: 16
---
flowchart LR
    Users("<b>Users</b><br/>Tailscale&nbsp;+&nbsp;SSH")
    Operator("<b>Operator</b><br/>clusty&nbsp;CLI,&nbsp;MCP")

    subgraph Cluster["Cluster (Libvirt VMs)"]
        direction LR
        Gateway("<b>Gateway</b><br/>Login,&nbsp;Slurm&nbsp;CLI")
        Controller("<b>Controller</b><br/>Scheduler,&nbsp;NFS")
        Compute("<b>Compute</b><br/>Worker&nbsp;nodes")

        Gateway -->|"Submit"| Controller
        Controller <-->|"Slurm & NFS"| Compute
    end

    subgraph Obs["Observability (Podman)"]
        direction LR
        Alloy("<b>Alloy</b><br/>Collect")
        Prometheus("<b>Prometheus</b><br/>Metrics")
        Loki("<b>Loki</b><br/>Logs")
        Grafana("<b>Grafana</b><br/>Dashboards")

        Alloy -->|"Metrics"| Prometheus
        Alloy -->|"Logs"| Loki
        Prometheus --> Grafana
        Loki --> Grafana
    end

    Users -->|"SSH"| Gateway
    Operator -->|"Provision & manage"| Cluster
    Cluster -.->|"Metrics & logs"| Alloy

    classDef entry fill:#f1f5f9,stroke:#64748b,color:#1e293b,stroke-width:1.5px
    classDef gateway fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:1.5px
    classDef controller fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e,stroke-width:1.5px
    classDef compute fill:#d1fae5,stroke:#059669,color:#064e3b,stroke-width:1.5px
    classDef obs fill:#eef2ff,stroke:#6366f1,color:#312e81,stroke-width:1.5px

    class Users,Operator entry
    class Gateway gateway
    class Controller controller
    class Compute compute
    class Alloy,Prometheus,Loki,Grafana obs

    style Cluster fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.5px,color:#334155,rx:10,ry:10
    style Obs fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.5px,color:#334155,rx:10,ry:10
```

### Slurm Job & Metrics Flow

```mermaid
---
config:
  flowchart:
    rankSpacing: 80
    nodeSpacing: 50
    padding: 16
---
flowchart LR
    Gateway("<b>Gateway</b><br/>Submit,&nbsp;auth")
    Controller("<b>Controller</b><br/>Schedule,&nbsp;config")
    Compute("<b>Compute</b><br/>Run&nbsp;workloads")
    Accounting("<b>Accounting</b><br/>slurmdbd,&nbsp;MariaDB")
    Observability("<b>Observability</b><br/>Alloy,&nbsp;Grafana")

    Gateway -->|"Submit"| Controller
    Controller <--->|"Config & jobs"| Compute
    Controller --->|"Job history"| Accounting
    Observability -.->|"OpenMetrics"| Controller

    classDef gateway fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:1.5px
    classDef controller fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e,stroke-width:1.5px
    classDef compute fill:#d1fae5,stroke:#059669,color:#064e3b,stroke-width:1.5px
    classDef accounting fill:#f1f5f9,stroke:#64748b,color:#1e293b,stroke-width:1.5px
    classDef obs fill:#eef2ff,stroke:#6366f1,color:#312e81,stroke-width:1.5px

    class Gateway gateway
    class Controller controller
    class Compute compute
    class Accounting accounting
    class Observability obs
```

### Orchestration Flow

```mermaid
---
config:
  flowchart:
    rankSpacing: 80
    nodeSpacing: 50
    padding: 16
---
flowchart TB
    Config("<b>clusty.toml</b><br/>Cluster&nbsp;definition")
    Generated("<b>Generated&nbsp;files</b><br/>Inventory,&nbsp;vars,&nbsp;pod")

    subgraph Provision["1. Provision (provision.yml)"]
        direction LR
        Libvirt("<b>Libvirt</b><br/>Pool,&nbsp;net,&nbsp;qcow2&nbsp;overlays")
        CloudInit("<b>cloud-init</b><br/>Boot&nbsp;VMs,&nbsp;SSH&nbsp;keys")

        Libvirt -->|"virt-install"| CloudInit
    end

    subgraph Configure["2. Configure (site.yml)"]
        direction LR
        Base("<b>All&nbsp;nodes</b><br/>PQC,&nbsp;UFW,&nbsp;agents")
        Ctrl("<b>Controller</b><br/>Slurm,&nbsp;MariaDB,&nbsp;NFS")
        Workers("<b>Gateway&nbsp;&amp;&nbsp;Compute</b><br/>Mounts,&nbsp;toolchain,&nbsp;Tailscale")

        Base -->|"Next"| Ctrl
        Ctrl -->|"Configless"| Workers
    end

    subgraph ObsFlow["3. Observability (clusty obs up)"]
        direction LR
        Podman("<b>Podman&nbsp;pod</b><br/>Alloy,&nbsp;Prom,&nbsp;Loki,&nbsp;Grafana")
        FW("<b>Host&nbsp;firewall</b><br/>Allow&nbsp;VM&nbsp;syslog")

        Podman -->|"If needed"| FW
    end

    Config -->|"clusty render"| Generated
    Generated -->|"provision"| Provision
    CloudInit -->|"SSH ready"| Configure
    Generated -.->|"--with-obs"| ObsFlow

    classDef input fill:#f1f5f9,stroke:#64748b,color:#1e293b,stroke-width:1.5px
    classDef provision fill:#fef3c7,stroke:#d97706,color:#78350f,stroke-width:1.5px
    classDef configure fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e,stroke-width:1.5px
    classDef workers fill:#d1fae5,stroke:#059669,color:#064e3b,stroke-width:1.5px
    classDef obs fill:#eef2ff,stroke:#6366f1,color:#312e81,stroke-width:1.5px

    class Config,Generated input
    class Libvirt,CloudInit provision
    class Base,Ctrl configure
    class Workers workers
    class Podman,FW obs

    style Provision fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.5px,color:#334155,rx:10,ry:10
    style Configure fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.5px,color:#334155,rx:10,ry:10
    style ObsFlow fill:#f8fafc,stroke:#cbd5e1,stroke-width:1.5px,color:#334155,rx:10,ry:10
```

## Nodes

| Node | Role | Defaults |
|---|---|---|
| `gateway` (`10.43.0.10`) | Tailscale login & job submission | 2 vCPU, 2 GB RAM, 20 GB disk |
| `controller` (`10.43.0.11`) | Slurm scheduler & shared storage | 2 vCPU, 2 GB RAM, 30 GB disk |
| `node01..N` (`10.43.0.21+`) | Compute workers | 4 vCPU, 8 GB RAM, 20 GB disk |

## Core Stack

| Layer | Tool | Role |
|---|---|---|
| Scheduler | Slurm | Schedules jobs, tracks usage, and exports cluster metrics |
| Storage | NFS | Shares `/home` and `/shared` across every node |
| Access | Tailscale | Private WireGuard access with post-quantum SSH |
| Observability | Podman pod | Local metrics, logs, and Grafana dashboards |
| Infrastructure | `iac/` | Standalone Ansible project with 14 reusable building-block roles (works with or without `clusty`; see [iac/README.md](../iac/README.md)) |
| Control plane | `control/` | Python CLI and MCP server wrapping `iac/` and runtime cluster operations |

## Commands

| Command | What it does |
|---|---|
| `clusty init` | Create `clusty.toml` with default settings |
| `clusty render` | Build cluster and observability configs |
| `clusty up` | Create VMs and configure the cluster |
| `clusty down` | Stop or remove cluster VMs |
| `clusty status` | Show VM, Tailscale, Slurm, and monitoring health |
| `clusty verify` | Verify PQC SSH/TLS, Slurm auth key, UFW, and OpenMetrics |
| `clusty ssh` | Open SSH or run a command on a node |
| `clusty obs` | Start, stop, or check local observability |
| `clusty users` | Add, list, remove, or batch-create users |
| `clusty share dashboard` | Turn the read-only Grafana link on or off |
| `clusty mcp` | Run the MCP server for AI agents |
