import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.exc import OperationalError

from conveyor.api.errors import ApiError, install_handlers
from conveyor.infra.queue import QueueUnavailable
from conveyor.infra.storage import StorageUnavailable


def make_app() -> FastAPI:
    app = FastAPI()
    install_handlers(app)

    @app.get("/api-error")
    async def api_error() -> None:
        raise ApiError(429, "rate_limited", "Too many requests.", headers={"Retry-After": "7"})

    @app.get("/storage-down")
    async def storage_down() -> None:
        raise StorageUnavailable("refused")

    @app.get("/queue-down")
    async def queue_down() -> None:
        raise QueueUnavailable("refused")

    @app.get("/db-down")
    async def db_down() -> None:
        raise OperationalError("SELECT 1", {}, Exception("refused"))

    @app.get("/validate")
    async def validate(n: int) -> int:
        return n

    return app


async def call(path: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=make_app())
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.get(path)


async def test_api_error() -> None:
    response = await call("/api-error")

    assert response.status_code == 429
    assert response.headers["content-type"] == "application/problem+json"
    assert response.headers["retry-after"] == "7"
    assert response.json() == {
        "type": "about:blank",
        "title": "Too Many Requests",
        "status": 429,
        "detail": "Too many requests.",
        "code": "rate_limited",
    }


@pytest.mark.parametrize("path", ["/storage-down", "/queue-down", "/db-down"])
async def test_dependency_down(path: str) -> None:
    response = await call(path)

    assert response.status_code == 503
    assert response.headers["retry-after"] == "10"
    assert response.json()["code"] == "unavailable"


async def test_validation_error() -> None:
    response = await call("/validate?n=abc")

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
