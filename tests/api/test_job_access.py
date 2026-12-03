import uuid
from typing import Any

import httpx
import pytest
from sqlalchemy import func, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from types_aiobotocore_s3 import S3Client

from conveyor.core.config import ApiSettings
from conveyor.domain.keys import IssuedKey
from conveyor.infra.db.models import Job
from tests.api.conftest import make_key
from tests.samples import make_jpeg

Sessions = async_sessionmaker[AsyncSession]

BUCKET = "files"


def headers(key: IssuedKey) -> dict[str, str]:
    return {"X-API-Key": key.key}


async def create(api: httpx.AsyncClient, key: IssuedKey) -> tuple[str, str]:
    response = await api.post(
        "/api/v1/jobs",
        files=[("target_format", (None, "webp")), ("file", ("photo.jpg", make_jpeg(64, 48)))],
        headers=headers(key),
    )
    assert response.status_code == 202
    return response.json()["job_id"], response.headers["x-trace-id"]


async def set_job(sessionmaker: Sessions, job_id: str, **values: Any) -> None:
    async with sessionmaker() as session:
        await session.execute(update(Job).where(Job.id == uuid.UUID(job_id)).values(**values))
        await session.commit()


async def finish(sessionmaker: Sessions, job_id: str, status: str, **values: Any) -> None:
    await set_job(
        sessionmaker,
        job_id,
        status=status,
        started_at=func.now(),
        finished_at=func.now() + func.make_interval(0, 0, 0, 0, 0, 0, 3),
        **values,
    )


async def test_get_queued(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    job_id, trace_id = await create(api, api_key)
    response = await api.get(f"/api/v1/jobs/{job_id}", headers=headers(api_key))

    assert response.status_code == 200
    job = response.json()
    assert job["id"] == job_id
    assert (job["type"], job["source_format"], job["target_format"]) == ("image", "jpg", "webp")
    assert job["params"] == {}
    assert job["status"] == "queued"
    assert job["attempts"] == 0
    assert job["error"] is None
    assert job["started_at"] is None
    assert job["queue_seconds"] is None
    assert job["processing_seconds"] is None
    assert job["trace_id"] == trace_id


async def test_get_finished(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions
) -> None:
    done_id, _ = await create(api, api_key)
    failed_id, _ = await create(api, api_key)
    await finish(sessionmaker, done_id, "done", attempts=1)
    message = "The file is damaged or its content is not supported."
    await finish(sessionmaker, failed_id, "failed", error_code="bad_input", error=message)

    done = (await api.get(f"/api/v1/jobs/{done_id}", headers=headers(api_key))).json()
    failed = (await api.get(f"/api/v1/jobs/{failed_id}", headers=headers(api_key))).json()

    assert done["status"] == "done"
    assert done["attempts"] == 1
    assert done["queue_seconds"] >= 0
    assert done["processing_seconds"] == pytest.approx(3, abs=0.1)
    assert done["finished_at"].endswith("Z")
    assert failed["status"] == "failed"
    assert failed["error"] == {"code": "bad_input", "message": message}


async def test_foreign_job(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions
) -> None:
    job_id, _ = await create(api, api_key)
    stranger = await make_key(sessionmaker)
    random_id = uuid.uuid4()

    for path in ("/api/v1/jobs/{}", "/api/v1/jobs/{}/result"):
        missing = await api.get(path.format(random_id), headers=headers(stranger))
        for _ in range(100):
            response = await api.get(path.format(job_id), headers=headers(stranger))
            assert (response.status_code, response.json()) == (404, missing.json())
    missing = await api.delete(f"/api/v1/jobs/{random_id}", headers=headers(stranger))
    for _ in range(100):
        response = await api.delete(f"/api/v1/jobs/{job_id}", headers=headers(stranger))
        assert (response.status_code, response.json()) == (404, missing.json())

    own = await api.get(f"/api/v1/jobs/{job_id}", headers=headers(api_key))
    assert own.json()["status"] == "queued"


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/jobs/abc"),
        ("DELETE", "/api/v1/jobs/abc"),
        ("GET", "/api/v1/jobs/abc/result"),
    ],
)
async def test_invalid_id(
    api: httpx.AsyncClient, api_key: IssuedKey, method: str, path: str
) -> None:
    response = await api.request(method, path, headers=headers(api_key))

    assert response.status_code == 404
    assert response.json()["code"] == "not_found"


async def test_cancel(api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions) -> None:
    job_id, _ = await create(api, api_key)
    busy_id, _ = await create(api, api_key)
    await set_job(sessionmaker, busy_id, status="processing", started_at=func.now())

    cancelled = await api.delete(f"/api/v1/jobs/{job_id}", headers=headers(api_key))
    again = await api.delete(f"/api/v1/jobs/{job_id}", headers=headers(api_key))
    busy = await api.delete(f"/api/v1/jobs/{busy_id}", headers=headers(api_key))
    job = (await api.get(f"/api/v1/jobs/{job_id}", headers=headers(api_key))).json()

    assert cancelled.status_code == 204
    assert cancelled.content == b""
    assert job["status"] == "cancelled"
    assert job["finished_at"] is not None
    assert (again.status_code, again.json()["code"]) == (409, "not_cancellable")
    assert (busy.status_code, busy.json()["code"]) == (409, "not_cancellable")


async def test_result_not_ready(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    job_id, _ = await create(api, api_key)
    response = await api.get(f"/api/v1/jobs/{job_id}/result", headers=headers(api_key))

    assert response.status_code == 409
    assert response.json()["code"] == "result_unavailable"
    assert "queued" in response.json()["detail"]


async def test_result_redirect(
    api: httpx.AsyncClient,
    api_key: IssuedKey,
    sessionmaker: Sessions,
    s3: S3Client,
    api_settings: ApiSettings,
) -> None:
    job_id, _ = await create(api, api_key)
    result = f"results/{job_id}.webp"
    await s3.put_object(Bucket=BUCKET, Key=result, Body=b"converted")
    await finish(sessionmaker, job_id, "done", result_object=result)

    response = await api.get(f"/api/v1/jobs/{job_id}/result", headers=headers(api_key))

    assert response.status_code == 302
    location = response.headers["location"]
    assert location.startswith(f"{api_settings.public_url}/files/results/")
    assert "X-Amz-Expires=900" in location
    async with httpx.AsyncClient() as client:
        assert (await client.get(location)).content == b"converted"


async def test_result_expired(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions
) -> None:
    job_id, _ = await create(api, api_key)
    await finish(sessionmaker, job_id, "done", result_object=f"results/{job_id}.webp")

    response = await api.get(f"/api/v1/jobs/{job_id}/result", headers=headers(api_key))

    assert response.status_code == 410
    assert response.json()["code"] == "result_expired"
