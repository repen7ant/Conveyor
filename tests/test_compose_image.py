from pathlib import Path

import pytest

from tests.compose import compose_image

COMPOSE = """
x-service: &service
  restart: unless-stopped

services:
  db:
    <<: *service
    image: postgres:16.16-alpine
  app:
    build: .
"""


@pytest.fixture
def compose_file(tmp_path: Path) -> Path:
    path = tmp_path / "docker-compose.yml"
    path.write_text(COMPOSE)
    return path


def test_compose_image(compose_file: Path) -> None:
    assert compose_image("db", compose_file) == "postgres:16.16-alpine"


@pytest.mark.parametrize("service", ["app", "cache"])
def test_compose_image_missing(compose_file: Path, service: str) -> None:
    with pytest.raises(KeyError):
        compose_image(service, compose_file)
