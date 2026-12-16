"""DM_ENVIRONMENT is a closed set: a typo refuses to start instead of skipping every
production check."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.config import Settings


@pytest.mark.parametrize("value", ["prod", "live", "Production2", ""])
def test_an_unknown_environment_refuses_to_start(value: str) -> None:
    with pytest.raises(ValidationError):
        Settings(environment=value)


@pytest.mark.parametrize("value", ["production ", "PRODUCTION", " Staging", "test"])
def test_case_and_spaces_are_ignored(value: str) -> None:
    assert Settings.model_validate({"environment": value}).environment == value.strip().lower()
