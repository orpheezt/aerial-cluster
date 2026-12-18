import shutil
import subprocess
import time
import urllib.request

from pydantic import BaseModel, ConfigDict

from clusty_core.config import ClusterContext, ClustyConfig, ObservabilityMode
from clusty_core.render import render_all
from clusty_core.runner import run_cmd

VALID_OBS_CONTAINERS = frozenset({"alloy", "prometheus", "loki", "grafana"})


class ObsStatus(BaseModel):
    model_config = ConfigDict(frozen=True)

    mode: ObservabilityMode
    pod_name: str
    pod_state: str
    prometheus_ready: bool
    loki_ready: bool
    grafana_ready: bool
    grafana_url: str
    prometheus_url: str
    loki_url: str


def _pod_name(config: ClustyConfig) -> str:
    return f"{config.cluster.name}-obs"


def _http_ok(url: str, timeout: float = 2.0) -> bool:
    if not url.startswith(("http://", "https://")):
        return False
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
            return 200 <= resp.status < 300
    except OSError:
        return False


def _wait_for_http_ok(url: str, *, timeout: float = 30.0, interval: float = 0.5) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        if _http_ok(url):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(interval)


def syslog_firewall_open(port: int) -> bool | None:
    if shutil.which("firewall-cmd") is None:
        return None
    state = run_cmd(["firewall-cmd", "--state"], capture=True, check=False, timeout=5)
    if state.returncode != 0:
        return None
    query = run_cmd(
        ["firewall-cmd", "--zone=libvirt", f"--query-port={port}/tcp"],
        capture=True,
        check=False,
        timeout=5,
    )
    return query.returncode == 0


def ensure_syslog_firewall(port: int) -> bool:
    if syslog_firewall_open(port) is False:
        run_cmd(
            ["sudo", "firewall-cmd", "--zone=libvirt", f"--add-port={port}/tcp", "--permanent"],
            capture=False,
            check=True,
        )
        run_cmd(["sudo", "firewall-cmd", "--reload"], capture=False, check=True)
        return True
    return False


def obs_up(
    ctx: ClusterContext,
    *,
    open_firewall: bool = True,
    wait_ready: bool = True,
    ready_timeout: float = 30.0,
) -> None:
    if ctx.config.observability.mode is not ObservabilityMode.STANDALONE:
        msg = (
            f"Observability mode is '{ctx.config.observability.mode}'. "
            "Set observability.mode = 'standalone' in clusty.toml to run the local Podman pod."
        )
        raise RuntimeError(msg)

    render_all(ctx)
    for sub in ("prometheus", "loki", "alloy", "grafana"):
        (ctx.paths.obs_data_dir / sub).mkdir(parents=True, exist_ok=True)

    run_cmd(
        ["podman", "kube", "play", "--replace", str(ctx.paths.pod_manifest_file)],
        capture=False,
        check=True,
    )
    if open_firewall:
        ensure_syslog_firewall(ctx.config.observability.syslog_port)
    if wait_ready:
        _wait_for_http_ok(
            f"{ctx.config.observability.grafana_local_url}/api/health",
            timeout=ready_timeout,
        )


def obs_down(ctx: ClusterContext) -> bool:
    if ctx.config.observability.mode is not ObservabilityMode.STANDALONE:
        return False
    if ctx.paths.pod_manifest_file.is_file():
        run_cmd(
            ["podman", "kube", "down", str(ctx.paths.pod_manifest_file)],
            capture=False,
            check=False,
        )
    else:
        run_cmd(["podman", "pod", "rm", "-f", _pod_name(ctx.config)], capture=False, check=False)
    return True


def obs_status(config: ClustyConfig) -> ObsStatus:
    pod = _pod_name(config)
    obs = config.observability

    match obs.mode:
        case ObservabilityMode.STANDALONE:
            try:
                proc = run_cmd(
                    ["podman", "pod", "inspect", "--format", "{{.State}}", pod],
                    capture=True,
                    check=False,
                    timeout=5,
                )
                pod_state = proc.stdout.strip() if proc.returncode == 0 else "not created"
            except FileNotFoundError, subprocess.TimeoutExpired:
                pod_state = "unavailable"
        case ObservabilityMode.EXTERNAL:
            pod_state = "external"
        case ObservabilityMode.DISABLED:
            pod_state = "disabled"

    if obs.mode is ObservabilityMode.DISABLED:
        prom_ok = loki_ok = grafana_ok = False
    else:
        prom_ok = _http_ok(f"{obs.prometheus_local_url}/-/ready")
        loki_ok = _http_ok(f"{obs.loki_local_url}/ready")
        grafana_ok = _http_ok(f"{obs.grafana_local_url}/api/health")

    return ObsStatus(
        mode=obs.mode,
        pod_name=pod,
        pod_state=pod_state,
        prometheus_ready=prom_ok,
        loki_ready=loki_ok,
        grafana_ready=grafana_ok,
        grafana_url=obs.grafana_root_url,
        prometheus_url=obs.prometheus_local_url,
        loki_url=obs.loki_local_url,
    )


def obs_logs(config: ClustyConfig, container: str = "alloy", tail: int = 50) -> str:
    if container not in VALID_OBS_CONTAINERS:
        valid = ", ".join(sorted(VALID_OBS_CONTAINERS))
        msg = f"Unknown observability container '{container}'. Expected one of: {valid}"
        raise ValueError(msg)
    if tail < 1:
        msg = f"tail must be >= 1, got {tail}."
        raise ValueError(msg)
    cname = f"{_pod_name(config)}-{container}"
    proc = run_cmd(
        ["podman", "logs", "--tail", str(tail), cname],
        capture=True,
        check=False,
        timeout=15,
    )
    return (proc.stdout + proc.stderr).strip()
