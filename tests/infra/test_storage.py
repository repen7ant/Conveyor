import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from types_aiobotocore_s3 import S3Client

from conveyor.core.config import Settings
from conveyor.infra.storage import Storage, StorageUnavailable

MIB = 1024 * 1024


@pytest.fixture
async def storage(settings: Settings) -> AsyncIterator[Storage]:
    async with Storage.open(settings) as storage:
        await storage.ensure_bucket()
        yield storage


def new_key() -> str:
    return f"tests/{uuid.uuid4()}"


async def put(storage: Storage, key: str, data: bytes) -> None:
    writer = storage.writer(key, "application/octet-stream")
    await writer.write(data)
    await writer.complete()


async def uploads(s3: S3Client, storage: Storage, key: str) -> list[str]:
    listing = await s3.list_multipart_uploads(Bucket=storage.bucket, Prefix=key)
    return [upload["UploadId"] for upload in listing.get("Uploads", [])]


async def test_small_object(storage: Storage, s3: S3Client, tmp_path: Path) -> None:
    key, data = new_key(), os.urandom(MIB)
    writer = storage.writer(key, "image/jpeg")
    await writer.write(data)
    await writer.complete()

    assert await storage.exists(key)
    head = await s3.head_object(Bucket=storage.bucket, Key=key)
    assert head["ContentType"] == "image/jpeg"
    await storage.download(key, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == data


async def test_multipart_object(storage: Storage, s3: S3Client, tmp_path: Path) -> None:
    key, data = new_key(), os.urandom(20 * MIB)
    writer = storage.writer(key, "image/tiff")
    for start in range(0, len(data), MIB):
        await writer.write(data[start : start + MIB])
    await writer.complete()

    head = await s3.head_object(Bucket=storage.bucket, Key=key)
    assert head["ContentLength"] == 20 * MIB
    assert head["ContentType"] == "image/tiff"
    await storage.download(key, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == data


async def test_abort_leaves_nothing(storage: Storage, s3: S3Client) -> None:
    key = new_key()
    writer = storage.writer(key, "image/jpeg")
    await writer.write(os.urandom(9 * MIB))
    assert len(await uploads(s3, storage, key)) == 1

    await writer.abort()

    assert await uploads(s3, storage, key) == []
    assert not await storage.exists(key)


async def test_upload_file(storage: Storage, s3: S3Client, tmp_path: Path) -> None:
    key, data = new_key(), os.urandom(9 * MIB)
    (tmp_path / "result.webp").write_bytes(data)

    await storage.upload_file(key, tmp_path / "result.webp", "image/webp")

    head = await s3.head_object(Bucket=storage.bucket, Key=key)
    assert head["ContentType"] == "image/webp"
    await storage.download(key, tmp_path / "copy")
    assert (tmp_path / "copy").read_bytes() == data


async def test_presign(storage: Storage) -> None:
    key, data = new_key(), os.urandom(1000)
    await put(storage, key, data)

    url = await storage.presign_get(key)
    short = await storage.presign_get(key, expires_s=1)

    assert "X-Amz-Expires=900" in url
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        assert response.status_code == 200
        assert response.content == data
        await asyncio.sleep(2)
        assert (await client.get(short)).status_code == 403


async def test_delete(storage: Storage) -> None:
    key = new_key()
    await put(storage, key, b"data")

    await storage.delete(key)

    assert not await storage.exists(key)


async def test_ping_unavailable(settings: Settings) -> None:
    dead = settings.model_copy(update={"storage_endpoint": "http://127.0.0.1:1"})
    async with Storage.open(dead) as storage:
        with pytest.raises(StorageUnavailable):
            await storage.ping()
