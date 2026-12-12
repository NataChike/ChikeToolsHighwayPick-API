import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes import address_suggest, route, osrm, geocoding
from app.routes.address_suggest import service


logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s"
)

logging.getLogger("httpx").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(_app: FastAPI):

    # 起動時
    await service.start()

    yield

    # 終了時
    await service.close()


app = FastAPI(
    title="ChikeToolsHighwayPickAPI",
    lifespan=lifespan
)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


app.include_router(route.router)
app.include_router(osrm.router)
app.include_router(geocoding.router)
app.include_router(address_suggest.router)


@app.get("/health")
async def health():
    return {"status": "ok"}