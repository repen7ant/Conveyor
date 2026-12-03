import asyncio
from collections.abc import Awaitable
from typing import Any, Literal

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from conveyor.core.formats import TYPES
from conveyor.infra.queue import QueueUnavailable

CHECK_TIMEOUT_S = 2

router = APIRouter()


class Health(BaseModel):
    status: Literal["ok"]


class Readiness(BaseModel):
    status: Literal["ready", "not_ready"]
    failed: list[Literal["db", "queue", "storage"]]


class FormatInfo(BaseModel):
    type: str
    inputs: list[str]
    outputs: list[str]
    params: dict[str, Any]
    max_size_bytes: int
    timeout_seconds: int
    max_output_pixels: dict[str, int]


async def _check_db(sessionmaker: async_sessionmaker[AsyncSession]) -> None:
    async with sessionmaker() as session:
        await session.execute(text("SELECT 1"))


async def _check_queue(request: Request) -> None:
    if not request.app.state.connection.connected.is_set():
        raise QueueUnavailable("not connected")


async def _within(check: Awaitable[None]) -> None:
    await asyncio.wait_for(check, CHECK_TIMEOUT_S)


@router.get("/healthz")
async def healthz() -> Health:
    return Health(status="ok")


@router.get(
    "/readyz",
    response_model=Readiness,
    responses={503: {"model": Readiness, "description": "Some parts are not ready"}},
)
async def readyz(request: Request) -> JSONResponse:
    state = request.app.state
    checks = {
        "db": _check_db(state.sessionmaker),
        "queue": _check_queue(request),
        "storage": state.storage.ping(),
    }
    results = await asyncio.gather(*map(_within, checks.values()), return_exceptions=True)
    failed = [name for name, result in zip(checks, results, strict=True) if result is not None]
    readiness = Readiness(status="not_ready" if failed else "ready", failed=failed)
    return JSONResponse(readiness.model_dump(), status_code=503 if failed else 200)


@router.get("/api/v1/formats")
async def formats() -> list[FormatInfo]:
    return [
        FormatInfo(
            type=job_type.name,
            inputs=list(job_type.inputs),
            outputs=list(job_type.outputs),
            params=job_type.params.model_json_schema(),
            max_size_bytes=job_type.max_bytes,
            timeout_seconds=job_type.timeout_s,
            max_output_pixels=job_type.max_pixels,
        )
        for job_type in TYPES.values()
    ]
