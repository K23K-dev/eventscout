from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.assistant.router import create_assistant_router
from app.events.router import create_events_router
from app.settings import Settings

settings = Settings()
app = FastAPI(title="EventScout", version="0.1.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type"],
)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


app.include_router(create_events_router(settings))
app.include_router(create_assistant_router(settings))
