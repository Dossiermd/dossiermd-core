"""Measurement window metadata and the safe public refusal."""

import datetime
from typing import Literal

from pydantic import BaseModel


class MeasurementWindowOut(BaseModel):
    start: datetime.datetime | None
    end_exclusive: datetime.datetime | None
    tz: str
    assumed_utc: bool


class MeasurementWindowErrorOut(BaseModel):
    code: Literal["measurement_window_invalid"] = "measurement_window_invalid"
    message: Literal["Choose valid measurement dates and a time zone."] = (
        "Choose valid measurement dates and a time zone."
    )


class MeasurementWindowErrorResponse(BaseModel):
    detail: MeasurementWindowErrorOut
