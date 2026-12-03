import math
from typing import Annotated

from fastapi import Request, Security
from fastapi.security import APIKeyHeader

from conveyor.api.errors import ApiError
from conveyor.api.security.ratelimit import Limiter
from conveyor.domain.keys import find_active_key, prefix_of
from conveyor.infra.db.models import ApiKey

AUTH_FAILURES_PER_MIN = 10

_api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


def _too_many(code: str, detail: str, wait: float) -> ApiError:
    return ApiError(429, code, detail, headers={"Retry-After": str(math.ceil(wait))})


def _auth_failures(wait: float) -> ApiError:
    return _too_many("too_many_auth_failures", "Too many invalid API keys.", wait)


def _unauthorized() -> ApiError:
    return ApiError(
        401,
        "unauthorized",
        "The API key is missing, invalid or revoked.",
        headers={"WWW-Authenticate": "APIKey"},
    )


async def require_key(
    request: Request, api_key: Annotated[str | None, Security(_api_key_header)]
) -> ApiKey:
    if not api_key:
        raise _unauthorized()
    state = request.app.state
    auth_limiter: Limiter = state.auth_limiter
    address = request.client.host if request.client else "unknown"
    if wait := auth_limiter.retry_after(address, AUTH_FAILURES_PER_MIN):
        raise _auth_failures(wait)
    key: ApiKey | None = None
    if prefix_of(api_key):
        async with state.sessionmaker() as session:
            key = await find_active_key(session, api_key)
    if key is None:
        if wait := auth_limiter.take(address, AUTH_FAILURES_PER_MIN):
            raise _auth_failures(wait)
        raise _unauthorized()
    key_limiter: Limiter = state.key_limiter
    if wait := key_limiter.take(key.prefix, key.rate):
        raise _too_many("rate_limited", "Too many requests for this API key.", wait)
    return key
