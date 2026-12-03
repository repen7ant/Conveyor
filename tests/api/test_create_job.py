import re
import uuid
from collections.abc import AsyncIterator, Iterable, MutableMapping
from typing import Any

import httpx
import pytest
from aio_pika.abc import AbstractQueue
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from starlette.requests import ClientDisconnect
from types_aiobotocore_s3 import S3Client

from conveyor.api.uploads.multipart import FIELD_LIMIT
from conveyor.core.config import Settings
from conveyor.domain.keys import IssuedKey
from conveyor.infra.db.models import ApiKey, Job
from conveyor.infra.queue import JobMessage, QueueUnavailable, connect
from tests.samples import make_jpeg, make_png

MIB = 1024 * 1024
URL = "/api/v1/jobs"
BUCKET = "files"
BOUNDARY = "conveyor-test-boundary"
MULTIPART = {"Content-Type": f"multipart/form-data; boundary={BOUNDARY}"}
PHOTO = make_jpeg(64, 48)

Sessions = async_sessionmaker[AsyncSession]
Part = tuple[str, tuple[str | None, bytes | str] | tuple[str | None, bytes, str]]

FAKES = {
    "pe": b"MZ\x90\x00\x03\x00\x00\x00\x04\x00\x00\x00\xff\xff" + bytes(100),
    "elf": b"\x7fELF\x02\x01\x01\x00" + bytes(100),
    "zip": b"PK\x03\x04\x14\x00\x00\x00\x08\x00" + bytes(100),
    "gzip": b"\x1f\x8b\x08\x00\x00\x00\x00\x00\x00\x03" + bytes(100),
    "pdf": b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n1 0 obj\n<<>>\nendobj\n",
    "text": b"hello world, this is plain text\n",
    "html": b"<!DOCTYPE html><html><body>hi</body></html>\n",
    "shell": b"#!/bin/sh\necho hi\n",
    "json": b'{"a": 1, "b": [1, 2, 3]}\n',
    "mp3": b"ID3\x04\x00\x00\x00\x00\x00\x00\xff\xfb\x90\x64" + bytes(200),
}


def field(name: str, value: str) -> Part:
    return (name, (None, value))


def file_part(
    data: bytes, filename: str | None = "photo.jpg", content_type: str = "image/jpeg"
) -> Part:
    return ("file", (filename, data, content_type))


def form(*extra: Part, file: bytes = PHOTO) -> list[Part]:
    return [field("target_format", "webp"), file_part(file), *extra]


async def send(
    api: httpx.AsyncClient,
    key: IssuedKey,
    parts: list[Part],
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    return await api.post(URL, files=parts, headers={"X-API-Key": key.key, **(headers or {})})


def part_head(name: str, filename: str | None = None, content_type: str | None = None) -> bytes:
    disposition = f'form-data; name="{name}"'
    if filename:
        disposition += f'; filename="{filename}"'
    head = f"--{BOUNDARY}\r\nContent-Disposition: {disposition}\r\n"
    if content_type:
        head += f"Content-Type: {content_type}\r\n"
    return (head + "\r\n").encode()


def stream_chunks(file_chunks: Iterable[bytes]) -> Iterable[bytes]:
    yield part_head("target_format") + b"webp\r\n" + part_head("file", "photo.jpg", "image/jpeg")
    yield from file_chunks
    yield f"\r\n--{BOUNDARY}--\r\n".encode()


async def stream(chunks: Iterable[bytes]) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


async def jobs_of(sessionmaker: Sessions, key: IssuedKey) -> list[Job]:
    async with sessionmaker() as session:
        jobs = await session.scalars(select(Job).join(ApiKey).where(ApiKey.prefix == key.prefix))
        return list(jobs)


async def sources(s3: S3Client) -> set[str]:
    keys: set[str] = set()
    pages = s3.get_paginator("list_objects_v2").paginate(Bucket=BUCKET, Prefix="sources/")
    async for page in pages:
        keys |= {item["Key"] for item in page.get("Contents", [])}
    return keys


async def uploads(s3: S3Client) -> list[str]:
    listing = await s3.list_multipart_uploads(Bucket=BUCKET, Prefix="sources/")
    return [upload["Key"] for upload in listing.get("Uploads", [])]


async def read_object(s3: S3Client, key: str) -> bytes:
    response = await s3.get_object(Bucket=BUCKET, Key=key)
    async with response["Body"] as body:
        return await body.read()


async def assert_nothing_left(
    s3: S3Client, sessionmaker: Sessions, key: IssuedKey, before: set[str]
) -> None:
    assert await sources(s3) == before
    assert await uploads(s3) == []
    assert await jobs_of(sessionmaker, key) == []


@pytest.fixture
async def jobs_queue(settings: Settings) -> AsyncIterator[AbstractQueue]:
    async with await connect(settings) as connection:
        channel = await connection.channel()
        queue = await channel.declare_queue("jobs.image", durable=True)
        await queue.purge()
        yield queue


async def test_create_job(
    api: httpx.AsyncClient,
    api_key: IssuedKey,
    sessionmaker: Sessions,
    s3: S3Client,
    jobs_queue: AbstractQueue,
) -> None:
    photo = make_jpeg(2000, 1500)
    response = await send(
        api,
        api_key,
        [field("target_format", "webp"), field("params", '{"width": 1280}'), file_part(photo)],
    )

    assert response.status_code == 202
    job_id = uuid.UUID(response.json()["job_id"])
    assert response.json() == {"job_id": str(job_id), "status": "queued"}
    trace_id = response.headers["x-trace-id"]
    assert re.fullmatch(r"[0-9a-f]{32}", trace_id)
    async with sessionmaker() as session:
        job = await session.get(Job, job_id)
    assert job is not None
    assert (job.type, job.source_format, job.target_format) == ("image", "jpg", "webp")
    assert job.params == {"width": 1280}
    assert job.status == "queued"
    assert job.size_bytes == len(photo)
    assert job.source_object == f"sources/{job_id}"
    assert job.trace_id == trace_id
    assert await read_object(s3, job.source_object) == photo
    message = await jobs_queue.get(no_ack=True, timeout=5)
    assert message is not None
    body = JobMessage.model_validate_json(message.body)
    assert (body.job_id, body.type, body.attempt) == (job_id, "image", 1)
    assert message.message_id == str(job_id)
    assert trace_id in str(message.headers["traceparent"])


async def test_large_file_streamed(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions, s3: S3Client
) -> None:
    chunks = [make_jpeg(16, 16), *(bytes([n]) * MIB for n in range(12))]
    response = await api.post(
        URL, content=stream(stream_chunks(chunks)), headers={**MULTIPART, "X-API-Key": api_key.key}
    )

    assert response.status_code == 202
    [job] = await jobs_of(sessionmaker, api_key)
    assert job.size_bytes == sum(map(len, chunks))
    assert await read_object(s3, job.source_object) == b"".join(chunks)


async def test_traceparent_continued(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    traceparent = "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"
    response = await send(api, api_key, form(), headers={"traceparent": traceparent})

    assert response.status_code == 202
    assert response.headers["x-trace-id"] == "4bf92f3577b34da6a3ce929d0e0e4736"


async def test_utf8_filename(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    body = (
        part_head("target_format")
        + b"webp\r\n"
        + f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="file"; filename="'.encode()
        + "фото.jpg".encode()
        + b'"\r\nContent-Type: image/jpeg\r\n\r\n'
        + PHOTO
        + CLOSING
    )
    response = await api.post(URL, content=body, headers={**MULTIPART, "X-API-Key": api_key.key})

    assert response.status_code == 202


async def test_file_before_fields(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    response = await send(api, api_key, [file_part(PHOTO), field("target_format", "webp")])

    assert response.status_code == 202


def raw(body: bytes, boundary: str = BOUNDARY) -> dict[str, Any]:
    return {
        "content": body,
        "headers": {"Content-Type": f"multipart/form-data; boundary={boundary}"},
    }


CLOSING = f"\r\n--{BOUNDARY}--\r\n".encode()

BAD_REQUESTS: dict[str, dict[str, Any]] = {
    "no_target_format": {"files": [file_part(PHOTO)]},
    "params_not_json": {"files": form(field("params", "{"))},
    "params_not_object": {"files": form(field("params", "[1]"))},
    "params_invalid": {"files": form(field("params", '{"width": 0}'))},
    "unknown_field": {"files": form(field("foo", "1"))},
    "second_file": {"files": form(file_part(PHOTO))},
    "no_file": {"files": [field("target_format", "webp")]},
    "json_body": {"json": {"target_format": "webp"}},
    "field_too_long": {"files": form(field("params", "{" + " " * FIELD_LIMIT + "}"))},
    "repeated_field": {"files": form(field("target_format", "png"))},
    "part_without_name": raw(
        f"--{BOUNDARY}\r\nContent-Disposition: form-data\r\n\r\nx".encode() + CLOSING
    ),
    "field_not_utf8": raw(
        part_head("target_format")
        + b"\xff\r\n"
        + part_head("file", "photo.jpg", "image/jpeg")
        + PHOTO
        + CLOSING
    ),
    "malformed_body": raw(f"--{BOUNDARY}\r\nno colon\r\n\r\nx".encode() + CLOSING),
    "long_boundary": raw(b"", boundary="b" * 300),
    "non_latin_field_name": raw(
        f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="'.encode()
        + "Ā".encode()
        + b'"\r\n\r\nnull'
        + CLOSING
    ),
}


@pytest.mark.parametrize("request_kwargs", BAD_REQUESTS.values(), ids=BAD_REQUESTS.keys())
async def test_bad_requests(
    api: httpx.AsyncClient,
    api_key: IssuedKey,
    sessionmaker: Sessions,
    s3: S3Client,
    request_kwargs: dict[str, Any],
) -> None:
    before = await sources(s3)
    kwargs = dict(request_kwargs)
    headers = {"X-API-Key": api_key.key, **kwargs.pop("headers", {})}
    response = await api.post(URL, headers=headers, **kwargs)

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    await assert_nothing_left(s3, sessionmaker, api_key, before)


async def test_unsupported_conversion(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions, s3: S3Client
) -> None:
    before = await sources(s3)
    response = await send(api, api_key, [field("target_format", "mp4"), file_part(PHOTO)])

    assert response.status_code == 415
    assert response.json()["code"] == "unsupported_conversion"
    await assert_nothing_left(s3, sessionmaker, api_key, before)


async def test_fake_extensions(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions
) -> None:
    names = ["x.jpg", "x.png", "x.webp", "x.heic", "x.gif"]
    responses = [
        await send(api, api_key, [field("target_format", "webp"), ("file", (name, content))])
        for content in FAKES.values()
        for name in names
    ]

    assert [response.status_code for response in responses] == [415] * 50
    assert {response.json()["code"] for response in responses} == {"unsupported_format"}
    assert await jobs_of(sessionmaker, api_key) == []


async def test_format_mismatch(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    png_as_jpg = await send(
        api, api_key, [field("target_format", "webp"), file_part(make_png(64, 48), "x.jpg")]
    )
    jpeg_as_png = await send(
        api, api_key, [field("target_format", "webp"), file_part(PHOTO, "x.jpg", "image/png")]
    )
    no_extension = await send(api, api_key, [field("target_format", "webp"), file_part(PHOTO, "x")])

    assert png_as_jpg.status_code == 415
    assert png_as_jpg.json()["code"] == "format_mismatch"
    assert jpeg_as_png.status_code == 415
    assert jpeg_as_png.json()["code"] == "format_mismatch"
    assert no_extension.status_code == 202


async def test_too_large_streamed(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions, s3: S3Client
) -> None:
    before = await sources(s3)
    chunks = stream_chunks([make_jpeg(16, 16), *(bytes(MIB) for _ in range(100))])
    response = await api.post(
        URL, content=stream(chunks), headers={**MULTIPART, "X-API-Key": api_key.key}
    )

    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    await assert_nothing_left(s3, sessionmaker, api_key, before)


async def test_truncated_body(
    api: httpx.AsyncClient, api_key: IssuedKey, sessionmaker: Sessions, s3: S3Client
) -> None:
    before = await sources(s3)
    chunks = list(stream_chunks([make_jpeg(16, 16), *(bytes(MIB) for _ in range(9))]))[:-1]
    response = await api.post(
        URL, content=stream(chunks), headers={**MULTIPART, "X-API-Key": api_key.key}
    )

    assert response.status_code == 400
    assert response.json()["code"] == "invalid_request"
    await assert_nothing_left(s3, sessionmaker, api_key, before)


@pytest.mark.parametrize(("extra", "status"), [(0, 202), (1, 413)])
async def test_size_limit(
    api: httpx.AsyncClient, api_key: IssuedKey, extra: int, status: int
) -> None:
    head = make_jpeg(16, 16)
    photo = head + bytes(20 * MIB - len(head) + extra)

    assert (await send(api, api_key, form(file=photo))).status_code == status


async def test_too_large_declared(api: httpx.AsyncClient, api_key: IssuedKey) -> None:
    sent = 0

    async def body() -> AsyncIterator[bytes]:
        nonlocal sent
        for chunk in stream_chunks(bytes(MIB) for _ in range(100)):
            sent += 1
            yield chunk

    headers = {**MULTIPART, "X-API-Key": api_key.key, "Content-Length": str(100 * MIB)}
    response = await api.post(URL, content=body(), headers=headers)

    assert response.status_code == 413
    assert response.json()["code"] == "file_too_large"
    assert sent <= 1


async def test_client_disconnect(
    app: FastAPI,
    api: httpx.AsyncClient,
    api_key: IssuedKey,
    sessionmaker: Sessions,
    s3: S3Client,
) -> None:
    before = await sources(s3)
    chunks = list(stream_chunks([make_jpeg(16, 16), *(bytes(MIB) for _ in range(20))]))[:12]
    messages: list[dict[str, Any]] = [
        {"type": "http.request", "body": chunk, "more_body": True} for chunk in chunks
    ]
    messages.append({"type": "http.disconnect"})
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": URL,
        "raw_path": URL.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": [
            (b"host", b"test"),
            (b"content-type", MULTIPART["Content-Type"].encode()),
            (b"x-api-key", api_key.key.encode()),
        ],
        "client": ("127.0.0.1", 50000),
        "server": ("test", 80),
    }

    async def receive() -> dict[str, Any]:
        return messages.pop(0)

    async def send_message(message: MutableMapping[str, Any]) -> None:
        pass

    with pytest.raises(ClientDisconnect):
        await app(scope, receive, send_message)
    await assert_nothing_left(s3, sessionmaker, api_key, before)


async def test_queue_unavailable(
    api: httpx.AsyncClient,
    api_key: IssuedKey,
    sessionmaker: Sessions,
    s3: S3Client,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*args: object) -> None:
        raise QueueUnavailable("broker is down")

    monkeypatch.setattr("conveyor.api.routes.jobs.publish_job", fail)
    before = await sources(s3)
    response = await send(api, api_key, form())

    assert response.status_code == 503
    assert response.json()["code"] == "unavailable"
    assert response.headers["retry-after"] == "10"
    await assert_nothing_left(s3, sessionmaker, api_key, before)
