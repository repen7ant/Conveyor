from pathlib import Path
from typing import Any

import yaml

COMPOSE_FILE = Path(__file__).resolve().parents[1] / "docker-compose.yml"


def compose_image(service: str, path: Path = COMPOSE_FILE) -> str:
    compose: dict[str, Any] = yaml.safe_load(path.read_text())
    image: str = compose["services"][service]["image"]
    return image
