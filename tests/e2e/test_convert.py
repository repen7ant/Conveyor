import io
import json
import os
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
from PIL import Image

from tests.samples import make_jpeg

pytestmark = pytest.mark.e2e

BASE_URL = os.environ.get("E2E_BASE_URL", "http://localhost:8090")
POLL_S = 0.5
WAIT_S = 30


@pytest.fixture(scope="module")
def client() -> Iterator[httpx.Client]:
    key = os.environ.get("E2E_API_KEY")
    if not key:
        pytest.fail("E2E_API_KEY is not set: create one with `make key name=e2e` and export it")
    with httpx.Client(base_url=BASE_URL, headers={"X-API-Key": key}, timeout=30) as client:
        yield client


def create(
    client: httpx.Client, content: bytes, target: str, params: dict[str, Any] | None = None
) -> str:
    data = {"target_format": target}
    if params:
        data["params"] = json.dumps(params)
    response = client.post("/api/v1/jobs", data=data, files={"file": ("upload", content)})
    assert response.status_code == 202, response.text
    job_id: str = response.json()["job_id"]
    return job_id


def finished(client: httpx.Client, job_id: str) -> dict[str, Any]:
    deadline = time.monotonic() + WAIT_S
    while True:
        job: dict[str, Any] = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        assert time.monotonic() < deadline, f"job {job_id} is still {job['status']}"
        time.sleep(POLL_S)


def result(client: httpx.Client, job_id: str) -> bytes:
    response = client.get(f"/api/v1/jobs/{job_id}/result")
    assert response.status_code == 302, response.text
    location = httpx.URL(response.headers["location"])
    assert location.port == httpx.URL(BASE_URL).port
    assert location.path.startswith("/files/results/")
    return httpx.get(location, timeout=30).raise_for_status().content


def test_jpeg_to_webp(client: httpx.Client) -> None:
    job_id = create(client, make_jpeg(2000, 1500, exif_gps=True), "webp", {"width": 1280})

    assert finished(client, job_id)["status"] == "done"
    with Image.open(io.BytesIO(result(client, job_id))) as image:
        assert image.format == "WEBP"
        assert image.size == (1280, 960)
        assert not image.getexif()


def test_jpeg_to_pdf(client: httpx.Client) -> None:
    job_id = create(client, make_jpeg(640, 480), "pdf")

    assert finished(client, job_id)["status"] == "done"
    assert result(client, job_id).startswith(b"%PDF")


def test_huge_dimensions(client: httpx.Client) -> None:
    buffer = io.BytesIO()
    Image.new("1", (20000, 20000)).save(buffer, "PNG")
    huge = create(client, buffer.getvalue(), "webp")
    after = create(client, make_jpeg(640, 480), "webp")

    job = finished(client, huge)
    assert job["status"] == "failed"
    assert job["error"]["code"] == "bad_input"
    assert finished(client, after)["status"] == "done"


def test_sources_not_exposed(client: httpx.Client) -> None:
    job_id = create(client, make_jpeg(64, 48), "webp")
    finished(client, job_id)

    assert httpx.get(f"{BASE_URL}/files/sources/{job_id}", timeout=30).status_code == 404
