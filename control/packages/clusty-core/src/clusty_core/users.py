import re
import shlex
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from clusty_core.config import ClusterContext

RESERVED_USERS = frozenset(
    {"root", "hpc", "slurm", "ubuntu", "admin", "daemon", "nobody", "www-data"}
)
USERNAME_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
ACCOUNT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
PUBKEY_PREFIXES = (
    "ssh-ed25519 ",
    "sk-ssh-ed25519@openssh.com ",
    "ecdsa-sha2-nistp256 ",
    "ecdsa-sha2-nistp384 ",
    "ecdsa-sha2-nistp521 ",
    "ssh-rsa ",
)
MIN_UID = 2100


class ClusterUserRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    username: str
    uid: int
    account: str
    max_tres: str
    max_jobs: str
    active_jobs: int


def validate_username(username: str, *, extra_reserved: Iterable[str] = ()) -> str:
    if username in RESERVED_USERS or username in extra_reserved:
        msg = f"Username '{username}' is reserved."
        raise ValueError(msg)
    if not USERNAME_RE.match(username):
        msg = (
            f"Invalid username '{username}'. Use 2-32 lowercase letters, digits, '-' or '_', "
            "starting with a letter."
        )
        raise ValueError(msg)
    return username


def validate_account(account: str) -> str:
    if not ACCOUNT_RE.fullmatch(account):
        msg = (
            f"Invalid Slurm account '{account}'. Use 1-32 lowercase letters, digits, '-' or '_', "
            "starting with a letter."
        )
        raise ValueError(msg)
    return account


def resolve_pubkeys(pubkey: str | None = None, pubkey_file: Path | None = None) -> list[str]:
    raw = ""
    if pubkey:
        raw = pubkey.strip()
    elif pubkey_file is not None:
        p = pubkey_file.expanduser()
        if not p.is_file():
            msg = f"Public key file not found: {p}"
            raise FileNotFoundError(msg)
        raw = p.read_text(encoding="utf-8").strip()
    else:
        msg = "Provide either pubkey or pubkey_file."
        raise ValueError(msg)

    lines = [
        line.strip()
        for line in raw.splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]
    if not lines or any(not line.startswith(PUBKEY_PREFIXES) for line in lines):
        msg = (
            "Invalid SSH public key (expected lines starting with "
            "ssh-ed25519, ecdsa-sha2-*, or ssh-rsa)."
        )
        raise ValueError(msg)
    return lines


def resolve_pubkey(pubkey: str | None = None, pubkey_file: Path | None = None) -> str:
    keys = resolve_pubkeys(pubkey=pubkey, pubkey_file=pubkey_file)
    if len(keys) != 1:
        msg = (
            "Invalid SSH public key (expected single line starting with "
            "ssh-ed25519, ecdsa-sha2-*, or ssh-rsa)."
        )
        raise ValueError(msg)
    return keys[0]


def format_slurm_mem(mem: str) -> str:
    m = mem.strip().upper()
    if re.fullmatch(r"\d+[KMGT]?", m):
        return m
    msg = f"Invalid memory specification '{mem}'. Examples: 2G, 4096M, 8G."
    raise ValueError(msg)


def parse_keys_dir(path: Path) -> list[tuple[str, list[str]]]:
    p = path.expanduser()
    if not p.exists():
        msg = f"Keys directory not found: {p}"
        raise FileNotFoundError(msg)
    if not p.is_dir():
        msg = f"Not a directory: {p}"
        raise NotADirectoryError(msg)

    entries: list[tuple[str, list[str]]] = []
    for key_file in sorted(p.glob("*.pub")):
        if not key_file.is_file():
            continue
        uname = validate_username(key_file.stem)
        entries.append((uname, resolve_pubkeys(pubkey_file=key_file)))
    return entries


def _allocate_uid(ctx: ClusterContext, username: str) -> int:
    proc = ctx.controller_ssh(f"id -u {shlex.quote(username)} 2>/dev/null || true")
    existing = proc.stdout.strip()
    if existing.isdigit():
        return int(existing)

    ids_out = ctx.controller_ssh(
        f"awk -F: '$3 >= {MIN_UID} && $3 < 60000 {{print $3}}' /etc/passwd /etc/group"
    ).stdout
    used = {int(line) for line in ids_out.splitlines() if line.strip().isdigit()}
    used.add(ctx.config.cluster.admin_uid)
    uid = MIN_UID
    while uid in used:
        uid += 1
    if uid >= 60000:
        msg = "No available UIDs remaining in range 2100..59999."
        raise RuntimeError(msg)
    return uid


def _ensure_linux_user_script(quoted_user: str, uid: int, *, create_home: bool) -> str:
    home_flag = "-m" if create_home else "-M"
    return f"""if ! getent group {quoted_user} >/dev/null; then
  sudo groupadd -g {uid} {quoted_user}
fi
if ! id {quoted_user} >/dev/null 2>&1; then
  sudo useradd {home_flag} -u {uid} -g {uid} -s /bin/bash {quoted_user}
  sudo passwd -l {quoted_user} >/dev/null 2>&1 || true
fi"""


def _delete_linux_user_script(quoted_user: str, *, purge_home: bool = False) -> str:
    lines = [
        "set -euo pipefail",
        f"if id {quoted_user} >/dev/null 2>&1; then",
        f"  sudo pkill -u {quoted_user} 2>/dev/null || true",
        f"  sudo userdel {quoted_user} 2>/dev/null || true",
        "fi",
        f"if getent group {quoted_user} >/dev/null; then",
        f"  sudo groupdel {quoted_user} 2>/dev/null || true",
        "fi",
    ]
    if purge_home:
        lines.append(f"sudo rm -rf /home/{quoted_user} /shared/workspaces/{quoted_user}")
    return "\n".join(lines) + "\n"


def add_user(
    ctx: ClusterContext,
    *,
    username: str,
    pubkey: str | Sequence[str],
    cpus: int = 4,
    mem: str = "4G",
    max_jobs: int = 4,
    account: str = "workshop",
) -> ClusterUserRecord:
    validate_username(username, extra_reserved=(ctx.config.cluster.admin_user,))
    validate_account(account)
    if cpus < 1:
        msg = f"cpus must be >= 1, got {cpus}."
        raise ValueError(msg)
    if max_jobs < 1:
        msg = f"max_jobs must be >= 1, got {max_jobs}."
        raise ValueError(msg)
    if isinstance(pubkey, str):
        clean_keys = resolve_pubkeys(pubkey=pubkey)
    else:
        clean_keys = [k for raw in pubkey for k in resolve_pubkeys(pubkey=raw)]
        if not clean_keys:
            msg = "Provide at least one SSH public key."
            raise ValueError(msg)
    mem_val = format_slurm_mem(mem)
    uid = _allocate_uid(ctx, username)

    u = shlex.quote(username)
    acc = shlex.quote(account)
    key_lines = "\n".join(f"  printf '%s\\n' {shlex.quote(k)}" for k in clean_keys)
    cluster_name = ctx.config.cluster.name
    key_comment = shlex.quote(f"{username}@{cluster_name}")
    acc_desc = shlex.quote(f"HPC {account} account")
    acc_org = shlex.quote(cluster_name)

    ctrl_script = f"""set -euo pipefail
{_ensure_linux_user_script(u, uid, create_home=True)}
sudo install -d -m 0755 -o root -g root /shared/workspaces
sudo install -d -m 0700 -o {u} -g {u} /home/{u}/.ssh
sudo install -d -m 0700 -o {u} -g {u} /shared/workspaces/{u}

if [ ! -f /home/{u}/.ssh/id_ed25519 ]; then
  sudo -u {u} ssh-keygen -t ed25519 -N '' -C {key_comment} \
    -f /home/{u}/.ssh/id_ed25519 >/dev/null
fi

internal_pub="$(sudo cat /home/{u}/.ssh/id_ed25519.pub)"
{{
{key_lines}
  printf '%s\\n' "$internal_pub"
}} | sudo tee /home/{u}/.ssh/authorized_keys >/dev/null
sudo chown {u}:{u} /home/{u}/.ssh/authorized_keys
sudo chmod 0600 /home/{u}/.ssh/authorized_keys

if ! sudo sacctmgr -n -P list account format=Account | grep -Fqx -- {acc}; then
  sudo sacctmgr -i add account {acc} \
    Description={acc_desc} Organization={acc_org} >/dev/null
fi
if ! sudo sacctmgr -n -P list user format=User | grep -Fqx -- {u}; then
  sudo sacctmgr -i add user {u} DefaultAccount={acc} >/dev/null
fi
sudo sacctmgr -i modify user {u} set MaxTRES=cpu={cpus},mem={mem_val} MaxJobs={max_jobs} >/dev/null
"""
    ctx.controller_ssh("bash -s", stdin_data=ctrl_script)

    node_script = f"set -euo pipefail\n{_ensure_linux_user_script(u, uid, create_home=False)}\n"
    for node in (ctx.config.gateway_node, *ctx.config.compute_nodes):
        ctx.ssh(node.ip, "bash -s", stdin_data=node_script)

    return ClusterUserRecord(
        username=username,
        uid=uid,
        account=account,
        max_tres=f"cpu={cpus},mem={mem_val}",
        max_jobs=str(max_jobs),
        active_jobs=0,
    )


def remove_user(
    ctx: ClusterContext,
    *,
    username: str,
    purge_home: bool = False,
) -> None:
    validate_username(username, extra_reserved=(ctx.config.cluster.admin_user,))
    u = shlex.quote(username)

    ctrl_pre = f"""set -euo pipefail
sudo scancel -u {u} 2>/dev/null || true
if sudo sacctmgr -n -P list user format=User | grep -Fqx -- {u}; then
  sudo sacctmgr -i delete user {u} >/dev/null
fi
"""
    ctx.controller_ssh("bash -s", stdin_data=ctrl_pre)

    node_rm = _delete_linux_user_script(u)
    for node in (ctx.config.gateway_node, *ctx.config.compute_nodes):
        ctx.ssh(node.ip, "bash -s", stdin_data=node_rm)

    ctrl_rm = _delete_linux_user_script(u, purge_home=purge_home)
    ctx.controller_ssh("bash -s", stdin_data=ctrl_rm)


def list_users(ctx: ClusterContext) -> list[ClusterUserRecord]:
    passwd_out = ctx.controller_ssh(
        f"awk -F: '$3 >= {MIN_UID} && $3 < 60000 {{print $1, $3}}' /etc/passwd"
    ).stdout

    admin_user = ctx.config.cluster.admin_user
    users: list[tuple[str, int]] = []
    for line in passwd_out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].isdigit() and parts[0] != admin_user:
            users.append((parts[0], int(parts[1])))
    if not users:
        return []

    assoc_out = ctx.controller_ssh(
        "sudo sacctmgr -n -P list assoc format=User,Account,MaxTRES,MaxJobs "
        "| awk -F'|' '$1 != \"\"'"
    ).stdout
    assoc_map: dict[str, tuple[str, str, str]] = {}
    for line in assoc_out.splitlines():
        parts = line.split("|")
        if len(parts) >= 4:
            assoc_map[parts[0]] = (parts[1] or "-", parts[2] or "-", parts[3] or "-")

    jobs_out = ctx.controller_ssh("squeue -h -o '%u' 2>/dev/null || true").stdout
    job_counts = Counter(u for line in jobs_out.splitlines() if (u := line.strip()))

    records: list[ClusterUserRecord] = []
    for uname, uid in sorted(users, key=lambda pair: pair[1]):
        acc, tres, mjobs = assoc_map.get(uname, ("-", "-", "-"))
        records.append(
            ClusterUserRecord(
                username=uname,
                uid=uid,
                account=acc,
                max_tres=tres,
                max_jobs=mjobs,
                active_jobs=job_counts.get(uname, 0),
            )
        )
    return records
