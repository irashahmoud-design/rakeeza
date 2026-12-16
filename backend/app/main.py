from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .budget import DAILY_MESSAGE, DailyLimitReached
from .config import get_settings
from .evaluations import dashboard_router
from .evaluations import router as evaluations_router
from .files import router as files_router
from .requirements import router as requirements_router

INDEX = Path(__file__).parent.parent / "static" / "index.html"

app = FastAPI(title="Rakeeza API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(DailyLimitReached)
def daily_limit(request, exc):
    return JSONResponse({"detail": {"code": "daily_limit", "message": DAILY_MESSAGE}}, status_code=429)


app.include_router(files_router)
app.include_router(requirements_router)
app.include_router(evaluations_router)
app.include_router(dashboard_router)


@app.get("/", include_in_schema=False)
def index():
    """Rakeeza dashboard served from the same server (same origin, no CORS)."""
    return FileResponse(INDEX, media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return Response(status_code=204)


@app.get("/api/health")
def health():
    return {"ok": True}
