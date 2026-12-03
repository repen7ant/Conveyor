from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any

from fastapi import FastAPI

from conveyor.api.errors import Problem, install_handlers
from conveyor.api.routes import jobs, meta
from conveyor.api.security.ratelimit import Limiter
from conveyor.core.config import ApiSettings
from conveyor.core.log import configure_logging
from conveyor.infra.db.session import make_engine, make_sessionmaker
from conveyor.infra.queue import connect, declare_topology, open_channel
from conveyor.infra.storage import Storage


class ConveyorApp(FastAPI):
    def openapi(self) -> dict[str, Any]:
        if self.openapi_schema is None:
            schema = super().openapi()
            components = schema.setdefault("components", {}).setdefault("schemas", {})
            components["Problem"] = Problem.model_json_schema()
            for name in ("HTTPValidationError", "ValidationError"):
                components.pop(name, None)
            for path in schema["paths"].values():
                for operation in path.values():
                    operation["responses"].pop("422", None)
        return self.openapi_schema or {}


def create_app(settings: ApiSettings | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        resolved = settings or ApiSettings()
        configure_logging("api")
        engine = make_engine(resolved)
        async with AsyncExitStack() as stack:
            stack.push_async_callback(engine.dispose)
            app.state.storage = await stack.enter_async_context(
                Storage.open(resolved, public_url=resolved.public_url)
            )
            connection = await connect(resolved)
            stack.push_async_callback(connection.close)
            channel = await open_channel(connection)
            await declare_topology(channel)
            app.state.settings = resolved
            app.state.sessionmaker = make_sessionmaker(engine)
            app.state.connection = connection
            app.state.channel = channel
            app.state.key_limiter = Limiter()
            app.state.auth_limiter = Limiter()
            yield

    app = ConveyorApp(title="Conveyor", version="0.1.0", lifespan=lifespan)
    install_handlers(app)
    app.include_router(meta.router)
    app.include_router(jobs.router)
    return app
