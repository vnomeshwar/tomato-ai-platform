"""Control-plane entry point, isolated from the completion request path."""
from fastapi import FastAPI

app = FastAPI(title="Tomato AI Control Plane", version="0.1.0")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": "control-plane"}
