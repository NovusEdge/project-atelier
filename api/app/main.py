from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dbos import DBOS
from fastapi import FastAPI
from fastapi.routing import APIRoute

from app.config import get_settings
from app.db import Base, get_engine
from app.routes import router
from app.web_proxy import router as web_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # No migrations: tables are created on start, and create_all never changes an existing table.
    Base.metadata.create_all(get_engine())
    st = get_settings()
    if not st.dbos_enabled:
        yield
        return
    # Its checkpoints live in the `dbos` schema of the same database. On launch DBOS resumes
    # every pending workflow, which is how a restarted API picks its runs back up. It resumes
    # only workflows of its own application version, which by default is a hash of the code,
    # so a deploy would orphan runs in flight. The version is the fixed string "atelier-1", kept
    # constant so a deploy resumes runs in flight; changing it orphans every workflow still running.
    DBOS(
        config={
            "name": "atelier",
            "system_database_url": st.database_url.get_secret_value(),
            "application_version": "atelier-1",
        }
    )
    DBOS.launch()
    yield
    DBOS.destroy()


def _operation_id(route: APIRoute) -> str:
    # The web client names its functions after operation IDs.
    return route.name


app = FastAPI(title="atelier", lifespan=lifespan, generate_unique_id_function=_operation_id)
app.include_router(router)
app.include_router(web_router)


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
