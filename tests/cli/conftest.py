import pytest
from pydantic import SecretStr

from conveyor.core.config import ApiSettings


@pytest.fixture
def cli_env(api_settings: ApiSettings, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in api_settings.model_dump().items():
        plain = value.get_secret_value() if isinstance(value, SecretStr) else str(value)
        monkeypatch.setenv(name.upper(), plain)
