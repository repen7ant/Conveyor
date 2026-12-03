import asyncio
import secrets
from collections.abc import AsyncIterator

import httpx
import pytest
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.api.errors import install_handlers
from conveyor.api.security.auth import require_key
from conveyor.api.security.ratelimit import Limiter
from conveyor.domain.keys import IssuedKey, issue_key, revoke_key

Sessions = async_sessionmaker[AsyncSession]


async def probe() -> None:
    return None


def frozen() -> float:
    return 0.0


def make_app(sessionmaker: Sessions) -> FastAPI:
    app = FastAPI()
    install_handlers(app)
    app.state.sessionmaker = sessionmaker
    app.state.key_limiter = Limiter(now=frozen)
    app.state.auth_limiter = Limiter(now=frozen)
    app.add_api_route("/probe", probe, dependencies=[Depends(require_key)])
    return app


@pytest.fixture
async def client(sessionmaker: Sessions) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(app=make_app(sessionmaker))
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def new_key(sessionmaker: Sessions, rate: int = 60) -> IssuedKey:
    async with sessionmaker() as session:
        return await issue_key(
            session, Fernet(Fernet.generate_key()), f"auth-{secrets.token_hex(8)}", rate=rate
        )


def random_key() -> str:
    return f"cvy_{secrets.token_hex(4)}_{secrets.token_urlsafe(32)}"


async def get(client: httpx.AsyncClient, key: str | None) -> httpx.Response:
    return await client.get("/probe", headers={} if key is None else {"X-API-Key": key})


def assert_unauthorized(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


async def test_no_key(client: httpx.AsyncClient) -> None:
    response = await get(client, None)

    assert_unauthorized(response)
    assert response.headers["www-authenticate"] == "APIKey"


async def test_wrong_key(client: httpx.AsyncClient) -> None:
    assert_unauthorized(await get(client, random_key()))


async def test_revoked_key(client: httpx.AsyncClient, sessionmaker: Sessions) -> None:
    issued = await new_key(sessionmaker)
    before = await get(client, issued.key)
    async with sessionmaker() as session:
        await revoke_key(session, issued.prefix)

    assert before.status_code == 200
    assert_unauthorized(await get(client, issued.key))


async def test_valid_key(client: httpx.AsyncClient, sessionmaker: Sessions) -> None:
    issued = await new_key(sessionmaker)

    assert (await get(client, issued.key)).status_code == 200


async def test_key_rate_limit(client: httpx.AsyncClient, sessionmaker: Sessions) -> None:
    issued = await new_key(sessionmaker, rate=3)
    statuses = [(await get(client, issued.key)).status_code for _ in range(3)]
    response = await get(client, issued.key)

    assert statuses == [200] * 3
    assert response.status_code == 429
    assert response.json()["code"] == "rate_limited"
    assert response.headers["retry-after"] == "20"


async def test_bruteforce(client: httpx.AsyncClient) -> None:
    responses = [await get(client, random_key()) for _ in range(12)]

    assert [response.status_code for response in responses] == [401] * 10 + [429] * 2
    assert {response.json()["code"] for response in responses[10:]} == {"too_many_auth_failures"}
    assert responses[-1].headers["retry-after"] == "6"


async def test_bruteforce_concurrent(client: httpx.AsyncClient) -> None:
    responses = await asyncio.gather(*(get(client, random_key()) for _ in range(20)))

    assert sorted(response.status_code for response in responses) == [401] * 10 + [429] * 10


async def test_missing_key_not_counted(client: httpx.AsyncClient) -> None:
    for _ in range(12):
        assert_unauthorized(await get(client, None))

    assert_unauthorized(await get(client, random_key()))


async def test_db_values_not_keys(client: httpx.AsyncClient, sessionmaker: Sessions) -> None:
    issued = await new_key(sessionmaker)
    async with sessionmaker() as session:
        row = (
            await session.execute(
                text("SELECT * FROM api_keys WHERE prefix = :prefix"), {"prefix": issued.prefix}
            )
        ).one()

    for value in row:
        if value is not None:
            assert_unauthorized(await get(client, str(value)))
    assert (await get(client, issued.key)).status_code == 200


async def test_app_checks_keys(
    app: FastAPI, api: httpx.AsyncClient, sessionmaker: Sessions
) -> None:
    app.add_api_route("/probe", probe, dependencies=[Depends(require_key)])
    issued = await new_key(sessionmaker)

    assert (await get(api, issued.key)).status_code == 200
    assert_unauthorized(await get(api, random_key()))
