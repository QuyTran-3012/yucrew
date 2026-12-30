# library-expected: templates/config_test.py::test_config
from dataclasses import FrozenInstanceError
import pytest
from sample import Settings


def test_config(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APP_PORT", "8080")
    settings = Settings.from_env()
    monkeypatch.setenv("APP_PORT", "9000")
    assert settings.port == 8080
    with pytest.raises(FrozenInstanceError):
        setattr(settings, "".join(("po", "rt")), 1)
    for value in ("", "wrong", "0", "65536", "9" * 5000):
        monkeypatch.setenv("APP_PORT", value)
        with pytest.raises(ValueError) as error:
            Settings.from_env()
        assert str(error.value) == "Invalid APP_PORT"
    monkeypatch.delenv("APP_PORT")
    with pytest.raises(ValueError, match="APP_PORT"):
        Settings.from_env()
