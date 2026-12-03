import re
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.domain.keys import (
    NameTakenError,
    find_active_key,
    hash_key,
    issue_key,
    prefix_of,
    revoke_key,
)

KEY = re.compile(r"cvy_[0-9a-f]{8}_[A-Za-z0-9_-]{43}")
SECRET = re.compile(r"whsec_[A-Za-z0-9_-]{43}")

Sessions = async_sessionmaker[AsyncSession]


@pytest.fixture
def fernet() -> Fernet:
    return Fernet(Fernet.generate_key())


def unique_name() -> str:
    return f"key-{uuid.uuid4().hex[:8]}"


def test_hash_key() -> None:
    assert hash_key("abc") == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"


def test_prefix_of() -> None:
    assert prefix_of("cvy_0a1b2c3d_" + "A" * 43) == "0a1b2c3d"


@pytest.mark.parametrize(
    "key",
    ["abc", "cvy_0A1B2C3D_" + "A" * 43, "cvy_0a1b2c3d_short", "cvy_0a1b2c3d_" + "A" * 43 + "\n"],
)
def test_prefix_of_malformed(key: str) -> None:
    assert prefix_of(key) is None


async def test_issue_and_find(sessionmaker: Sessions, fernet: Fernet) -> None:
    name = unique_name()
    async with sessionmaker() as session:
        issued = await issue_key(session, fernet, name)

    assert KEY.fullmatch(issued.key)
    assert SECRET.fullmatch(issued.secret)
    assert prefix_of(issued.key) == issued.prefix
    async with sessionmaker() as session:
        row = await find_active_key(session, issued.key)
        unknown = await find_active_key(session, issued.key[:-1] + "x")
    assert row is not None
    assert row.name == name
    assert row.rate == 60
    assert row.allow_internal_webhook is False
    assert fernet.decrypt(row.webhook_secret.encode()).decode() == issued.secret
    assert unknown is None


async def test_db_copy_unusable(sessionmaker: Sessions, fernet: Fernet) -> None:
    name = unique_name()
    async with sessionmaker() as session:
        issued = await issue_key(session, fernet, name)
        row = (
            await session.execute(text("SELECT * FROM api_keys WHERE name = :name"), {"name": name})
        ).one()

    values = {str(value) for value in row}
    assert issued.key not in values
    assert issued.secret not in values


async def test_name_taken(sessionmaker: Sessions, fernet: Fernet) -> None:
    name = unique_name()
    async with sessionmaker() as session:
        await issue_key(session, fernet, name)
    async with sessionmaker() as session:
        with pytest.raises(NameTakenError):
            await issue_key(session, fernet, name)


async def test_revoke(sessionmaker: Sessions, fernet: Fernet) -> None:
    async with sessionmaker() as session:
        issued = await issue_key(session, fernet, unique_name())

    async with sessionmaker() as session:
        assert await revoke_key(session, issued.prefix) is True
        assert await find_active_key(session, issued.key) is None
        assert await revoke_key(session, issued.prefix) is False
        assert await revoke_key(session, "ffffffff") is False
