import asyncio
import logging
from pathlib import Path
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes import route
from app.services import here_routes, toll_store


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

@asynccontextmanager
async def lifespan(app: FastAPI):
    await asyncio.to_thread(toll_store.migrate, Path(__file__).resolve().parent / settings.toll_rates_db_path)
    await here_routes.initialize()
    try:
        yield
    finally:
        await here_routes.close()


app = FastAPI(title="ChikeToolsHighwayPickAPI", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(route.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
