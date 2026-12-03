from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from conveyor.api.app import create_app
from conveyor.core.config import ApiSettings
from tests.api.conftest import started


async def test_healthz(api: httpx.AsyncClient) -> None:
    response = await api.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_readyz_ready(api: httpx.AsyncClient) -> None:
    response = await api.get("/readyz")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "failed": []}


@pytest.mark.usefixtures("bucket")
@pytest.mark.parametrize(
    ("override", "part"),
    [({"storage_endpoint": "http://127.0.0.1:1"}, "storage"), ({"postgres_port": 1}, "db")],
)
async def test_readyz_part_down(
    api_settings: ApiSettings, override: dict[str, Any], part: str
) -> None:
    app = create_app(api_settings.model_copy(update=override))
    async with started(app) as client:
        response = await client.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "failed": [part]}


async def test_readyz_queue_down(app: FastAPI, api: httpx.AsyncClient) -> None:
    await app.state.connection.close()

    response = await api.get("/readyz")

    assert response.status_code == 503
    assert response.json() == {"status": "not_ready", "failed": ["queue"]}


async def test_formats(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/v1/formats")

    assert response.status_code == 200
    [image] = response.json()
    assert image["type"] == "image"
    assert image["inputs"] == ["jpg", "png", "webp", "heic", "avif", "gif", "bmp", "tiff"]
    assert image["outputs"] == ["jpg", "png", "webp", "avif", "pdf"]
    assert image["max_size_bytes"] == 20971520
    assert image["timeout_seconds"] == 30
    assert image["max_output_pixels"] == {"avif": 12_000_000, "webp": 24_000_000}
    assert set(image["params"]["properties"]) == {"width"}


async def test_unknown_path(api: httpx.AsyncClient) -> None:
    response = await api.get("/api/v1/nope")

    assert response.status_code == 404
    assert response.headers["content-type"] == "application/problem+json"
    assert response.json()["code"] == "not_found"


async def test_method_not_allowed(api: httpx.AsyncClient) -> None:
    response = await api.post("/healthz")

    assert response.status_code == 405
    assert response.json()["code"] == "method_not_allowed"
