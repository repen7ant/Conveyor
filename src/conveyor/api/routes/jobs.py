from datetime import UTC, datetime
from typing import Annotated, Any, Literal
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request, Response
from pydantic import BaseModel, ValidationError
from starlette.datastructures import State

from conveyor.api.errors import ApiError, problem_responses
from conveyor.api.security.auth import require_key
from conveyor.api.uploads.multipart import JobForm, UploadedFile, receive_job_form
from conveyor.core.formats import TYPES, normalize_format
from conveyor.core.tracing import make_traceparent, new_trace_id, trace_id_from
from conveyor.domain import jobs
from conveyor.infra.db.models import ApiKey
from conveyor.infra.queue import JobMessage, publish_job

router = APIRouter(prefix="/api/v1")

_TARGET_FORMATS = sorted({fmt for job_type in TYPES.values() for fmt in job_type.outputs})

_JOB_FORM = {
    "required": True,
    "content": {
        "multipart/form-data": {
            "schema": {
                "type": "object",
                "required": ["file", "target_format"],
                "properties": {
                    "file": {"type": "string", "format": "binary"},
                    "target_format": {"type": "string", "enum": _TARGET_FORMATS},
                    "params": TYPES["image"].params.model_json_schema(),
                },
            },
            "encoding": {"params": {"contentType": "application/json"}},
        }
    },
}

_TRACEPARENT = {
    "name": "traceparent",
    "in": "header",
    "required": False,
    "description": "W3C trace context; the job continues this trace.",
    "schema": {"type": "string"},
}


class JobCreated(BaseModel):
    job_id: UUID
    status: Literal["queued"]


def _validated(form: JobForm) -> tuple[UploadedFile, str, dict[str, Any]]:
    if form.file is None:
        raise ApiError(400, "invalid_request", "The file field is required.")
    if form.target_format is None:
        raise ApiError(400, "invalid_request", "The target_format field is required.")
    job_type = form.file.job_type
    target_format = normalize_format(form.target_format)
    if target_format not in job_type.outputs:
        raise ApiError(
            415,
            "unsupported_conversion",
            f"A {form.file.format} file converts only to: {', '.join(job_type.outputs)}.",
        )
    try:
        params = job_type.params.model_validate_json(form.params_raw or "{}")
    except ValidationError as error:
        detail = "; ".join(
            f"{'.'.join(map(str, ('params', *item['loc'])))}: {item['msg']}"
            for item in error.errors()
        )
        raise ApiError(400, "invalid_request", detail) from error
    return form.file, target_format, params.model_dump(exclude_none=True)


async def _discard(state: State, form: JobForm, job_id: UUID, created: bool) -> None:
    if created:
        async with state.sessionmaker() as session:
            await jobs.delete_job(session, job_id)
    if form.file is not None:
        await state.storage.delete(form.file.object_key)


@router.post(
    "/jobs",
    status_code=202,
    responses={
        202: {
            "headers": {
                "X-Trace-Id": {
                    "description": "Trace id of the job",
                    "schema": {"type": "string"},
                }
            }
        },
        **problem_responses(400, 401, 413, 415, 429, 503),
    },
    openapi_extra={"parameters": [_TRACEPARENT], "requestBody": _JOB_FORM},
)
async def create_job(
    request: Request, response: Response, key: Annotated[ApiKey, Depends(require_key)]
) -> JobCreated:
    state = request.app.state
    trace_id = trace_id_from(request.headers.get("traceparent")) or new_trace_id()
    job_id = uuid4()
    form = await receive_job_form(request, state.storage, f"sources/{job_id}")
    created = False
    try:
        upload, target_format, params = _validated(form)
        async with state.sessionmaker() as session:
            await jobs.create_job(
                session,
                job_id=job_id,
                key_id=key.id,
                type=upload.job_type.name,
                source_format=upload.format,
                target_format=target_format,
                params=params,
                trace_id=trace_id,
                source_object=upload.object_key,
                size_bytes=upload.size,
            )
        created = True
        message = JobMessage(
            job_id=job_id, type=upload.job_type.name, attempt=1, enqueued_at=datetime.now(UTC)
        )
        await publish_job(state.channel, message, make_traceparent(trace_id))
    except BaseException:
        await _discard(state, form, job_id, created)
        raise
    response.headers["X-Trace-Id"] = trace_id
    return JobCreated(job_id=job_id, status="queued")
