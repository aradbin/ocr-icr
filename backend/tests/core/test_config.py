import pytest
from pydantic import ValidationError

from ocricr.core.config import Environment, load_settings


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    import os

    for key in list(os.environ):
        if key.startswith("OCRICR_"):
            monkeypatch.delenv(key)


def test_defaults_are_production_safe() -> None:
    settings = load_settings()
    assert settings.environment is Environment.PROD
    assert settings.log_strict is False
    assert settings.storage.backend == "filesystem"


def test_environment_variables_and_nesting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCRICR_ENVIRONMENT", "dev")
    monkeypatch.setenv("OCRICR_LOGGING__LEVEL", "DEBUG")
    monkeypatch.setenv("OCRICR_STORAGE__FILESYSTEM_ROOT", "/srv/objects")
    settings = load_settings()
    assert settings.environment is Environment.DEV
    assert settings.logging.level == "DEBUG"
    assert settings.log_strict is True
    assert str(settings.storage.filesystem_root) == "/srv/objects"


def test_explicit_strict_overrides_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCRICR_ENVIRONMENT", "prod")
    monkeypatch.setenv("OCRICR_LOGGING__STRICT", "true")
    assert load_settings().log_strict is True


def test_unknown_and_invalid_values_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OCRICR_LOGGING__LEVEL", "LOUD")
    with pytest.raises(ValidationError):
        load_settings()


def test_settings_are_immutable() -> None:
    settings = load_settings()
    with pytest.raises(ValidationError):
        settings.environment = Environment.DEV  # type: ignore[misc]
