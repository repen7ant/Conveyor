import hashlib
import re
import secrets
from dataclasses import dataclass

from cryptography.fernet import Fernet
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from conveyor.infra.db.models import ApiKey

KEY_PATTERN = re.compile(r"cvy_([0-9a-f]{8})_[A-Za-z0-9_-]{43}")


@dataclass(frozen=True)
class IssuedKey:
    key: str
    secret: str
    prefix: str


class NameTakenError(Exception):
    pass


def hash_key(key: str) -> str:
    return hashlib.sha256(key.encode()).hexdigest()


def prefix_of(key: str) -> str | None:
    match = KEY_PATTERN.fullmatch(key)
    return match[1] if match else None


async def issue_key(
    session: AsyncSession,
    fernet: Fernet,
    name: str,
    rate: int = 60,
    allow_internal_webhook: bool = False,
) -> IssuedKey:
    if await session.scalar(select(ApiKey.id).where(ApiKey.name == name)) is not None:
        raise NameTakenError(name)
    prefix = secrets.token_hex(4)
    key = f"cvy_{prefix}_{secrets.token_urlsafe(32)}"
    secret = f"whsec_{secrets.token_urlsafe(32)}"
    session.add(
        ApiKey(
            name=name,
            prefix=prefix,
            hash=hash_key(key),
            webhook_secret=fernet.encrypt(secret.encode()).decode(),
            rate=rate,
            allow_internal_webhook=allow_internal_webhook,
        )
    )
    await session.commit()
    return IssuedKey(key=key, secret=secret, prefix=prefix)


async def revoke_key(session: AsyncSession, prefix: str) -> bool:
    revoked = await session.scalar(
        update(ApiKey)
        .where(ApiKey.prefix == prefix, ApiKey.revoked_at.is_(None))
        .values(revoked_at=func.now())
        .returning(ApiKey.id)
    )
    await session.commit()
    return revoked is not None


async def find_active_key(session: AsyncSession, key: str) -> ApiKey | None:
    return await session.scalar(
        select(ApiKey).where(ApiKey.hash == hash_key(key), ApiKey.revoked_at.is_(None))
    )
