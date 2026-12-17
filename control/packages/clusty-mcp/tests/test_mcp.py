import asyncio
import json
from collections.abc import Iterable
from pathlib import Path
from typing import Any, cast

import pytest
from mcp.server.lowlevel.helper_types import ReadResourceContents
from mcp.types import CallToolResult, GetPromptResult, TextContent

from clusty_core.cluster import ClusterStatus, JobDiagnosis, TailscaleStatus
from clusty_core.config import ClusterContext, ClustyConfig, ObservabilityMode, WorkspacePaths
from clusty_core.observability import ObsStatus
from clusty_core.users import ClusterUserRecord
from clusty_mcp import prompts as prompts_mod
from clusty_mcp import resources as resources_mod
from clusty_mcp import tools_admin, tools_common, tools_user
from clusty_mcp.server import create_mcp_server

SHARED_TOOLS = {"slurm_info", "slurm_queue", "slurm_accounting"}
ADMIN_ONLY_TOOLS = {
    "cluster_status",
    "cluster_users",
}
USER_ONLY_TOOLS = {
    "list_modules",
    "validate_sbatch",
    "submit_job",
    "inspect_job",
}
REMOVED_OBS_TOOLS = {
    "prometheus_query",
    "loki_query",
    "grafana_public_dashboard",
}


def test_admin_server_registers_expected_tools_annotations_and_schemas() -> None:
    server = create_mcp_server("admin")
    assert server.name == "aerial-cluster-admin"
    assert server.instructions

    tools = asyncio.run(server.list_tools())
    tool_map = {t.name: t for t in tools}

    assert set(tool_map) == SHARED_TOOLS | ADMIN_ONLY_TOOLS
    assert set(tool_map).isdisjoint(USER_ONLY_TOOLS)
    assert set(tool_map).isdisjoint(REMOVED_OBS_TOOLS)

    for tool in tools:
        assert tool.description
        assert tool.annotations is not None
        assert tool.annotations.read_only_hint is True
        assert tool.annotations.destructive_hint is False
        assert tool.annotations.idempotent_hint is True
        assert tool.annotations.open_world_hint is False
        assert tool.output_schema is not None

    status_schema = tool_map["cluster_status"].output_schema
    assert status_schema is not None
    assert {"cluster", "nodes", "tailscale", "sinfo", "squeue", "observability"} <= set(
        status_schema["properties"]
    )

    users_schema = tool_map["cluster_users"].output_schema
    assert users_schema is not None
    assert "ClusterUserRecord" in users_schema.get("$defs", {})


def test_user_server_registers_expected_tools_annotations_and_schemas() -> None:
    server = create_mcp_server("user")
    assert server.name == "aerial-cluster-user"
    assert server.instructions

    tools = asyncio.run(server.list_tools())
    tool_map = {t.name: t for t in tools}

    assert set(tool_map) == SHARED_TOOLS | USER_ONLY_TOOLS
    assert set(tool_map).isdisjoint(ADMIN_ONLY_TOOLS)

    for tool in tools:
        assert tool.description
        assert tool.annotations is not None
        assert tool.output_schema is not None
        if tool.name == "submit_job":
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.destructive_hint is False
            assert tool.annotations.idempotent_hint is False
            assert tool.annotations.open_world_hint is False
        else:
            assert tool.annotations.read_only_hint is True
            assert tool.annotations.destructive_hint is False
            assert tool.annotations.idempotent_hint is True
            assert tool.annotations.open_world_hint is False

    validate_schema = tool_map["validate_sbatch"].output_schema
    assert validate_schema is not None
    assert {"valid", "directives", "issues", "warnings", "cluster_limits"} <= set(
        validate_schema["properties"]
    )

    submit_schema = tool_map["submit_job"].output_schema
    assert submit_schema is not None
    assert {"job_id", "script"} <= set(submit_schema["properties"])

    inspect_schema = tool_map["inspect_job"].output_schema
    assert inspect_schema is not None
    assert {"job_id", "sacct", "stdout_path", "output_tail"} <= set(inspect_schema["properties"])


def test_invalid_mode_raises_value_error() -> None:
    with pytest.raises(ValueError, match="Unsupported MCP mode"):
        create_mcp_server(cast(Any, "invalid"))


def test_user_server_validate_sbatch_tool_invocation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tools_user,
        "load_context",
        lambda: ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path)),
    )
    server = create_mcp_server("user")

    valid_script = (
        "#!/usr/bin/env bash\n"
        "#SBATCH --nodes=2\n"
        "#SBATCH --time=00:10:00\n"
        "#SBATCH --output=job.out\n"
        "hostname\n"
    )
    result = asyncio.run(server.call_tool("validate_sbatch", {"script_content": valid_script}))
    assert isinstance(result, CallToolResult)
    assert result.is_error is False
    assert result.structured_content is not None
    assert result.structured_content["valid"] is True
    assert result.structured_content["issues"] == []
    assert result.structured_content["cluster_limits"]["compute_nodes"] == 2


def test_user_server_submit_and_inspect_job_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        tools_user,
        "load_context",
        lambda: ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path)),
    )
    monkeypatch.setattr(tools_user, "submit_sbatch", lambda _ctx, _p: "42")
    monkeypatch.setattr(
        tools_user,
        "diagnose_job",
        lambda _ctx, jid: JobDiagnosis(
            job_id=jid,
            sacct=f"{jid}|test|alice|workshop|OUT_OF_MEMORY|0:125|2|4096M|00:01:02|aerial-node01",
            stdout_path="/shared/workspaces/alice/slurm-42.out",
            output_tail="oom-kill",
        ),
    )
    server = create_mcp_server("user")

    submit_res = asyncio.run(
        server.call_tool("submit_job", {"remote_script_path": "/shared/workspaces/alice/job.sh"})
    )
    assert isinstance(submit_res, CallToolResult)
    assert submit_res.is_error is False
    assert submit_res.structured_content == {
        "job_id": "42",
        "script": "/shared/workspaces/alice/job.sh",
    }

    inspect_res = asyncio.run(server.call_tool("inspect_job", {"job_id": "42"}))
    assert isinstance(inspect_res, CallToolResult)
    assert inspect_res.is_error is False
    assert inspect_res.structured_content is not None
    assert inspect_res.structured_content["job_id"] == "42"
    assert "OUT_OF_MEMORY" in inspect_res.structured_content["sacct"]
    assert inspect_res.structured_content["output_tail"] == "oom-kill"


def test_admin_server_slurm_info_mocked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        tools_common,
        "load_context",
        lambda: ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path)),
    )
    monkeypatch.setattr(
        tools_common,
        "slurm_sinfo",
        lambda _ctx: "compute*|up|infinite|2|idle|0/8/0/8|8192|aerial-node[01-02]",
    )
    server = create_mcp_server("admin")

    result = asyncio.run(server.call_tool("slurm_info", {}))
    assert isinstance(result, CallToolResult)
    assert result.is_error is False
    assert result.structured_content is not None
    assert "aerial-node[01-02]" in str(result.structured_content["result"])


def test_admin_server_cluster_status_and_users_mocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = ClustyConfig()
    monkeypatch.setattr(
        tools_admin,
        "load_context",
        lambda: ClusterContext(config=cfg, paths=WorkspacePaths(root=tmp_path)),
    )
    monkeypatch.setattr(
        tools_admin,
        "get_cluster_status",
        lambda _ctx: ClusterStatus(
            nodes=[(node, "running") for node in cfg.node_specs],
            tailscale=TailscaleStatus(
                state="Running", dns_name="aerial-gateway.ts.net", ips=["100.64.0.1"]
            ),
            sinfo="compute* up 2 idle",
            squeue="",
        ),
    )
    monkeypatch.setattr(
        tools_admin,
        "obs_status",
        lambda _cfg: ObsStatus(
            mode=ObservabilityMode.STANDALONE,
            pod_name="aerial-obs",
            pod_state="Running",
            prometheus_ready=True,
            loki_ready=True,
            grafana_ready=True,
            grafana_url="http://127.0.0.1:3010",
            prometheus_url="http://127.0.0.1:9091",
            loki_url="http://127.0.0.1:3101",
        ),
    )
    monkeypatch.setattr(
        tools_admin,
        "list_users",
        lambda _ctx: [
            ClusterUserRecord(
                username="alice",
                uid=2100,
                account="workshop",
                max_tres="cpu=4,mem=4G",
                max_jobs="4",
                active_jobs=1,
            )
        ],
    )
    server = create_mcp_server("admin")

    status_res = asyncio.run(server.call_tool("cluster_status", {}))
    assert isinstance(status_res, CallToolResult)
    assert status_res.is_error is False
    assert status_res.structured_content is not None
    assert status_res.structured_content["cluster"] == "aerial"
    assert len(status_res.structured_content["nodes"]) == 4
    assert status_res.structured_content["tailscale"]["state"] == "Running"
    assert status_res.structured_content["observability"]["grafana_ready"] is True

    users_res = asyncio.run(server.call_tool("cluster_users", {}))
    assert isinstance(users_res, CallToolResult)
    assert users_res.is_error is False
    assert users_res.structured_content == {
        "result": [
            {
                "username": "alice",
                "uid": 2100,
                "account": "workshop",
                "max_tres": "cpu=4,mem=4G",
                "max_jobs": "4",
                "active_jobs": 1,
            }
        ]
    }


def test_resources_registration_and_reads(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        resources_mod,
        "load_context",
        lambda: ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path)),
    )
    monkeypatch.setattr(
        resources_mod,
        "slurm_sinfo",
        lambda _ctx: "compute*|up|infinite|2|idle|0/8/0/8|8192|aerial-node[01-02]",
    )
    monkeypatch.setattr(
        resources_mod,
        "list_lmod_modules",
        lambda _ctx: "gcc/system\nopenmpi/system",
    )

    admin_server = create_mcp_server("admin")
    admin_uris = {str(r.uri) for r in asyncio.run(admin_server.list_resources())}
    assert admin_uris == {"aerial://config", "aerial://slurm/partitions"}

    user_server = create_mcp_server("user")
    user_uris = {str(r.uri) for r in asyncio.run(user_server.list_resources())}
    assert user_uris == {"aerial://config", "aerial://slurm/partitions", "aerial://modules"}

    cfg_raw = asyncio.run(user_server.read_resource("aerial://config"))
    assert isinstance(cfg_raw, Iterable)
    cfg_contents = list(cfg_raw)
    assert isinstance(cfg_contents[0], ReadResourceContents)
    cfg_data = json.loads(str(cfg_contents[0].content))
    assert cfg_data["cluster"]["name"] == "aerial"
    assert cfg_data["network"]["cidr"] == "10.43.0.0/24"
    assert cfg_data["compute_limits"]["compute_nodes"] == 2
    assert len(cfg_data["topology"]) == 4

    sinfo_raw = asyncio.run(admin_server.read_resource("aerial://slurm/partitions"))
    assert isinstance(sinfo_raw, Iterable)
    sinfo_contents = list(sinfo_raw)
    assert isinstance(sinfo_contents[0], ReadResourceContents)
    assert "aerial-node[01-02]" in str(sinfo_contents[0].content)

    modules_raw = asyncio.run(user_server.read_resource("aerial://modules"))
    assert isinstance(modules_raw, Iterable)
    modules_contents = list(modules_raw)
    assert isinstance(modules_contents[0], ReadResourceContents)
    assert "openmpi/system" in str(modules_contents[0].content)


def test_prompts_registration_and_rendering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        prompts_mod,
        "load_context",
        lambda: ClusterContext(config=ClustyConfig(), paths=WorkspacePaths(root=tmp_path)),
    )

    admin_server = create_mcp_server("admin")
    admin_prompts = {p.name for p in asyncio.run(admin_server.list_prompts())}
    assert admin_prompts == {"cluster_health_audit"}

    audit = asyncio.run(admin_server.get_prompt("cluster_health_audit", {"hours": "48"}))
    assert isinstance(audit, GetPromptResult)
    assert len(audit.messages) == 1
    assert isinstance(audit.messages[0].content, TextContent)
    assert "48 hours" in audit.messages[0].content.text
    assert "cluster_status" in audit.messages[0].content.text
    assert "cluster_users" in audit.messages[0].content.text

    user_server = create_mcp_server("user")
    user_prompts = {p.name for p in asyncio.run(user_server.list_prompts())}
    assert user_prompts == {"write_sbatch_job", "triage_failed_job"}

    sbatch_prompt = asyncio.run(
        user_server.get_prompt("write_sbatch_job", {"workload": "OpenMPI heat equation"})
    )
    assert isinstance(sbatch_prompt, GetPromptResult)
    assert isinstance(sbatch_prompt.messages[0].content, TextContent)
    assert "OpenMPI heat equation" in sbatch_prompt.messages[0].content.text
    assert "Max compute nodes: 2" in sbatch_prompt.messages[0].content.text
    assert "validate_sbatch" in sbatch_prompt.messages[0].content.text

    triage = asyncio.run(user_server.get_prompt("triage_failed_job", {"job_id": "99"}))
    assert isinstance(triage, GetPromptResult)
    assert isinstance(triage.messages[0].content, TextContent)
    assert "inspect_job(job_id='99')" in triage.messages[0].content.text
    assert "slurm_accounting(job_id='99')" in triage.messages[0].content.text
