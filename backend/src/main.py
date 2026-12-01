import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy.exc import SQLAlchemyError

from scripts.seed_demo import seed
from src.config import SEED_DEMO
from src.database import engine
from src.domain.spec import TITLE
from src.http_support import database_error, request_metadata
from src.models import metadata
from src.repositories.evidence import ensure_schema
from src.routes import auth, batches, runs, system


@asynccontextmanager
async def lifespan(_app):
    with engine.begin() as connection:
        metadata.create_all(connection)
        # 旧库则放宽内嵌证据列、补索引，使内容寻址签发路径可直接接管。
        ensure_schema(connection)
    if SEED_DEMO:
        try:
            seed()
        except Exception:
            logging.getLogger(__name__).exception("Could not install demo data")
    yield
    engine.dispose()


app = FastAPI(title=TITLE, lifespan=lifespan, docs_url=None, redoc_url=None)
app.middleware("http")(request_metadata)
app.add_exception_handler(SQLAlchemyError, database_error)
for section in (system, auth, batches, runs):
    app.include_router(section.router)
