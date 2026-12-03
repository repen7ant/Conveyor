from __future__ import annotations

from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import anyio
from aiobotocore.config import AioConfig
from aiobotocore.session import AioSession, ClientCreatorContext, get_session
from botocore.exceptions import BotoCoreError, ClientError

from conveyor.core.config import Settings

if TYPE_CHECKING:
    from types_aiobotocore_s3 import S3Client
    from types_aiobotocore_s3.type_defs import CompletedPartTypeDef

PART_SIZE = 8 * 1024 * 1024

_CONFIG = AioConfig(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    request_checksum_calculation="when_required",
    response_checksum_validation="when_required",
    connect_timeout=2,
    read_timeout=60,
    retries={"mode": "standard", "total_max_attempts": 2},
)


class StorageUnavailable(Exception):
    pass


def _status(error: ClientError) -> int:
    return error.response.get("ResponseMetadata", {}).get("HTTPStatusCode", 500)


@contextmanager
def _unavailable_on_failure() -> Iterator[None]:
    try:
        yield
    except (BotoCoreError, OSError) as error:
        raise StorageUnavailable(str(error)) from error
    except ClientError as error:
        if _status(error) >= 500:
            raise StorageUnavailable(str(error)) from error
        raise


class ObjectWriter:
    def __init__(self, client: S3Client, bucket: str, key: str, content_type: str) -> None:
        self._client = client
        self._bucket = bucket
        self._key = key
        self._content_type = content_type
        self._buffer = bytearray()
        self._upload_id: str | None = None
        self._parts: list[CompletedPartTypeDef] = []

    async def write(self, data: bytes) -> None:
        self._buffer += data
        while len(self._buffer) >= PART_SIZE:
            await self._send_part(bytes(self._buffer[:PART_SIZE]))
            del self._buffer[:PART_SIZE]

    async def complete(self) -> None:
        with _unavailable_on_failure():
            if self._upload_id is None:
                await self._client.put_object(
                    Bucket=self._bucket,
                    Key=self._key,
                    Body=bytes(self._buffer),
                    ContentType=self._content_type,
                )
            else:
                if self._buffer:
                    await self._send_part(bytes(self._buffer))
                await self._client.complete_multipart_upload(
                    Bucket=self._bucket,
                    Key=self._key,
                    UploadId=self._upload_id,
                    MultipartUpload={"Parts": self._parts},
                )
        self._buffer.clear()

    async def abort(self) -> None:
        self._buffer.clear()
        if self._upload_id is not None:
            upload_id, self._upload_id = self._upload_id, None
            with _unavailable_on_failure():
                await self._client.abort_multipart_upload(
                    Bucket=self._bucket, Key=self._key, UploadId=upload_id
                )

    async def _send_part(self, body: bytes) -> None:
        with _unavailable_on_failure():
            if self._upload_id is None:
                created = await self._client.create_multipart_upload(
                    Bucket=self._bucket, Key=self._key, ContentType=self._content_type
                )
                self._upload_id = created["UploadId"]
            number = len(self._parts) + 1
            part = await self._client.upload_part(
                Bucket=self._bucket,
                Key=self._key,
                UploadId=self._upload_id,
                PartNumber=number,
                Body=body,
            )
            self._parts.append({"ETag": part["ETag"], "PartNumber": number})


def _create_client(
    session: AioSession, settings: Settings, endpoint: str
) -> ClientCreatorContext[S3Client]:
    return session.create_client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.rustfs_access_key,
        aws_secret_access_key=settings.rustfs_secret_key.get_secret_value(),
        region_name="us-east-1",
        config=_CONFIG,
    )


class Storage:
    def __init__(self, client: S3Client, presigner: S3Client, bucket: str) -> None:
        self._client = client
        self._presigner = presigner
        self.bucket = bucket

    @classmethod
    @asynccontextmanager
    async def open(
        cls, settings: Settings, public_url: str | None = None
    ) -> AsyncIterator[Storage]:
        session = get_session()
        async with (
            _create_client(session, settings, settings.storage_endpoint) as client,
            _create_client(session, settings, public_url or settings.storage_endpoint) as presigner,
        ):
            yield cls(client, presigner, settings.storage_bucket)

    async def ensure_bucket(self) -> None:
        with _unavailable_on_failure():
            try:
                await self._client.head_bucket(Bucket=self.bucket)
            except ClientError as error:
                if _status(error) != 404:
                    raise
                await self._client.create_bucket(Bucket=self.bucket)

    async def ping(self) -> None:
        with _unavailable_on_failure():
            try:
                await self._client.head_bucket(Bucket=self.bucket)
            except ClientError as error:
                raise StorageUnavailable(str(error)) from error

    def writer(self, key: str, content_type: str) -> ObjectWriter:
        return ObjectWriter(self._client, self.bucket, key, content_type)

    async def download(self, key: str, path: Path) -> None:
        with _unavailable_on_failure():
            response = await self._client.get_object(Bucket=self.bucket, Key=key)
            async with response["Body"] as body, await anyio.open_file(path, "wb") as file:
                while chunk := await body.read(PART_SIZE):
                    await file.write(chunk)

    async def upload_file(self, key: str, path: Path, content_type: str) -> None:
        writer = self.writer(key, content_type)
        try:
            async with await anyio.open_file(path, "rb") as file:
                while chunk := await file.read(PART_SIZE):
                    await writer.write(chunk)
            await writer.complete()
        except BaseException:
            await writer.abort()
            raise

    async def exists(self, key: str) -> bool:
        with _unavailable_on_failure():
            try:
                await self._client.head_object(Bucket=self.bucket, Key=key)
            except ClientError as error:
                if _status(error) == 404:
                    return False
                raise
        return True

    async def delete(self, key: str) -> None:
        with _unavailable_on_failure():
            await self._client.delete_object(Bucket=self.bucket, Key=key)

    async def presign_get(self, key: str, expires_s: int = 900) -> str:
        return await self._presigner.generate_presigned_url(
            "get_object", Params={"Bucket": self.bucket, "Key": key}, ExpiresIn=expires_s
        )
