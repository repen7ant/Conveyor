import uuid

from sqlalchemy.ext.asyncio import AsyncEngine
from types_aiobotocore_s3 import S3Client

from conveyor.cli.init import init
from conveyor.core.config import Settings


async def test_init_is_repeatable(settings: Settings, engine: AsyncEngine, s3: S3Client) -> None:
    bucket = f"init-{uuid.uuid4().hex[:8]}"
    custom = settings.model_copy(update={"storage_bucket": bucket})

    await init(custom)
    await init(custom)

    await s3.head_bucket(Bucket=bucket)
    await s3.delete_bucket(Bucket=bucket)
