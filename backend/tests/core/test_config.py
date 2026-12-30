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


@pytest.mark.parametrize(
    ("address", "tls", "ok"),
    [
        ("127.0.0.1", False, True),  # behind nginx on the same host
        ("::1", False, True),
        ("localhost", False, True),
        ("0.0.0.0", False, False),  # noqa: S104 - the refusal under test (Tier S's address)
        ("10.1.2.3", False, False),
        ("0.0.0.0", True, True),  # noqa: S104
    ],
)
def test_production_refuses_plain_http_off_loopback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: object, address: str, tls: bool, ok: bool
) -> None:
    """ASVS V12.3.1 (internal review, finding 6)."""
    monkeypatch.setenv("OCRICR_API__ADDRESS", address)
    if tls:
        monkeypatch.setenv("OCRICR_API__TLS_CERT_FILE", "/run/secrets/api.crt")
        monkeypatch.setenv("OCRICR_API__TLS_KEY_FILE", "/run/secrets/api.key")
    if ok:
        assert load_settings().api.address == address
    else:
        with pytest.raises(ValidationError, match="plain HTTP"):
            load_settings()
    monkeypatch.setenv("OCRICR_ENVIRONMENT", "dev")
    assert load_settings().api.address == address  # development may do as it likes


ML = {
    "OCRICR_ML__MODELS_DIR": "/var/lib/ocricr/models",
    "OCRICR_ML__TRUSTED_KEY_FILES": '["/run/ocricr/model-keys/model.pub"]',
    "OCRICR_ML__TEXT_MODEL": "ppocr_v6_medium_rec@6.0.0",
}


def test_reading_models_are_off_by_default_and_configured_together(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert load_settings().ml.text_model is None
    for name, value in ML.items():
        monkeypatch.setenv(name, value)
    assert load_settings().ml.text_model == "ppocr_v6_medium_rec@6.0.0"
    for name, value in ML.items():
        monkeypatch.delenv(name)
        with pytest.raises(ValidationError):
            load_settings()
        monkeypatch.setenv(name, value)


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("OCRICR_ML__MODELS_DIR", "models"),
        ("OCRICR_ML__TRUSTED_KEY_FILES", '["/var/lib/ocricr/models/model.pub"]'),
        ("OCRICR_ML__TEXT_MODEL", "../elsewhere@6.0.0"),
        ("OCRICR_ML__TEXT_MODEL", "ppocr_v6_medium_rec@.."),
        ("OCRICR_ML__TEXT_MODEL", "ppocr_v6_medium_rec"),
    ],
)
def test_unsafe_model_settings_are_refused(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str
) -> None:
    for key, good in ML.items():
        monkeypatch.setenv(key, good)
    monkeypatch.setenv(name, value)
    with pytest.raises(ValidationError):
        load_settings()


def test_one_person_is_off_by_default_and_refused_in_production(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert load_settings().review.one_person is False
    monkeypatch.setenv("OCRICR_REVIEW__ONE_PERSON", "true")
    monkeypatch.setenv("OCRICR_ENVIRONMENT", "dev")
    assert load_settings().review.one_person is True
    monkeypatch.setenv("OCRICR_ENVIRONMENT", "prod")
    with pytest.raises(ValidationError, match="one_person"):
        load_settings()
