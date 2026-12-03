import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.api.app import create_app
from conveyor.core.config import ApiSettings, Settings
from conveyor.domain.keys import IssuedKey, issue_key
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


async def make_key(sessionmaker: async_sessionmaker[AsyncSession]) -> IssuedKey:
    async with sessionmaker() as session:
        return await issue_key(
            session, Fernet(Fernet.generate_key()), f"test-{uuid.uuid4().hex}", rate=100_000
        )


@pytest.fixture
async def api_key(sessionmaker: async_sessionmaker[AsyncSession]) -> IssuedKey:
    return await make_key(sessionmaker)
