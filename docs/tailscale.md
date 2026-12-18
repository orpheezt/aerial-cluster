# Tailscale

`aerial-cluster` uses Tailscale to expose only the `gateway` node over a private WireGuard mesh, while keeping `controller` and `compute` nodes isolated on the internal cluster network (`10.43.0.0/24`).

## How We Use It

- **Gateway-only access**: Only `aerial-gateway` joins your tailnet. Compute and controller nodes are never added to Tailscale.
- **WireGuard + PQC OpenSSH (`--ssh=false`)**: Tailscale SSH is disabled so the gateway's hardened OpenSSH server handles login on port 22 over `tailscale0` (preserving post-quantum key exchange and per-user SSH keys managed by `clusty users`).
- **Single-machine sharing**: Collaborators and workshop attendees get access via Tailscale machine sharing on `aerial-gateway`—no per-user ACL edits needed. See [Sharing & Workshops](sharing.md).
- **Optional Grafana HTTPS**: On the host, `tailscale serve` can publish local Grafana (`127.0.0.1:3010`) for read-only dashboard sharing.
- **Health checks**: `clusty status` (and the `cluster_status` MCP tool) inspect `tailscale status --json` on the gateway.

## Tailnet Policy (`tagOwners`)

By default, `aerial-cluster` advertises `tag:homelab` when joining the gateway (`--advertise-tags=tag:homelab`). Tailscale requires every advertised tag to be defined in your tailnet policy (**Tailscale Admin Console → Access controls**), otherwise `tailscale up` will fail.

Add `tagOwners` to your tailnet policy:

```json
{
  "tagOwners": {
    "tag:homelab": ["autogroup:admin"]
  }
}
```

> Using a tag marks the gateway as a server node (key expiry is disabled automatically for tagged nodes) rather than tying it to a personal user identity. If you prefer an untagged, user-owned device instead, set `tags = []` in `clusty.toml`.

## Configuration

### `clusty.toml`

```toml
[gateway_access]
hostname = "aerial-gateway"
tags = ["tag:homelab"]
```

- `hostname` — Tailscale machine name (`--hostname`).
- `tags` — List of ACL tags passed to `--advertise-tags`. Must match `tagOwners` in your tailnet policy (or `[]` to disable tags).

### Standalone Ansible (`iac/`)

When running `iac/site.yml` directly, the `tailscale_gateway` role reads these variables (defaults in `iac/inventory/group_vars/all.yml`):

| Variable | Default | Purpose |
|---|---|---|
| `tailscale_hostname` | `aerial-gateway` | Machine hostname on the tailnet |
| `tailscale_tags` | `["tag:homelab"]` | Tags passed to `--advertise-tags` |
| `tailscale_ssh_enabled` | `false` | Keep `false` to use PQC OpenSSH on port 22 |
| `tailscale_authkey` | `""` | Optional auth key override |
| `tailscale_authkey_file` | `.state/tailscale.key` | Optional file containing an auth key |
| `tailscale_manage_firewall` | `true` | Allow TCP 22 inbound on `tailscale0` in UFW |

## Authenticating the Gateway

The `tailscale_gateway` role checks for an auth key in this order:

1. `tailscale_authkey` Ansible variable
2. `TS_AUTHKEY` environment variable
3. `.state/tailscale.key` file on the control host

Create an auth key in **Tailscale Admin Console → Settings → Keys** with the matching tag (`tag:homelab`) attached, then run:

```bash
export TS_AUTHKEY="tskey-auth-..."
clusty up
```

If no auth key is provided, `clusty up` still installs and starts `tailscaled` on the gateway. Authenticate interactively afterward:

```bash
clusty ssh gateway -- sudo tailscale up --ssh=false --hostname=aerial-gateway --advertise-tags=tag:homelab
```

Verify the connection anytime with `clusty status`.
