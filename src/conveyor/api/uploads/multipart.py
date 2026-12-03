from dataclasses import dataclass

from python_multipart.exceptions import FormParserError
from python_multipart.multipart import MultipartParser, parse_options_header
from starlette.requests import Request

from conveyor.api.errors import ApiError
from conveyor.api.uploads.detect import declared_matches, detect_format
from conveyor.core.formats import MAX_UPLOAD_BYTES, JobType, type_of
from conveyor.infra.storage import ObjectWriter, Storage

HEAD_BYTES = 64 * 1024
FIELD_LIMIT = 4096
BODY_LIMIT = MAX_UPLOAD_BYTES + 65536

_FIELDS = ("target_format", "params")


@dataclass
class UploadedFile:
    object_key: str
    format: str
    job_type: JobType
    size: int


@dataclass
class JobForm:
    target_format: str | None
    params_raw: str | None
    file: UploadedFile | None


def _invalid(detail: str) -> ApiError:
    return ApiError(400, "invalid_request", detail)


def _too_large(limit: int) -> ApiError:
    return ApiError(413, "file_too_large", f"The file is larger than {limit} bytes.")


@dataclass
class _Destination:
    writer: ObjectWriter
    job_type: JobType
    format: str


class _FileReceiver:
    def __init__(
        self, storage: Storage, object_key: str, filename: str | None, content_type: str | None
    ) -> None:
        self._storage = storage
        self._object_key = object_key
        self._filename = filename
        self._content_type = content_type
        self._head = bytearray()
        self._size = 0
        self._destination: _Destination | None = None
        self._completed = False

    async def write(self, data: bytes) -> None:
        self._size += len(data)
        if self._destination is None:
            self._head += data
            if len(self._head) >= HEAD_BYTES:
                await self._open()
        else:
            await self._write(self._destination, data)

    async def finish(self) -> UploadedFile:
        destination = self._destination or await self._open()
        await destination.writer.complete()
        self._completed = True
        return UploadedFile(self._object_key, destination.format, destination.job_type, self._size)

    async def discard(self) -> None:
        if self._completed:
            await self._storage.delete(self._object_key)
        elif self._destination is not None:
            await self._destination.writer.abort()

    async def _open(self) -> _Destination:
        detected = detect_format(bytes(self._head[:HEAD_BYTES]))
        job_type = type_of(detected) if detected else None
        if detected is None or job_type is None:
            raise ApiError(
                415, "unsupported_format", "The file content is not a supported input format."
            )
        if not declared_matches(detected, self._filename, self._content_type):
            raise ApiError(
                415,
                "format_mismatch",
                "The file name or the part Content-Type does not match the file content.",
            )
        writer = self._storage.writer(self._object_key, "application/octet-stream")
        self._destination = _Destination(writer, job_type, detected)
        head, self._head = bytes(self._head), bytearray()
        await self._write(self._destination, head)
        return self._destination

    async def _write(self, destination: _Destination, data: bytes) -> None:
        if self._size > destination.job_type.max_bytes:
            raise _too_large(destination.job_type.max_bytes)
        await destination.writer.write(data)


class _FormReader:
    def __init__(self, storage: Storage, object_key: str, boundary: bytes) -> None:
        self._storage = storage
        self._object_key = object_key
        self._events: list[tuple[str, bytes]] = []
        self._parser = MultipartParser(
            boundary,
            callbacks={
                "on_header_field": lambda data, start, end: self._event("name", data[start:end]),
                "on_header_value": lambda data, start, end: self._event("value", data[start:end]),
                "on_header_end": lambda: self._event("header_end"),
                "on_headers_finished": lambda: self._event("headers_finished"),
                "on_part_data": lambda data, start, end: self._event("data", data[start:end]),
                "on_part_end": lambda: self._event("part_end"),
                "on_end": lambda: self._event("end"),
            },
        )
        self._header_name = bytearray()
        self._header_value = bytearray()
        self._headers: dict[str, str] = {}
        self._part = ""
        self._fields: dict[str, bytearray] = {}
        self._receiver: _FileReceiver | None = None
        self._file: UploadedFile | None = None
        self.finished = False

    async def feed(self, chunk: bytes) -> None:
        try:
            self._parser.write(chunk)
        except FormParserError as error:
            raise _invalid("The multipart body is malformed.") from error
        events, self._events = self._events, []
        for kind, data in events:
            await self._handle(kind, data)

    def form(self) -> JobForm:
        return JobForm(self._text("target_format"), self._text("params"), self._file)

    async def discard(self) -> None:
        if self._receiver is not None:
            await self._receiver.discard()

    def _event(self, kind: str, data: bytes = b"") -> None:
        self._events.append((kind, data))

    async def _handle(self, kind: str, data: bytes) -> None:
        match kind:
            case "name":
                self._header_name += data
            case "value":
                self._header_value += data
            case "header_end":
                name = self._header_name.decode("latin-1").lower()
                self._headers[name] = self._header_value.decode("utf-8", "replace")
                self._header_name.clear()
                self._header_value.clear()
            case "headers_finished":
                self._begin_part()
            case "data":
                await self._part_data(data)
            case "part_end" if self._part == "file" and self._receiver is not None:
                self._file = await self._receiver.finish()
            case "end":
                self.finished = True

    async def _part_data(self, data: bytes) -> None:
        if self._part == "file" and self._receiver is not None:
            await self._receiver.write(data)
            return
        value = self._fields[self._part]
        value += data
        if len(value) > FIELD_LIMIT:
            raise _invalid(f"The {self._part} field is longer than {FIELD_LIMIT} bytes.")

    def _begin_part(self) -> None:
        disposition, options = parse_options_header(self._headers.get("content-disposition"))
        content_type = self._headers.get("content-type")
        self._headers = {}
        name = options.get(b"name", b"").decode("latin-1")
        if disposition != b"form-data" or not name:
            raise _invalid("Every form part needs a name.")
        if name == "file":
            if self._receiver is not None:
                raise _invalid("Send exactly one file.")
            filename = options.get(b"filename")
            self._receiver = _FileReceiver(
                self._storage,
                self._object_key,
                filename.decode("utf-8", "replace") if filename else None,
                content_type,
            )
        elif name in _FIELDS:
            if name in self._fields:
                raise _invalid(f"The {name} field is repeated.")
            self._fields[name] = bytearray()
        else:
            raise _invalid(f"Unknown field: {name}.")
        self._part = name

    def _text(self, name: str) -> str | None:
        raw = self._fields.get(name)
        if raw is None:
            return None
        try:
            return raw.decode()
        except UnicodeDecodeError as error:
            raise _invalid(f"The {name} field is not UTF-8 text.") from error


async def receive_job_form(request: Request, storage: Storage, object_key: str) -> JobForm:
    media_type, options = parse_options_header(request.headers.get("content-type"))
    boundary = options.get(b"boundary")
    if media_type != b"multipart/form-data" or not boundary:
        raise _invalid("The body must be multipart/form-data.")
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > BODY_LIMIT:
        raise _too_large(MAX_UPLOAD_BYTES)
    try:
        reader = _FormReader(storage, object_key, boundary)
    except FormParserError as error:
        raise _invalid("The multipart boundary is invalid.") from error
    received = 0
    try:
        async for chunk in request.stream():
            received += len(chunk)
            if received > BODY_LIMIT:
                raise _too_large(MAX_UPLOAD_BYTES)
            await reader.feed(chunk)
            if reader.finished:
                break
        if not reader.finished:
            raise _invalid("The multipart body is incomplete.")
        return reader.form()
    except BaseException:
        await reader.discard()
        raise
