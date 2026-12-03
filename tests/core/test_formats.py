from typing import Any

import pytest
from pydantic import ValidationError

from conveyor.core.formats import (
    CONTENT_TYPES,
    MIME_TO_FORMAT,
    TYPES,
    ImageParams,
    normalize_format,
    type_of,
)


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("JPEG", "jpg"),
        ("jfif", "jpg"),
        ("JPE", "jpg"),
        ("tif", "tiff"),
        ("HEIF", "heic"),
        ("webp", "webp"),
    ],
)
def test_normalize_format(name: str, expected: str) -> None:
    assert normalize_format(name) == expected


def test_type_of() -> None:
    image = type_of("png")
    assert image is not None
    assert image.name == "image"
    assert type_of("pdf") is None
    assert type_of("exe") is None


@pytest.mark.parametrize("params", [{}, {"width": 1280}])
def test_image_params_valid(params: dict[str, Any]) -> None:
    ImageParams.model_validate(params)


@pytest.mark.parametrize(
    "params", [{"width": 0}, {"width": 10001}, {"width": "abc"}, {"height": 10}]
)
def test_image_params_invalid(params: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        ImageParams.model_validate(params)


def test_registry_consistent() -> None:
    inputs = {fmt for job_type in TYPES.values() for fmt in job_type.inputs}
    outputs = {fmt for job_type in TYPES.values() for fmt in job_type.outputs}
    assert set(MIME_TO_FORMAT.values()) <= inputs
    assert outputs <= set(CONTENT_TYPES)
