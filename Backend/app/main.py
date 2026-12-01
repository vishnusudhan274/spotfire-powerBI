from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.db import ensure_schema_compatibility
from app.agent_launcher import ensure_watcher

# Modular routers
from app.routers import (
    uploads,
    extraction,
    inventory,
    assessment,
    runs,
    projects,
    applications,
    certification,
    validation,
    journeys,
    reviews,
    desktop,
    oracle,
    journey_oracle,
    journey_def,
    run_oracle,
    tableau_extension,
)

# Stage sign-off router (certification_signoffs.py).
# It works whether the file is in app/ or in app/routers/.
try:
    from app import certification_signoffs
except ImportError:
    from app.routers import certification_signoffs


@asynccontextmanager
async def lifespan(app: FastAPI):
    try:
        ensure_schema_compatibility()
    except Exception as exc:
        print(
            f"PostgreSQL compatibility check: {exc}"
        )

    from app.desktop import settings as _desk
    if _desk.enabled():
        print(f"Power BI DESKTOP target ENABLED. Agent upload URL: {_desk.public_url()}")
        # Start the Power BI Desktop watcher so nobody has to run watch_assurebi.ps1 by hand.
        print("Desktop watcher:", ensure_watcher())
    else:
        print("WARNING: Desktop target is OFF - set ASSUREBI_TARGET_MODE=DESKTOP in Backend/.env. "
              "Build/Refresh/Compare/Replay will be SKIPPED.")

    print(
        "Backend ready. Waiting for dynamic .dxp upload..."
    )

    import asyncio
    watcher = None
    if _desk.enabled():
        from app.desktop import spotfire_watch
        watcher = asyncio.create_task(spotfire_watch.watch_loop())

    yield

    if watcher:
        watcher.cancel()


app = FastAPI(
    title="Spotfire to Power BI Migration Assurance API",
    version="1.0.0",
    lifespan=lifespan,
)


# ============================================================================
# CORS
# ============================================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ],
    allow_credentials=True,
    allow_methods=[
        "GET",
        "POST",
        "PUT",
        "PATCH",
        "DELETE",
        "OPTIONS",
    ],
    allow_headers=[
        "Content-Type",
        "Authorization",
        "Accept",
        "Idempotency-Key",
        "X-User-Name",
        "X-User-Role",
        "X-Tenant-Id",
        "x-user-name",
        "x-user-role",
        "x-tenant-id",
    ],
    expose_headers=["*"],
)


# ============================================================================
# REGISTER ROUTERS
# ============================================================================

app.include_router(uploads.router)
app.include_router(extraction.router)
app.include_router(inventory.router)
app.include_router(assessment.router)

# Existing run APIs
app.include_router(runs.router)

# New persistent Migration Workbench state APIs
app.include_router(runs.migration_state_router)

app.include_router(projects.router)
app.include_router(applications.router)
app.include_router(certification.router)
app.include_router(certification.v1_router)

# Stage sign-offs (Stage 7). No prefix: the Vite proxy already removes /api.
app.include_router(certification_signoffs.router)

app.include_router(validation.router)
app.include_router(journeys.router)
app.include_router(reviews.router)
app.include_router(desktop.router)
app.include_router(oracle.router)
app.include_router(journey_oracle.router)
app.include_router(journey_def.router)
app.include_router(run_oracle.router)
app.include_router(tableau_extension.router)


# ============================================================================
# HEALTH
# ============================================================================

@app.get("/v1/powerbi/status")
async def powerbi_status():
    from app.desktop import settings as _desk
    return {"enabled": _desk.enabled(), "targetMode": "DESKTOP" if _desk.enabled() else None,
            "publicUrl": _desk.public_url(), "ready": _desk.enabled()}


@app.get("/health")
async def health_check():
    return {
        "status": "HEALTH" if False else "HEALTHY",
        "service": "Migration Assurance API",
    }