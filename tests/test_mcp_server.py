import asyncio
import json
import os
import sys
from pathlib import Path

import httpx
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from app.mcp_server import diagnostics

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ORDER_URL = "http://127.0.0.1:8101"


def test_disallowed_service_is_blocked():
    result = diagnostics.get_container_status("devops-agent-postgres")
    assert result["ok"] is False
    assert "allowlisted" in result["error"].lower()


def test_list_monitored_services_returns_both():
    result = diagnostics.list_monitored_services()
    assert result["ok"] is True
    assert result["count"] == 2
    names = {item["service"] for item in result["services"]}
    assert names == {"sim-order-service", "sim-auth-service"}
    for item in result["services"]:
        assert item["running"] is True


def test_diagnostics_detect_db_timeout_and_recovery():
    try:
        fault_resp = httpx.post(
            f"{ORDER_URL}/simulate/fault",
            json={"mode": "db_timeout", "reason": "mcp diagnostic verification"},
            timeout=5.0,
        )
        assert fault_resp.status_code == 200

        health = diagnostics.check_service_health("sim-order-service")
        assert health["ok"] is True
        assert health["reachable"] is True
        assert health["http_status"] == 503
        assert health["status"] == "unhealthy"
        assert health["mode"] == "db_timeout"

        metrics_result = diagnostics.get_service_metrics("sim-order-service")
        assert metrics_result["ok"] is True
        assert metrics_result["metrics"]["db_pool_active"] == 100

        logs_result = diagnostics.get_service_logs(
            "sim-order-service",
            tail_lines=30,
            level="ERROR",
        )
        assert logs_result["ok"] is True
        events = [entry.get("event") for entry in logs_result["logs"]]
        assert "db_query_timeout" in events
    finally:
        recover_resp = httpx.post(f"{ORDER_URL}/simulate/recover", timeout=5.0)
        assert recover_resp.status_code == 200

    restored = diagnostics.check_service_health("sim-order-service")
    assert restored["http_status"] == 200
    assert restored["status"] == "healthy"


def test_mcp_stdio_protocol_roundtrip():
    async def _run_checks():
        server_params = StdioServerParameters(
            command=sys.executable,
            args=["-m", "app.mcp_server.server"],
            cwd=str(PROJECT_ROOT),
            env=os.environ.copy(),
        )
        async with stdio_client(server_params) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()

                tools_resp = await session.list_tools()
                tool_names = {tool.name for tool in tools_resp.tools}
                assert tool_names == {
                    "list_monitored_services",
                    "check_service_health",
                    "get_service_metrics",
                    "get_container_status",
                    "get_service_logs",
                }

                list_res = await session.call_tool("list_monitored_services", {})
                assert not list_res.isError
                list_data = json.loads(list_res.content[0].text)
                assert list_data["ok"] is True
                assert list_data["count"] == 2

                health_res = await session.call_tool(
                    "check_service_health",
                    {"service_name": "sim-auth-service"},
                )
                assert not health_res.isError
                health_data = json.loads(health_res.content[0].text)
                assert health_data["status"] == "healthy"

                blocked_res = await session.call_tool(
                    "get_container_status",
                    {"service_name": "lexguard-backend"},
                )
                assert not blocked_res.isError
                blocked_data = json.loads(blocked_res.content[0].text)
                assert blocked_data["ok"] is False
                assert "allowlisted" in blocked_data["error"].lower()

    asyncio.run(_run_checks())
