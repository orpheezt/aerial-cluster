import shutil
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from clusty_cli import app as app_mod
from clusty_cli import share_cmd as share_mod
from clusty_cli import users_cmd as users_mod
from clusty_cli.app import app
from clusty_cli.display import cli_errors, vm_state_color
from clusty_core.grafana import PublicDashboardState
from clusty_core.users import ClusterUserRecord
from clusty_core.verify import CheckResult

REPO_ROOT = Path(__file__).resolve().parents[4]
runner = CliRunner()


def _setup_tmp_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    (tmp_path / "iac").mkdir()
    obs_dir = tmp_path / "observability"
    obs_dir.mkdir()
    for tpl_name in ("alloy.conf.j2", "pod.yaml.j2"):
        shutil.copyfile(REPO_ROOT / "observability" / tpl_name, obs_dir / tpl_name)
    monkeypatch.setenv("CLUSTY_ROOT", str(tmp_path))
    return tmp_path


def test_root_help() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    for cmd in (
        "init",
        "render",
        "up",
        "down",
        "status",
        "verify",
        "ssh",
        "obs",
        "users",
        "share",
        "mcp",
    ):
        assert cmd in result.stdout


def test_obs_help() -> None:
    result = runner.invoke(app, ["obs", "--help"])
    assert result.exit_code == 0
    for subcmd in ("up", "down", "status", "logs"):
        assert subcmd in result.stdout


def test_users_help() -> None:
    result = runner.invoke(app, ["users", "--help"])
    assert result.exit_code == 0
    for subcmd in ("add", "remove", "list", "workshop-init", "workshop-clean"):
        assert subcmd in result.stdout


def test_share_help() -> None:
    result = runner.invoke(app, ["share", "--help"])
    assert result.exit_code == 0
    assert "dashboard" in result.stdout


def test_init_creates_and_respects_force(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _setup_tmp_repo(tmp_path, monkeypatch)
    cfg_path = repo / "clusty.toml"
    assert not cfg_path.exists()

    first = runner.invoke(app, ["init"])
    assert first.exit_code == 0
    assert cfg_path.is_file()
    assert 'name = "aerial"' in cfg_path.read_text(encoding="utf-8")

    cfg_path.write_text('[cluster]\nname = "custom"\n', encoding="utf-8")
    second = runner.invoke(app, ["init"])
    assert second.exit_code == 1
    assert 'name = "custom"' in cfg_path.read_text(encoding="utf-8")

    forced = runner.invoke(app, ["init", "--force"])
    assert forced.exit_code == 0
    assert 'name = "aerial"' in cfg_path.read_text(encoding="utf-8")


def test_render_generates_artifacts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo = _setup_tmp_repo(tmp_path, monkeypatch)
    init_res = runner.invoke(app, ["init"])
    assert init_res.exit_code == 0

    render_res = runner.invoke(app, ["render"])
    assert render_res.exit_code == 0
    assert "Rendered inventory" in render_res.stdout
    assert "Rendered Podman YAML" in render_res.stdout

    generated = repo / ".state" / "generated"
    assert (generated / "inventory.yml").is_file()
    assert (generated / "vars.yml").is_file()
    assert (generated / "alloy.conf").is_file()
    assert (generated / "pod.yaml").is_file()


def test_up_mutually_exclusive_flags_fail() -> None:
    result = runner.invoke(app, ["up", "--provision-only", "--configure-only"])
    assert result.exit_code == 1


def test_up_provision_requires_base_image(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)
    result = runner.invoke(app, ["up", "--provision-only"])
    assert result.exit_code == 1
    assert "cluster.base_image" in result.output


def test_workshop_clean_requires_selector() -> None:
    result = runner.invoke(app, ["users", "workshop-clean"])
    assert result.exit_code == 1


def test_workshop_init_and_clean_keys_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)
    keys_dir = tmp_path / "keys"
    keys_dir.mkdir()
    k1 = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExampleAliceKey alice@laptop"
    k2 = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQABAAABgQCExampleBobKey bob@laptop"
    (keys_dir / "ws-alice.pub").write_text(f"{k1}\n{k2}\n", encoding="utf-8")
    (keys_dir / "ws-bob.pub").write_text(f"{k2}\n", encoding="utf-8")

    added: list[tuple[str, list[str]]] = []

    def _fake_add(
        _ctx: object,
        *,
        username: str,
        pubkey: list[str],
        cpus: int,
        mem: str,
        max_jobs: int,
        account: str,
    ) -> ClusterUserRecord:
        added.append((username, list(pubkey)))
        return ClusterUserRecord(
            username=username,
            uid=2100 + len(added),
            account=account,
            max_tres=f"cpu={cpus},mem={mem}",
            max_jobs=str(max_jobs),
            active_jobs=0,
        )

    removed: list[tuple[str, bool]] = []

    def _fake_remove(
        _ctx: object,
        *,
        username: str,
        purge_home: bool = False,
    ) -> None:
        removed.append((username, purge_home))

    monkeypatch.setattr(users_mod, "add_user", _fake_add)
    monkeypatch.setattr(users_mod, "remove_user", _fake_remove)

    init_res = runner.invoke(app, ["users", "workshop-init", "--keys-dir", str(keys_dir)])
    assert init_res.exit_code == 0
    assert added == [("ws-alice", [k1, k2]), ("ws-bob", [k2])]
    assert "Provisioned 2 workshop user(s)." in init_res.stdout

    clean_res = runner.invoke(
        app, ["users", "workshop-clean", "--keys-dir", str(keys_dir), "--purge-home"]
    )
    assert clean_res.exit_code == 0
    assert removed == [("ws-alice", True), ("ws-bob", True)]
    assert "Removed 2 user(s)." in clean_res.stdout

    empty_dir = tmp_path / "empty"
    empty_dir.mkdir()
    empty_res = runner.invoke(app, ["users", "workshop-init", "--keys-dir", str(empty_dir)])
    assert empty_res.exit_code == 1

    both_res = runner.invoke(
        app, ["users", "workshop-clean", "--keys-dir", str(keys_dir), "--prefix", "ws-"]
    )
    assert both_res.exit_code == 1


def test_verify_help() -> None:
    result = runner.invoke(app, ["verify", "--help"])
    assert result.exit_code == 0
    assert "Verify PQC SSH/TLS" in result.stdout


def test_verify_exit_code_zero_when_all_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app_mod,
        "verify_cluster",
        lambda _ctx: [
            CheckResult(name="SSH PQC KEX", passed=True, detail="kex=mlkem768x25519-sha256"),
            CheckResult(name="UFW Firewall", passed=True, detail="active on all 4 nodes"),
        ],
    )
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 0
    assert "PASS" in result.stdout
    assert "SSH PQC KEX" in result.stdout


def test_verify_exit_code_one_when_any_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(
        app_mod,
        "verify_cluster",
        lambda _ctx: [
            CheckResult(name="SSH PQC KEX", passed=True, detail="ok"),
            CheckResult(name="UFW Firewall", passed=False, detail="failed on: node01"),
        ],
    )
    result = runner.invoke(app, ["verify"])
    assert result.exit_code == 1
    assert "PASS" in result.stdout
    assert "FAIL" in result.stdout
    assert "node01" in result.stdout


@pytest.mark.parametrize(
    ("state", "expected_color"),
    [
        ("running", "green"),
        ("paused", "yellow"),
        ("paused (io-error)", "yellow"),
        ("shut off", "dim"),
        ("not defined", "dim"),
    ],
)
def test_vm_state_color(state: str, expected_color: str) -> None:
    assert vm_state_color(state) == expected_color


def test_cli_errors_converts_and_preserves_typer_exit() -> None:
    with pytest.raises(typer.Exit) as caught, cli_errors(RuntimeError):
        raise RuntimeError("boom")
    assert caught.value.exit_code == 1

    with pytest.raises(typer.Exit) as passthrough, cli_errors(RuntimeError):
        raise typer.Exit(2)
    assert passthrough.value.exit_code == 2


@pytest.mark.parametrize(
    ("args", "expected_call"),
    [
        (["share", "dashboard"], "status"),
        (["share", "dashboard", "status"], "status"),
        (["share", "dashboard", "enable"], "enable"),
        (["share", "dashboard", "disable"], "disable"),
    ],
)
def test_share_dashboard_actions(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    expected_call: str,
) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)
    called: list[str] = []

    def _make_stub(name: str, enabled: bool):
        def _stub(_ctx: object) -> PublicDashboardState:
            called.append(name)
            return PublicDashboardState(
                enabled=enabled,
                share_url="http://127.0.0.1:3010/public-dashboards/tok" if enabled else None,
                public_uid="uid1" if enabled else None,
            )

        return _stub

    monkeypatch.setattr(share_mod, "dashboard_status", _make_stub("status", False))
    monkeypatch.setattr(share_mod, "dashboard_enable", _make_stub("enable", True))
    monkeypatch.setattr(share_mod, "dashboard_disable", _make_stub("disable", False))

    result = runner.invoke(app, args)
    assert result.exit_code == 0
    assert called == [expected_call]


def test_share_dashboard_error_exits_one(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _setup_tmp_repo(tmp_path, monkeypatch)

    def _fail(_ctx: object) -> PublicDashboardState:
        raise FileNotFoundError("Grafana admin password not found")

    monkeypatch.setattr(share_mod, "dashboard_status", _fail)
    result = runner.invoke(app, ["share", "dashboard", "status"])
    assert result.exit_code == 1


@pytest.mark.parametrize("mode", ["admin", "user"])
def test_mcp_mode_dispatch(monkeypatch: pytest.MonkeyPatch, mode: str) -> None:
    import clusty_mcp.server as mcp_server_mod

    seen: list[str] = []
    monkeypatch.setattr(mcp_server_mod, "run_mcp_server", lambda *, mode: seen.append(mode))

    result = runner.invoke(app, ["mcp", "--mode", mode])
    assert result.exit_code == 0
    assert seen == [mode]


def test_mcp_invalid_mode_rejected() -> None:
    result = runner.invoke(app, ["mcp", "--mode", "invalid"])
    assert result.exit_code != 0
