import json
from collections.abc import Iterator
from typing import Any

import pytest

from conveyor.api import openapi
from conveyor.api.app import create_app


def refs(node: Any) -> Iterator[str]:
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "$ref":
                yield value
            else:
                yield from refs(value)
    elif isinstance(node, list):
        for item in node:
            yield from refs(item)


def test_openapi_dump(capsys: pytest.CaptureFixture[str]) -> None:
    openapi.main()

    assert json.loads(capsys.readouterr().out) == create_app().openapi()


def test_refs_resolve() -> None:
    schema = create_app().openapi()
    components = schema["components"]["schemas"]

    for ref in refs(schema):
        assert ref.removeprefix("#/components/schemas/") in components, ref
    assert "Problem" in components


def test_no_validation_error_responses() -> None:
    paths = create_app().openapi()["paths"]

    statuses = {
        status for path in paths.values() for op in path.values() for status in op["responses"]
    }
    assert "422" not in statuses
