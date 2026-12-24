import logging

import pytest
from pydantic import ValidationError

from datax.config import load_settings


def test_host_settings_do_not_override_defaults(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DATAX_LOG_LEVEL", raising=False)
    monkeypatch.setenv("LOG_LEVEL", "ERROR")
    (tmp_path / ".env").write_text("DATAX_LOG_LEVEL=DEBUG\n", encoding="utf-8")
    assert load_settings().log_level == "INFO"


def test_load_is_explicit_and_leaves_host_logging_alone(monkeypatch):
    root = logging.getLogger()
    before = (root.level, root.handlers.copy())
    monkeypatch.setenv("DATAX_LOG_LEVEL", "DEBUG")
    original = load_settings()
    monkeypatch.setenv("DATAX_LOG_LEVEL", "WARNING")
    assert load_settings().log_level == "WARNING"
    assert original.log_level == "DEBUG"
    assert (root.level, root.handlers) == before


@pytest.mark.parametrize("level", ["", "INVALID_LEVEL"])
def test_invalid_level_is_rejected_without_echoing_input(monkeypatch, level):
    monkeypatch.setenv("DATAX_LOG_LEVEL", level)
    with pytest.raises(ValidationError) as error:
        load_settings()
    assert error.value.errors()[0]["loc"] == ("log_level",)
    assert "input_value" not in str(error.value)
