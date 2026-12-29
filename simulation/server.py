from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import random
import sys
import threading
import time
import urllib.request
from urllib.parse import urlparse

SERVICE_NAME = os.getenv("SERVICE_NAME", "sim-service")
PORT = int(os.getenv("PORT", "8080"))

ALLOWED_MODES = {
    "healthy",
    "high_latency",
    "error_spike",
    "db_timeout",
    "memory_leak",
    "crash",
}

state_lock = threading.Lock()
state = {
    "mode": "healthy",
    "started_at": time.time(),
    "request_count": 0,
    "error_count": 0,
    "last_fault_at": None,
    "fault_reason": None,
}


def utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def emit_log(level: str, event: str, message: str, **extra) -> None:
    entry = {
        "timestamp": utc_iso(),
        "service": SERVICE_NAME,
        "level": level,
        "event": event,
        "message": message,
    }
    entry.update(extra)
    print(json.dumps(entry), flush=True)


def emit_fault_burst(mode: str, reason: str) -> None:
    if mode == "error_spike":
        emit_log("ERROR", "upstream_timeout", "Upstream API timed out after 3000ms", reason=reason, status_code=502)
        emit_log("ERROR", "http_500_spike", "5xx error rate crossed 40% threshold", reason=reason, error_rate=42.5)
        emit_log("ERROR", "circuit_breaker_open", "Circuit breaker opened for downstream dependency", reason=reason)
    elif mode == "db_timeout":
        emit_log("WARNING", "db_pool_near_limit", "PostgreSQL connection pool utilization at 96%", active=96, max=100)
        emit_log("ERROR", "db_query_timeout", "OperationalError: connection pool exhausted after 5000ms", reason=reason, active=100, max=100)
        emit_log("ERROR", "health_degraded", "Readiness check failing due to database timeout", reason=reason)
    elif mode == "high_latency":
        emit_log("WARNING", "slow_query_detected", "Response latency crossed 1200ms threshold", reason=reason, latency_ms=1520)
        emit_log("WARNING", "sla_latency_warning", "p95 latency elevated above SLO target", reason=reason)
    elif mode == "memory_leak":
        emit_log("WARNING", "memory_pressure", "Heap memory usage exceeded 88% threshold", reason=reason, memory_percent=92.4)
        emit_log("ERROR", "gc_pause_warning", "Frequent garbage collection pauses detected", reason=reason, pause_ms=480)
    elif mode == "crash":
        emit_log("CRITICAL", "fatal_exception", "Unhandled fatal error — process terminating", reason=reason, exit_code=1)


def get_snapshot() -> dict:
    with state_lock:
        return dict(state)


def build_metrics() -> dict:
    snap = get_snapshot()
    mode = snap["mode"]
    uptime = round(time.time() - snap["started_at"], 2)

    if mode == "healthy":
        cpu = round(random.uniform(12.0, 24.0), 1)
        memory = round(random.uniform(30.0, 42.0), 1)
        latency_ms = random.randint(25, 65)
        error_rate = round(random.uniform(0.0, 0.5), 2)
        db_active = random.randint(6, 18)
    elif mode == "high_latency":
        cpu = round(random.uniform(55.0, 72.0), 1)
        memory = round(random.uniform(48.0, 60.0), 1)
        latency_ms = random.randint(1450, 1850)
        error_rate = round(random.uniform(2.0, 5.0), 2)
        db_active = random.randint(40, 65)
    elif mode == "error_spike":
        cpu = round(random.uniform(62.0, 84.0), 1)
        memory = round(random.uniform(52.0, 68.0), 1)
        latency_ms = random.randint(400, 900)
        error_rate = round(random.uniform(38.0, 55.0), 2)
        db_active = random.randint(35, 60)
    elif mode == "db_timeout":
        cpu = round(random.uniform(45.0, 68.0), 1)
        memory = round(random.uniform(58.0, 72.0), 1)
        latency_ms = random.randint(3200, 5000)
        error_rate = round(random.uniform(60.0, 85.0), 2)
        db_active = 100
    elif mode == "memory_leak":
        cpu = round(random.uniform(40.0, 62.0), 1)
        memory = round(random.uniform(90.0, 96.0), 1)
        latency_ms = random.randint(280, 620)
        error_rate = round(random.uniform(3.0, 8.0), 2)
        db_active = random.randint(25, 45)
    else:
        cpu = 0.0
        memory = 0.0
        latency_ms = 0
        error_rate = 100.0
        db_active = 0

    return {
        "service": SERVICE_NAME,
        "mode": mode,
        "cpu_percent": cpu,
        "memory_percent": memory,
        "avg_latency_ms": latency_ms,
        "error_rate_percent": error_rate,
        "request_count": snap["request_count"],
        "error_count": snap["error_count"],
        "db_pool_active": db_active,
        "db_pool_max": 100,
        "uptime_seconds": uptime,
        "timestamp": utc_iso(),
    }


def trigger_delayed_crash(reason: str) -> None:
    def _crash():
        time.sleep(0.5)
        emit_log("CRITICAL", "process_exit", "Container exiting with status 1", reason=reason)
        os._exit(1)

    threading.Thread(target=_crash, daemon=True).start()


class SimHandler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:
        return

    def _send_json(self, status_code: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict:
        raw_len = self.headers.get("Content-Length", "0")
        length = int(raw_len)
        if length == 0:
            return {}
        raw_body = self.rfile.read(length).decode("utf-8")
        parsed = json.loads(raw_body)
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def _handle_work(self) -> None:
        with state_lock:
            state["request_count"] += 1
            mode = state["mode"]

        if mode == "high_latency":
            time.sleep(1.5)
            emit_log("WARNING", "slow_request", "Simulated slow response on /work", latency_ms=1500)
            self._send_json(200, {"service": SERVICE_NAME, "ok": True, "mode": mode, "latency_ms": 1500})
            return

        if mode in ("error_spike", "db_timeout"):
            with state_lock:
                state["error_count"] += 1
            err_msg = "Database connection pool exhausted" if mode == "db_timeout" else "Simulated internal server error"
            emit_log("ERROR", "request_failed", err_msg, path="/work", status_code=500)
            self._send_json(500, {"service": SERVICE_NAME, "ok": False, "mode": mode, "error": err_msg})
            return

        self._send_json(200, {"service": SERVICE_NAME, "ok": True, "mode": mode})

    def do_GET(self) -> None:
        path = urlparse(self.path).path

        if path == "/":
            self._send_json(
                200,
                {
                    "service": SERVICE_NAME,
                    "endpoints": ["/health", "/metrics", "/work", "/simulate/state", "/simulate/fault", "/simulate/recover"],
                },
            )
            return

        if path == "/health":
            snap = get_snapshot()
            mode = snap["mode"]
            uptime = round(time.time() - snap["started_at"], 2)

            if mode == "high_latency":
                time.sleep(1.5)
                emit_log("WARNING", "health_slow", "Health endpoint latency elevated", latency_ms=1500)
                self._send_json(200, {"service": SERVICE_NAME, "status": "degraded", "mode": mode, "uptime_seconds": uptime, "timestamp": utc_iso()})
                return

            if mode == "memory_leak":
                emit_log("WARNING", "health_memory_pressure", "Service degraded due to high memory usage", memory_percent=92.4)
                self._send_json(200, {"service": SERVICE_NAME, "status": "degraded", "mode": mode, "uptime_seconds": uptime, "timestamp": utc_iso()})
                return

            if mode in ("error_spike", "db_timeout"):
                emit_log("ERROR", "health_check_failed", f"Health check returned 503 (mode={mode})", mode=mode)
                self._send_json(503, {"service": SERVICE_NAME, "status": "unhealthy", "mode": mode, "uptime_seconds": uptime, "timestamp": utc_iso()})
                return

            self._send_json(200, {"service": SERVICE_NAME, "status": "healthy", "mode": mode, "uptime_seconds": uptime, "timestamp": utc_iso()})
            return

        if path == "/metrics":
            self._send_json(200, build_metrics())
            return

        if path == "/simulate/state":
            snap = get_snapshot()
            snap["service"] = SERVICE_NAME
            self._send_json(200, snap)
            return

        if path == "/work":
            self._handle_work()
            return

        self._send_json(404, {"error": f"Unknown path: {path}"})

    def do_POST(self) -> None:
        path = urlparse(self.path).path

        if path == "/work":
            self._handle_work()
            return

        if path == "/simulate/fault":
            try:
                body = self._read_json_body()
            except (ValueError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": f"Invalid JSON body: {exc}"})
                return

            mode = body.get("mode")
            if mode not in ALLOWED_MODES:
                self._send_json(
                    400,
                    {"error": f"Invalid mode '{mode}'. Allowed: {sorted(ALLOWED_MODES)}"},
                )
                return

            reason = str(body.get("reason", "Manual fault injection"))[:300]
            with state_lock:
                state["mode"] = mode
                state["last_fault_at"] = utc_iso()
                state["fault_reason"] = reason

            emit_fault_burst(mode, reason)
            self._send_json(
                200,
                {
                    "service": SERVICE_NAME,
                    "mode": mode,
                    "reason": reason,
                    "message": f"Fault mode '{mode}' activated" if mode != "crash" else "Container crash scheduled in 0.5s",
                },
            )

            if mode == "crash":
                trigger_delayed_crash(reason)
            return

        if path == "/simulate/recover":
            with state_lock:
                previous_mode = state["mode"]
                state["mode"] = "healthy"
                state["last_fault_at"] = None
                state["fault_reason"] = None

            emit_log("INFO", "service_recovered", f"Service recovered from '{previous_mode}' to 'healthy'")
            self._send_json(
                200,
                {"service": SERVICE_NAME, "previous_mode": previous_mode, "mode": "healthy"},
            )
            return

        self._send_json(404, {"error": f"Unknown path: {path}"})


def run_healthcheck() -> int:
    url = f"http://127.0.0.1:{PORT}/health"
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            return 0 if response.status == 200 else 1
    except Exception:
        return 1


if __name__ == "__main__":
    if "--healthcheck" in sys.argv:
        sys.exit(run_healthcheck())

    emit_log("INFO", "service_started", f"{SERVICE_NAME} listening on port {PORT}")
    server = ThreadingHTTPServer(("0.0.0.0", PORT), SimHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        emit_log("INFO", "service_stopped", f"{SERVICE_NAME} shutting down")
        server.server_close()

