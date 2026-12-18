# Sharing & Workshops

Remote access uses Tailscale: WireGuard with post-quantum OpenSSH on port 22. Adding or removing people never requires Tailscale ACL edits.

## 1. Share the gateway

Connect `aerial-gateway` to your tailnet with Tailscale SSH off so OpenSSH handles login:

```bash
export TS_AUTHKEY="tskey-auth-..." && clusty up
# Or join later: clusty ssh gateway -- sudo tailscale up --ssh=false --hostname=aerial-gateway --advertise-tags=tag:homelab
```

In the Tailscale Admin Console, open `aerial-gateway` and click **Share...** to send invites. Recipients can reach only `aerial-gateway`.

## 2. Add a user or workshop keys directory

Add one person with CPU, memory, and job limits:

```bash
clusty users add alice --pubkey-file ~/keys/alice_ed25519.pub --cpus 4 --mem 4G --max-jobs 4 --account research
```

For a workshop, place one `<username>.pub` file per attendee in a directory (each file may contain one or more SSH public keys) and create their accounts together:

```text
keys/
├── ws-alice.pub
└── ws-bob.pub
```
```bash
clusty users workshop-init --keys-dir ./keys
```

Check accounts and quotas anytime with `clusty users list`.

## 3. Share read-only Grafana

Publish Grafana over Tailscale HTTPS, set `observability.grafana_root_url` in `clusty.toml` to that URL, then enable the read-only link:

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:3010
clusty obs up && clusty share dashboard enable
```

## 4. Clean up

Turn off the public dashboard, stop serving Grafana over Tailscale, remove temporary accounts, and revoke the `aerial-gateway` invites in Tailscale:

```bash
clusty share dashboard disable
tailscale serve --https=8443 off
clusty users workshop-clean --keys-dir ./keys --purge-home
# Single user: clusty users remove alice --purge-home
```

## 5. Message to send participants

```text
1. Accept your Tailscale invite to aerial-gateway.
2. Connect: ssh <your-username>@aerial-gateway
3. Check the cluster and submit a job:
   sinfo && module avail
   cd /shared/workspaces/$USER
   sbatch my_job.sbatch && squeue -u $USER
```
