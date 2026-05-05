from fastapi import FastAPI

from app.api.jobs import router as jobs_router
from app.api.workers import router as workers_router
from app.api.admin import router as admin_router
from app.api.metrics import router as metrics_router


app = FastAPI(title="Reliable Job Scheduler")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(jobs_router, prefix="/api")
app.include_router(workers_router, prefix="/api")
app.include_router(admin_router, prefix="/api")
app.include_router(metrics_router)
