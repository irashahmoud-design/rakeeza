from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from .config import get_settings
from .evaluations import router as evaluations_router
from .files import router as files_router
from .requirements import router as requirements_router

app = FastAPI(title="Rakeeza API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in get_settings().cors_origins.split(",") if o.strip()],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(files_router)
app.include_router(requirements_router)
app.include_router(evaluations_router)


@app.get("/api/health")
def health():
    return {"ok": True}
