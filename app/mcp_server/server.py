from typing import Any

from mcp.server.fastmcp import FastMCP

from app.mcp_server import diagnostics

mcp = FastMCP("autonomous-devops-diagnostics")


@mcp.tool()
def list_monitored_services() -> dict[str, Any]:
    """List allowlisted local simulation services and their Docker container status."""
    return diagnostics.list_monitored_services()


@mcp.tool()
def check_service_health(service_name: str) -> dict[str, Any]:
    """Check HTTP health endpoint status, active fault mode, and latency for a monitored service."""
    return diagnostics.check_service_health(service_name)


@mcp.tool()
def get_service_metrics(service_name: str) -> dict[str, Any]:
    """Fetch runtime metrics (CPU, memory, latency, error rate, DB pool) for a monitored service."""
    return diagnostics.get_service_metrics(service_name)


@mcp.tool()
def get_container_status(service_name: str) -> dict[str, Any]:
    """Inspect Docker container lifecycle state, exit code, OOM flag, and health status."""
    return diagnostics.get_container_status(service_name)


@mcp.tool()
def get_service_logs(
    service_name: str,
    tail_lines: int = 50,
    level: str | None = None,
) -> dict[str, Any]:
    """Fetch recent structured JSON Docker logs for a monitored service, optionally filtered by level."""
    return diagnostics.get_service_logs(
        service_name=service_name,
        tail_lines=tail_lines,
        level=level,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
