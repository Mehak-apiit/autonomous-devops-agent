import httpx

ORDER_URL = "http://127.0.0.1:8101"
AUTH_URL = "http://127.0.0.1:8102"


def test_simulation_services_healthy():
    for base_url, service_name in ((ORDER_URL, "sim-order-service"), (AUTH_URL, "sim-auth-service")):
        resp = httpx.get(f"{base_url}/health", timeout=5)
        assert resp.status_code == 200
        data = resp.json()
        assert data["service"] == service_name
        assert data["status"] == "healthy"
        assert data["mode"] == "healthy"


def test_metrics_endpoint_fields():
    resp = httpx.get(f"{ORDER_URL}/metrics", timeout=5)
    assert resp.status_code == 200
    data = resp.json()
    for key in (
        "service",
        "mode",
        "cpu_percent",
        "memory_percent",
        "avg_latency_ms",
        "error_rate_percent",
        "db_pool_active",
        "db_pool_max",
    ):
        assert key in data


def test_fault_injection_and_recovery():
    try:
        fault_resp = httpx.post(
            f"{ORDER_URL}/simulate/fault",
            json={"mode": "db_timeout", "reason": "pytest db saturation check"},
            timeout=5,
        )
        assert fault_resp.status_code == 200

        health_resp = httpx.get(f"{ORDER_URL}/health", timeout=5)
        assert health_resp.status_code == 503
        assert health_resp.json()["status"] == "unhealthy"

        metrics_resp = httpx.get(f"{ORDER_URL}/metrics", timeout=5)
        assert metrics_resp.status_code == 200
        assert metrics_resp.json()["db_pool_active"] == 100

        work_resp = httpx.get(f"{ORDER_URL}/work", timeout=5)
        assert work_resp.status_code == 500
    finally:
        recover_resp = httpx.post(f"{ORDER_URL}/simulate/recover", timeout=5)
        assert recover_resp.status_code == 200

    restored = httpx.get(f"{ORDER_URL}/health", timeout=5)
    assert restored.status_code == 200
    assert restored.json()["mode"] == "healthy"


def test_invalid_fault_mode_returns_400():
    resp = httpx.post(
        f"{AUTH_URL}/simulate/fault",
        json={"mode": "non_existent_mode"},
        timeout=5,
    )
    assert resp.status_code == 400
