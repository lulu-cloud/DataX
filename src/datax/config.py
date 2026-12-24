"""Explicit local configuration for DataX. No import-time setup."""

import os
from typing import Literal

from pydantic import BaseModel, ConfigDict


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"


def load_settings() -> Settings:
    """Read DataX options without changing the host application's logging."""
    level = os.getenv("DATAX_LOG_LEVEL")
    return Settings() if level is None else Settings.model_validate({"log_level": level})
