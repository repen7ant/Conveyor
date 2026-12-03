from collections.abc import AsyncIterator, Iterator
from dataclasses import dataclass

import pytest
from aiobotocore.config import AioConfig
from aiobotocore.session import get_session
from cryptography.fernet import Fernet
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from testcontainers.community.postgres import PostgresContainer
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy, LogMessageWaitStrategy
from types_aiobotocore_s3 import S3Client

from conveyor.core.config import ApiSettings, Settings
from conveyor.infra.db.migrate import upgrade
from conveyor.infra.db.session import make_engine, make_sessionmaker
from conveyor.infra.storage import Storage
from tests.compose import compose_image

USER = "conveyor"
PASSWORD = "test-password"


@dataclass
class Containers:
    postgres: PostgresContainer
    rabbitmq: DockerContainer
    storage: DockerContainer


@pytest.fixture(scope="session")
def containers() -> Iterator[Containers]:
    postgres = PostgresContainer(
        compose_image("postgres"), username=USER, password=PASSWORD, dbname=USER, driver=None
    )
    rabbitmq = (
        DockerContainer(compose_image("rabbitmq"))
        .with_env("RABBITMQ_DEFAULT_USER", USER)
        .with_env("RABBITMQ_DEFAULT_PASS", PASSWORD)
        .with_exposed_ports(5672)
        .waiting_for(LogMessageWaitStrategy("Server startup complete"))
    )
    storage = (
        DockerContainer(compose_image("storage"))
        .with_env("RUSTFS_ACCESS_KEY", USER)
        .with_env("RUSTFS_SECRET_KEY", PASSWORD)
        .with_exposed_ports(9000)
        .waiting_for(HttpWaitStrategy(9000, "/health/ready").for_status_code(200))
    )
    with postgres, rabbitmq, storage:
        yield Containers(postgres, rabbitmq, storage)


@pytest.fixture(scope="session")
def settings(containers: Containers) -> Settings:
    postgres, rabbitmq, storage = containers.postgres, containers.rabbitmq, containers.storage
    return Settings(
        postgres_host=postgres.get_container_host_ip(),
        postgres_port=int(postgres.get_exposed_port(5432)),
        postgres_user=USER,
        postgres_password=PASSWORD,
        postgres_db=USER,
        rabbitmq_host=rabbitmq.get_container_host_ip(),
        rabbitmq_port=int(rabbitmq.get_exposed_port(5672)),
        rabbitmq_default_user=USER,
        rabbitmq_default_pass=PASSWORD,
        storage_endpoint=f"http://{storage.get_container_host_ip()}:{storage.get_exposed_port(9000)}",
        rustfs_access_key=USER,
        rustfs_secret_key=PASSWORD,
    )


@pytest.fixture(scope="session")
def api_settings(settings: Settings) -> ApiSettings:
    return ApiSettings(
        **settings.model_dump(),
        public_url=settings.storage_endpoint,
        webhook_secret_key=Fernet.generate_key().decode(),
    )


@pytest.fixture(scope="session")
async def engine(settings: Settings) -> AsyncIterator[AsyncEngine]:
    engine = make_engine(settings)
    await upgrade(engine)
    yield engine
    await engine.dispose()


@pytest.fixture(scope="session")
def sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return make_sessionmaker(engine)


@pytest.fixture(scope="session")
async def bucket(settings: Settings) -> None:
    async with Storage.open(settings) as storage:
        await storage.ensure_bucket()


@pytest.fixture
async def s3(settings: Settings) -> AsyncIterator[S3Client]:
    async with get_session().create_client(
        "s3",
        endpoint_url=settings.storage_endpoint,
        aws_access_key_id=settings.rustfs_access_key,
        aws_secret_access_key=settings.rustfs_secret_key.get_secret_value(),
        region_name="us-east-1",
        config=AioConfig(s3={"addressing_style": "path"}),
    ) as client:
        yield client
