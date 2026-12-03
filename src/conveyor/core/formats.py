from dataclasses import dataclass

from pydantic import BaseModel, ConfigDict, Field

MIB = 1024 * 1024


class ImageParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: int | None = Field(default=None, ge=1, le=10000)


@dataclass(frozen=True)
class JobType:
    name: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    max_bytes: int
    timeout_s: int
    params: type[BaseModel]
    prefetch: int
    max_pixels: dict[str, int]

    @property
    def queue(self) -> str:
        return f"jobs.{self.name}"


TYPES: dict[str, JobType] = {
    "image": JobType(
        name="image",
        inputs=("jpg", "png", "webp", "heic", "avif", "gif", "bmp", "tiff"),
        outputs=("jpg", "png", "webp", "avif", "pdf"),
        max_bytes=20 * MIB,
        timeout_s=30,
        params=ImageParams,
        prefetch=4,
        max_pixels={"avif": 12_000_000, "webp": 24_000_000},
    ),
}

MIME_TO_FORMAT: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/heic": "heic",
    "image/heif": "heic",
    "image/avif": "avif",
    "image/gif": "gif",
    "image/bmp": "bmp",
    "image/x-ms-bmp": "bmp",
    "image/tiff": "tiff",
}

CONTENT_TYPES: dict[str, str] = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
    "avif": "image/avif",
    "pdf": "application/pdf",
}

MAX_UPLOAD_BYTES = max(job_type.max_bytes for job_type in TYPES.values())

_ALIASES = {"jpeg": "jpg", "jfif": "jpg", "jpe": "jpg", "tif": "tiff", "heif": "heic"}


def normalize_format(name: str) -> str:
    name = name.strip().lower()
    return _ALIASES.get(name, name)


def type_of(fmt: str) -> JobType | None:
    return next((job_type for job_type in TYPES.values() if fmt in job_type.inputs), None)
