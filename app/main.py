from contextlib import asynccontextmanager
from app.api.verification import router as verification_router
from app.api.workflows import router as workflows_router
from app.api.reports import router as reports_router
from app.api.ui import router as ui_router

from fastapi import FastAPI, HTTPException

from app.api.diagnostics import router as diagnostics_router
from app.api.incidents import router as incidents_router
from app.api.investigations import router as investigations_router
from app.core.config import get_settings
from app.core.database import check_db_connection, create_db_and_tables
from app.api.remediation import router as remediation_router

settings = get_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    create_db_and_tables()
    yield


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    debug=settings.debug,
    lifespan=lifespan,
)

app.include_router(incidents_router)
app.include_router(diagnostics_router)
app.include_router(investigations_router)
app.include_router(remediation_router)
app.include_router(verification_router)
app.include_router(reports_router)
app.include_router(workflows_router)
app.include_router(ui_router)


@app.get("/health", tags=["System"])
def health_check():
    return {
        "status": "ok",
        "service": settings.app_name,
        "environment": settings.app_env,
    }


@app.get("/health/db", tags=["System"])
def db_health_check():
    try:
        check_db_connection()
        return {"status": "ok", "database": "connected"}
    except Exception as exc:
        detail = f"Database connection failed: {exc}" if settings.debug else "Database unavailable"
        raise HTTPException(status_code=503, detail=detail)
