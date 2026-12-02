from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from fastapi import FastAPI

from conveyor.api.app import create_app
from conveyor.core.config import ApiSettings, Settings
from conveyor.infra.storage import Storage


@asynccontextmanager
async def started(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=app)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(transport=transport, base_url="http://test") as client,
    ):
        yield client


@pytest.fixture(scope="session")
async def bucket(settings: Settings) -> None:
    async with Storage.open(settings) as storage:
        await storage.ensure_bucket()


@pytest.fixture
def app(api_settings: ApiSettings, bucket: None) -> FastAPI:
    return create_app(api_settings)


@pytest.fixture
async def api(app: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    async with started(app) as client:
        yield client
