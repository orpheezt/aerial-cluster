import base64
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any

from clusty_core.config import ClusterContext, ClustyConfig, ObservabilityMode
from clusty_core.runner import run_cmd

HPC_DASHBOARD_UID = "hpc-slurm"
PUBLIC_DASHBOARD_API_PATH = f"/api/dashboards/uid/{HPC_DASHBOARD_UID}/public-dashboards"


@dataclass(frozen=True, slots=True)
class PublicDashboardState:
    enabled: bool
    share_url: str | None
    public_uid: str | None


def _share_url(config: ClustyConfig, token: str) -> str:
    base_url = config.observability.grafana_root_url.rstrip("/")
    return f"{base_url}/public-dashboards/{token}"


def _get_grafana_password(ctx: ClusterContext) -> str:
    obs = ctx.config.observability
    if obs.mode is ObservabilityMode.EXTERNAL and obs.external_grafana_secret:
        proc = run_cmd(
            [
                "podman",
                "secret",
                "inspect",
                "--showsecret",
                "--format",
                "{{.SecretData}}",
                obs.external_grafana_secret,
            ],
            capture=True,
            check=True,
            timeout=10,
        )
        return proc.stdout.strip()

    if ctx.paths.grafana_pass_file.is_file():
        return ctx.paths.grafana_pass_file.read_text(encoding="utf-8").strip()

    msg = (
        f"Grafana admin password not found at {ctx.paths.grafana_pass_file}. "
        "Run 'clusty obs up' first (or configure observability.external_grafana_secret)."
    )
    raise FileNotFoundError(msg)


def _grafana_request(
    ctx: ClusterContext,
    method: str,
    api_path: str,
    body: dict[str, Any] | None = None,
) -> tuple[int, dict[str, Any]]:
    password = _get_grafana_password(ctx)
    token = base64.b64encode(f"admin:{password}".encode()).decode("ascii")
    url = f"{ctx.config.observability.grafana_local_url}{api_path}"
    if not url.startswith(("http://", "https://")):
        msg = f"Unsupported Grafana URL scheme: {url}"
        raise ValueError(msg)
    data = json.dumps(body).encode("utf-8") if body is not None else None

    req = urllib.request.Request(url, data=data, method=method)  # noqa: S310
    req.add_header("Authorization", f"Basic {token}")
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:  # noqa: S310
            raw = resp.read().decode("utf-8")
            return resp.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        try:
            parsed = json.loads(raw) if raw else {}
        except json.JSONDecodeError:
            parsed = {"message": raw}
        return exc.code, parsed
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        msg = f"Failed to reach Grafana at {url}: {exc}"
        raise RuntimeError(msg) from exc


def dashboard_status(ctx: ClusterContext) -> PublicDashboardState:
    code, existing = _grafana_request(ctx, "GET", PUBLIC_DASHBOARD_API_PATH)
    if code == 200 and existing.get("isEnabled"):
        token = str(existing.get("accessToken", ""))
        return PublicDashboardState(
            enabled=True,
            share_url=_share_url(ctx.config, token),
            public_uid=str(existing.get("uid", "")),
        )
    if code in (200, 404):
        return PublicDashboardState(
            enabled=False,
            share_url=None,
            public_uid=str(existing.get("uid")) if code == 200 and existing.get("uid") else None,
        )
    msg = f"Failed to query Grafana Public Dashboard status (HTTP {code}): {existing}"
    raise RuntimeError(msg)


def dashboard_enable(ctx: ClusterContext) -> PublicDashboardState:
    code, existing = _grafana_request(ctx, "GET", PUBLIC_DASHBOARD_API_PATH)

    payload = {"isEnabled": True, "timeSelectionEnabled": True, "annotationsEnabled": False}
    if code == 200 and existing.get("uid"):
        rc, res = _grafana_request(
            ctx, "PATCH", f"{PUBLIC_DASHBOARD_API_PATH}/{existing['uid']}", payload
        )
    else:
        rc, res = _grafana_request(ctx, "POST", PUBLIC_DASHBOARD_API_PATH, payload)

    if rc not in (200, 201):
        msg = f"Failed to enable Grafana Public Dashboard (HTTP {rc}): {res}"
        raise RuntimeError(msg)

    token = str(res.get("accessToken", ""))
    return PublicDashboardState(
        enabled=True,
        share_url=_share_url(ctx.config, token),
        public_uid=str(res.get("uid", "")),
    )


def dashboard_disable(ctx: ClusterContext) -> PublicDashboardState:
    code, existing = _grafana_request(ctx, "GET", PUBLIC_DASHBOARD_API_PATH)
    if code != 200 or not existing.get("uid"):
        return PublicDashboardState(enabled=False, share_url=None, public_uid=None)

    rc, res = _grafana_request(
        ctx,
        "PATCH",
        f"{PUBLIC_DASHBOARD_API_PATH}/{existing['uid']}",
        {"isEnabled": False},
    )
    if rc != 200:
        msg = f"Failed to disable Grafana Public Dashboard (HTTP {rc}): {res}"
        raise RuntimeError(msg)
    return PublicDashboardState(enabled=False, share_url=None, public_uid=str(existing["uid"]))
