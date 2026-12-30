import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
MAX_SUMMARY_LEN = 2000
MAX_ERROR_LEN = 2000


def _build_server_params() -> StdioServerParameters:
    return StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server.server"],
        cwd=str(PROJECT_ROOT),
        env=os.environ.copy(),
    )


def _parse_tool_result(tool_result: Any) -> dict[str, Any]:
    if not getattr(tool_result, "content", None):
        return {"ok": False, "error": "Empty MCP tool response"}

    first_item = tool_result.content[0]
    raw_text = getattr(first_item, "text", None)
    if raw_text is None:
        return {"ok": False, "error": "MCP tool returned non-text content"}

    if getattr(tool_result, "isError", False):
        return {"ok": False, "error": raw_text[:MAX_ERROR_LEN]}

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError:
        return {"ok": True, "raw": raw_text}

    if isinstance(parsed, dict):
        return parsed
    return {"ok": True, "result": parsed}


def _summarize_tool_output(tool_name: str, data: dict[str, Any]) -> str:
    if not data.get("ok", False):
        return f"{tool_name} failed: {data.get('error', 'Unknown error')}"[:MAX_SUMMARY_LEN]

    if tool_name == "get_container_status":
        summary = (
            f"status={data.get('status', 'unknown')}, "
            f"health={data.get('health_status', 'unknown')}, "
            f"exit_code={data.get('exit_code')}, "
            f"restarts={data.get('restart_count', 0)}, "
            f"oom_killed={data.get('oom_killed', False)}"
        )
        return summary[:MAX_SUMMARY_LEN]

    if tool_name == "check_service_health":
        if not data.get("reachable", False):
            return f"Service unreachable: {data.get('error', 'connection failed')}"[:MAX_SUMMARY_LEN]
        summary = (
            f"HTTP {data.get('http_status')}, "
            f"status={data.get('status', 'unknown')}, "
            f"mode={data.get('mode', 'unknown')}, "
            f"latency={data.get('latency_ms')}ms"
        )
        return summary[:MAX_SUMMARY_LEN]

    if tool_name == "get_service_metrics":
        metrics = data.get("metrics") or {}
        summary = (
            f"mode={metrics.get('mode', 'unknown')}, "
            f"cpu={metrics.get('cpu_percent')}%, "
            f"mem={metrics.get('memory_percent')}%, "
            f"latency={metrics.get('avg_latency_ms')}ms, "
            f"error_rate={metrics.get('error_rate_percent')}%, "
            f"db_pool={metrics.get('db_pool_active')}/{metrics.get('db_pool_max')}"
        )
        return summary[:MAX_SUMMARY_LEN]

    if tool_name == "get_service_logs":
        logs = data.get("logs") or []
        counts = {"CRITICAL": 0, "ERROR": 0, "WARNING": 0}
        for entry in logs:
            if isinstance(entry, dict):
                lvl = str(entry.get("level", "")).upper()
                if lvl in counts:
                    counts[lvl] += 1
        latest_event = "none"
        if logs and isinstance(logs[-1], dict):
            latest_event = str(
                logs[-1].get("event") or logs[-1].get("message") or "raw"
            )
        summary = (
            f"scanned={data.get('total_lines_scanned', 0)}, "
            f"returned={data.get('returned_count', 0)}, "
            f"critical={counts['CRITICAL']}, "
            f"errors={counts['ERROR']}, "
            f"warnings={counts['WARNING']}, "
            f"latest_event={latest_event}"
        )
        return summary[:MAX_SUMMARY_LEN]

    return json.dumps(data)[:MAX_SUMMARY_LEN]


async def collect_service_diagnostics(
    service_name: str,
    tail_lines: int = 50,
    log_level: str | None = None,
) -> list[dict[str, Any]]:
    log_args: dict[str, Any] = {
        "service_name": service_name,
        "tail_lines": tail_lines,
    }
    if log_level is not None:
        log_args["level"] = log_level

    calls: list[tuple[str, dict[str, Any]]] = [
        ("get_container_status", {"service_name": service_name}),
        ("check_service_health", {"service_name": service_name}),
        ("get_service_metrics", {"service_name": service_name}),
        ("get_service_logs", log_args),
    ]

    results: list[dict[str, Any]] = []
    server_params = _build_server_params()
    async with stdio_client(server_params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            for tool_name, arguments in calls:
                raw_response = await session.call_tool(tool_name, arguments)
                parsed = _parse_tool_result(raw_response)
                succeeded = bool(parsed.get("ok", False))
                error_msg = None if succeeded else str(parsed.get("error", "Tool execution failed"))[:MAX_ERROR_LEN]
                results.append(
                    {
                        "tool_name": tool_name,
                        "tool_input": arguments,
                        "result_summary": _summarize_tool_output(tool_name, parsed),
                        "raw_output": parsed,
                        "success": succeeded,
                        "error_message": error_msg,
                    }
                )
    return results


def collect_service_diagnostics_sync(
    service_name: str,
    tail_lines: int = 50,
    log_level: str | None = None,
) -> list[dict[str, Any]]:
    coro = collect_service_diagnostics(
        service_name=service_name,
        tail_lines=tail_lines,
        log_level=log_level,
    )
    if sys.platform == "win32":
        return asyncio.run(coro, loop_factory=asyncio.ProactorEventLoop)
    return asyncio.run(coro)
