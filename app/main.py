from fastapi import FastAPI

app = FastAPI(title="Reliable Job Scheduler")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}