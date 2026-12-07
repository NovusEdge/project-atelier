from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager

from dbos import DBOS
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from app import board, gpubox, lead, tracks
from app.config import get_settings
from app.db import Base, get_engine, schema_problems
from app.llm_gateway import router as llm_router
from app.logs import configure as configure_logging
from app.net import node, registry
from app.owner import OwnerCheck
from app.projects import router as projects_router
from app.reading import router as reading_router
from app.routes import router
from app.web_proxy import router as web_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
    # No migrations: tables are created on start, and create_all never changes an existing table.
    Base.metadata.create_all(get_engine())
    st = get_settings()
    is_registry = st.mode == "registry"
    # A node's table older than its model stops the API here instead of failing a request later.
    # A registry reads none of the run tables, and its database may hold empty old-shape copies
    # that create_all made before.
    problems = schema_problems(get_engine()) if not is_registry else []
    if problems:
        raise RuntimeError(
            "The database predates this version of the API: "
            + "; ".join(problems)
            + ". The API has no migrations: recreate the database."
        )
    if not is_registry:
        tracks.harness_version()
    if not st.dbos_enabled:
        yield
        return
    # Its checkpoints live in the `dbos` schema of the same database. On launch DBOS resumes
    # every pending workflow, which is how a restarted API picks its runs back up. It resumes
    # only workflows of its own application version, which by default is a hash of the code,
    # so a deploy would orphan runs in flight. The version is a fixed string, kept constant so
    # a deploy resumes runs in flight; changing it orphans every workflow still running. A
    # registry takes its own name and version, so a node and a registry that share a database
    # do not resume each other's workflows.
    if not is_registry:
        lead.register()
    DBOS(
        config={
            "name": "atelier-registry" if is_registry else "atelier",
            "system_database_url": st.database_url.get_secret_value(),
            "application_version": "atelier-registry-1" if is_registry else "atelier-1",
        }
    )
    DBOS.launch()
    if is_registry:
        registry.queue = await DBOS.register_queue_async("ingest", worker_concurrency=2)
        # Once per start, under a fresh id, so a changed trusted-nodes list reaches Tap.
        await DBOS.start_workflow_async(registry.track_nodes_workflow)
    elif st.node_did and st.node_app_password.get_secret_value():
        # Once per start, under a fresh id: a workflow that ended in error never runs again under
        # its own id, and putRecord with unchanged content is harmless.
        await DBOS.start_workflow_async(node.node_record_workflow)
    if not is_registry:
        await lead.resume_stuck_turns()
        await gpubox.resume()
        await gpubox.schedule_sweep()
    yield
    DBOS.destroy()


def _operation_id(route: APIRoute) -> str:
    # The web client names its functions after operation IDs.
    return route.name


def health() -> dict[str, str]:
    return {"status": "ok"}


def create_app() -> FastAPI:
    """The node's API, or with MODE=registry the network's appview."""
    configure_logging()
    app = FastAPI(title="atelier", lifespan=lifespan, generate_unique_id_function=_operation_id)
    if get_settings().mode == "registry":
        # A registry is public: it never mounts the run API or the model gateway, which spends
        # the operator's provider key.
        app.include_router(registry.router)
    else:
        app.include_router(router)
        app.include_router(projects_router)
        app.include_router(web_router)
        app.include_router(llm_router)
        app.include_router(reading_router)
        app.include_router(board.router)
        app.include_router(gpubox.owner_router)
        app.include_router(gpubox.vm_router)
        app.include_router(node.router)
        # Added before CORS so CORS is outermost and answers preflights, which carry no login.
        app.add_middleware(OwnerCheck)
        app.add_middleware(
            CORSMiddleware,
            allow_origins=get_settings().web_origins,
            allow_credentials=True,  # the publish page sends the owner's login to a node
            allow_methods=["GET", "PUT", "POST"],
            allow_headers=["content-type", "authorization"],
        )
    app.add_api_route("/api/health", health, methods=["GET"])
    if get_settings().mode == "registry":
        registry.serve_web(app)
    return app


app = create_app()
