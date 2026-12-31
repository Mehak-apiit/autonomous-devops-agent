import json
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, status
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.agent.checkpointer import get_checkpointer_backend, get_shared_checkpointer

router = APIRouter(tags=["Dashboard UI"])

STATIC_HTML = Path(__file__).resolve().parent.parent / "static" / "index.html"
EVAL_REPORT_PATH = Path(__file__).resolve().parent.parent.parent / "eval" / "last_run.json"

ALLOWED_SIM_SERVICES = {
    "sim-order-service": "http://127.0.0.1:8101",
    "sim-auth-service": "http://127.0.0.1:8102",
}

ALLOWED_FAULTS = {
    "healthy",
    "high_latency",
    "error_spike",
    "db_timeout",
    "memory_leak",
    "crash",
}


class FaultInjectBody(BaseModel):
    mode: str


@router.get("/dashboard", include_in_schema=False)
def serve_dashboard() -> FileResponse:
    if not STATIC_HTML.exists():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Dashboard file app/static/index.html not found.",
        )
    return FileResponse(STATIC_HTML, media_type="text/html")


@router.get("/api/v1/ui/overview")
async def get_ui_overview() -> dict[str, Any]:
    # Ensure checkpointer is initialized so UI shows live backend ("postgres" / "memory")
    get_shared_checkpointer()
    services: list[dict[str, Any]] = []

    async with httpx.AsyncClient(timeout=2.5) as client:
        for name, base_url in ALLOWED_SIM_SERVICES.items():
            entry: dict[str, Any] = {
                "service": name,
                "url": base_url,
                "reachable": False,
                "http_code": None,
                "mode": "unreachable",
                "request_count": 0,
                "error_count": 0,
                "fault_reason": None,
            }
            try:
                h_resp = await client.get(f"{base_url}/health")
                s_resp = await client.get(f"{base_url}/simulate/state")
                entry["reachable"] = True
                entry["http_code"] = h_resp.status_code
                if s_resp.status_code == 200:
                    data = s_resp.json()
                    entry["mode"] = data.get("mode", "unknown")
                    entry["request_count"] = data.get("request_count", 0)
                    entry["error_count"] = data.get("error_count", 0)
                    entry["fault_reason"] = data.get("fault_reason")
            except Exception:
                pass
            services.append(entry)

    eval_summary: dict[str, Any] | None = None
    if EVAL_REPORT_PATH.exists():
        try:
            eval_summary = json.loads(EVAL_REPORT_PATH.read_text(encoding="utf-8"))
        except Exception:
            eval_summary = None

    return {
        "checkpointer_backend": get_checkpointer_backend(),
        "services": services,
        "eval_summary": eval_summary,
    }


@router.post("/api/v1/ui/services/{service_name}/fault")
async def inject_service_fault(service_name: str, body: FaultInjectBody) -> dict[str, Any]:
    if service_name not in ALLOWED_SIM_SERVICES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Service '{service_name}' is not in simulation allowlist.",
        )
    if body.mode not in ALLOWED_FAULTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid fault mode '{body.mode}'.",
        )
    base_url = ALLOWED_SIM_SERVICES[service_name]
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(f"{base_url}/simulate/fault", json={"mode": body.mode})
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)
    return resp.json()


@router.post("/api/v1/ui/services/{service_name}/recover")
async def recover_service(service_name: str) -> dict[str, Any]:
    if service_name not in ALLOWED_SIM_SERVICES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Service '{service_name}' is not in simulation allowlist.",
        )
    base_url = ALLOWED_SIM_SERVICES[service_name]
    async with httpx.AsyncClient(timeout=5.0) as client:
        resp = await client.post(f"{base_url}/simulate/recover")
    if resp.status_code != 200:
        raise HTTPException(status_code=resp.status_code, detail=resp.text)
    return resp.json()
