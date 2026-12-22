"""Data-plane entry point. Only liveness is implemented in phase one."""
from fastapi import FastAPI

app = FastAPI(title="Tomato AI Gateway", version="0.1.0")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "gateway"}
