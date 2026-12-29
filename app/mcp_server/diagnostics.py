import json
import subprocess
import time
from typing import Any

import httpx

MONITORED_SERVICES: dict[str, dict[str, Any]] = {
    "sim-order-service": {
        "container_name": "sim-order-service",
        "base_url": "http://127.0.0.1:8101",
        "port": 8101,
        "role": "Order processing microservice (simulated)",
    },
    "sim-auth-service": {
        "container_name": "sim-auth-service",
        "base_url": "http://127.0.0.1:8102",
        "port": 8102,
        "role": "Authentication microservice (simulated)",
    },
}

ALLOWED_LOG_LEVELS = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
MAX_RETURNED_LOG_LINES = 100


def _resolve_service(service_name: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    normalized = service_name.strip()
    config = MONITORED_SERVICES.get(normalized)
    if config is None:
        return None, {
            "ok": False,
            "service": normalized,
            "error": (
                f"Service '{normalized}' is not allowlisted. "
                f"Allowed services: {sorted(MONITORED_SERVICES)}"
            ),
        }
    return config, None


def _run_docker_command(args: list[str], timeout: int = 10) -> tuple[bool, str, str]:
    try:
        result = subprocess.run(
            ["docker", *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            shell=False,
        )
        return result.returncode == 0, result.stdout, result.stderr
    except FileNotFoundError:
        return False, "", "Docker CLI ('docker') not found in PATH"
    except subprocess.TimeoutExpired:
        return False, "", f"Docker command timed out after {timeout}s"


def get_container_status(service_name: str) -> dict[str, Any]:
    config, err = _resolve_service(service_name)
    if err is not None or config is None:
        return err  # type: ignore[return-value]

    container_name = config["container_name"]
    success, stdout, stderr = _run_docker_command(["inspect", container_name])
    if not success:
        return {
            "ok": False,
            "service": service_name.strip(),
            "container_name": container_name,
            "error": stderr.strip() or "Failed to inspect container",
        }

    try:
        details = json.loads(stdout)
        if not details:
            return {
                "ok": False,
                "service": service_name.strip(),
                "container_name": container_name,
                "error": "Container inspect returned empty result",
            }
        container = details[0]
    except json.JSONDecodeError as exc:
        return {
            "ok": False,
            "service": service_name.strip(),
            "container_name": container_name,
            "error": f"Failed to parse docker inspect output: {exc}",
        }

    state = container.get("State", {})
    health = state.get("Health") or {}
    return {
        "ok": True,
        "service": service_name.strip(),
        "container_name": container_name,
        "status": state.get("Status", "unknown"),
        "running": bool(state.get("Running", False)),
        "exit_code": state.get("ExitCode"),
        "oom_killed": bool(state.get("OOMKilled", False)),
        "health_status": health.get("Status", "unknown"),
        "failing_streak": health.get("FailingStreak", 0),
        "restart_count": container.get("RestartCount", 0),
        "started_at": state.get("StartedAt"),
        "finished_at": state.get("FinishedAt"),
    }


def list_monitored_services() -> dict[str, Any]:
    services: list[dict[str, Any]] = []
    for name, config in MONITORED_SERVICES.items():
        container = get_container_status(name)
        services.append(
            {
                "service": name,
                "container_name": config["container_name"],
                "port": config["port"],
                "role": config["role"],
                "status": container.get("status", "unknown") if container.get("ok") else "unavailable",
                "running": container.get("running", False) if container.get("ok") else False,
                "health_status": container.get("health_status", "unknown") if container.get("ok") else "unknown",
            }
        )
    return {
        "ok": True,
        "count": len(services),
        "services": services,
    }


def check_service_health(service_name: str) -> dict[str, Any]:
    config, err = _resolve_service(service_name)
    if err is not None or config is None:
        return err  # type: ignore[return-value]

    url = f"{config['base_url']}/health"
    started = time.perf_counter()
    try:
        response = httpx.get(url, timeout=5.0)
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
    except httpx.RequestError as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        return {
            "ok": True,
            "service": service_name.strip(),
            "reachable": False,
            "http_status": None,
            "status": "unreachable",
            "mode": "unknown",
            "uptime_seconds": None,
            "latency_ms": latency_ms,
            "error": str(exc),
        }

    try:
        body = response.json()
    except ValueError:
        body = {}

    return {
        "ok": True,
        "service": service_name.strip(),
        "reachable": True,
        "http_status": response.status_code,
        "status": body.get("status", "unknown"),
        "mode": body.get("mode", "unknown"),
        "uptime_seconds": body.get("uptime_seconds"),
        "latency_ms": latency_ms,
        "error": None,
    }


def get_service_metrics(service_name: str) -> dict[str, Any]:
    config, err = _resolve_service(service_name)
    if err is not None or config is None:
        return err  # type: ignore[return-value]

    url = f"{config['base_url']}/metrics"
    try:
        response = httpx.get(url, timeout=5.0)
    except httpx.RequestError as exc:
        return {
            "ok": False,
            "service": service_name.strip(),
            "error": f"Metrics endpoint unreachable: {exc}",
        }

    if response.status_code != 200:
        return {
            "ok": False,
            "service": service_name.strip(),
            "http_status": response.status_code,
            "error": f"Metrics endpoint returned HTTP {response.status_code}",
        }

    try:
        metrics = response.json()
    except ValueError:
        return {
            "ok": False,
            "service": service_name.strip(),
            "error": "Metrics endpoint returned invalid JSON",
        }

    return {
        "ok": True,
        "service": service_name.strip(),
        "metrics": metrics,
    }


def get_service_logs(
    service_name: str,
    tail_lines: int = 50,
    level: str | None = None,
) -> dict[str, Any]:
    config, err = _resolve_service(service_name)
    if err is not None or config is None:
        return err  # type: ignore[return-value]

    level_filter: str | None = None
    if level is not None and level.strip() != "":
        candidate = level.strip().upper()
        if candidate not in ALLOWED_LOG_LEVELS:
            return {
                "ok": False,
                "service": service_name.strip(),
                "error": f"Invalid log level '{level}'. Allowed: {sorted(ALLOWED_LOG_LEVELS)}",
            }
        level_filter = candidate

    clamped_tail = max(1, min(int(tail_lines), 200))
    container_name = config["container_name"]
    success, stdout, stderr = _run_docker_command(
        ["logs", "--tail", str(clamped_tail), container_name]
    )
    if not success:
        return {
            "ok": False,
            "service": service_name.strip(),
            "container_name": container_name,
            "error": stderr.strip() or "Failed to read container logs",
        }

    combined = "\n".join(part for part in (stdout, stderr) if part)
    parsed_entries: list[dict[str, Any]] = []
    for raw_line in combined.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        try:
            entry = json.loads(line)
            if isinstance(entry, dict):
                parsed_entries.append(entry)
            else:
                parsed_entries.append({"raw": line, "level": "UNKNOWN"})
        except json.JSONDecodeError:
            parsed_entries.append({"raw": line, "level": "UNKNOWN"})

    if level_filter is not None:
        filtered = [
            entry
            for entry in parsed_entries
            if str(entry.get("level", "")).upper() == level_filter
        ]
    else:
        filtered = parsed_entries

    capped = filtered[-MAX_RETURNED_LOG_LINES:]
    return {
        "ok": True,
        "service": service_name.strip(),
        "container_name": container_name,
        "requested_tail": clamped_tail,
        "level_filter": level_filter,
        "total_lines_scanned": len(parsed_entries),
        "returned_count": len(capped),
        "logs": capped,
    }
