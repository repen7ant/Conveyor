import asyncio

from conveyor.core.config import Settings
from conveyor.infra.db.migrate import upgrade
from conveyor.infra.db.session import make_engine
from conveyor.infra.storage import Storage


async def init(settings: Settings) -> None:
    engine = make_engine(settings)
    try:
        await upgrade(engine)
    finally:
        await engine.dispose()
    async with Storage.open(settings) as storage:
        await storage.ensure_bucket()


def main() -> None:
    asyncio.run(init(Settings()))


if __name__ == "__main__":
    main()
