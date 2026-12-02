import asyncio
import re
import uuid

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.cli.keys import main
from conveyor.domain.keys import find_active_key

pytestmark = pytest.mark.usefixtures("cli_env")


def unique_name() -> str:
    return f"cli-{uuid.uuid4().hex[:8]}"


async def run(*args: str) -> int:
    return await asyncio.to_thread(main, list(args))


def issued_key(out: str) -> str:
    match = re.search(r"^key: (cvy_\S+)$", out, re.MULTILINE)
    assert match is not None
    return match[1]


async def test_create(
    sessionmaker: async_sessionmaker[AsyncSession], capsys: pytest.CaptureFixture[str]
) -> None:
    name = unique_name()

    code = await run("create", "--name", name, "--rate", "600", "--internal-webhook")

    out = capsys.readouterr().out
    assert code == 0
    assert re.search(r"^secret: whsec_\S+$", out, re.MULTILINE)
    async with sessionmaker() as session:
        row = await find_active_key(session, issued_key(out))
    assert row is not None
    assert row.name == name
    assert row.rate == 600
    assert row.allow_internal_webhook is True


async def test_name_taken(capsys: pytest.CaptureFixture[str]) -> None:
    name = unique_name()
    assert await run("create", "--name", name) == 0

    assert await run("create", "--name", name) == 1
    assert "name already taken" in capsys.readouterr().err


async def test_revoke(capsys: pytest.CaptureFixture[str]) -> None:
    assert await run("create", "--name", unique_name()) == 0
    prefix = issued_key(capsys.readouterr().out)[4:12]

    assert await run("revoke", "--prefix", prefix) == 0
    assert await run("revoke", "--prefix", prefix) == 1
    assert "no active key" in capsys.readouterr().err


@pytest.mark.parametrize("rate", ["0", "-5", "abc"])
def test_rejects_bad_rate(rate: str) -> None:
    with pytest.raises(SystemExit):
        main(["create", "--name", "x", "--rate", rate])
