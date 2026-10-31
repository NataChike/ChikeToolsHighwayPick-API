import logging
<<<<<<< HEAD
=======
from contextlib import asynccontextmanager
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.routes import route, osrm


logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

<<<<<<< HEAD
app = FastAPI(title="ChikeToolsHighwayPickAPI")
=======
@asynccontextmanager
async def lifespan(app: FastAPI):
    # OSRM integration reads fares only; no HERE client or DB schema migration.
    yield


app = FastAPI(title="ChikeToolsHighwayPickAPI", lifespan=lifespan)
>>>>>>> e4f8f508c694af05d434edec0af347309ba5d666

app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.frontend_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(route.router)
app.include_router(osrm.router)


@app.get("/health")
async def health():
    return {"status": "ok"}
