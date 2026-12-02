import pytest

from conveyor.core.config import Settings


def test_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "POSTGRES_USER": "conveyor",
        "POSTGRES_PASSWORD": "a/b@c=d",
        "POSTGRES_DB": "conveyor",
        "RABBITMQ_DEFAULT_USER": "conveyor",
        "RABBITMQ_DEFAULT_PASS": "secret",
        "RUSTFS_ACCESS_KEY": "conveyor",
        "RUSTFS_SECRET_KEY": "secret",
    }.items():
        monkeypatch.setenv(name, value)

    url = Settings().database_url()

    assert url.password == "a/b@c=d"
    assert url.drivername == "postgresql+asyncpg"
    assert url.host == "postgres"
