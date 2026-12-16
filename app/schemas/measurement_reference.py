"""Versioned measurement reference and safe, typed entry refusals."""

from typing import Any, Literal

from pydantic import BaseModel, Field

from app.models.measurement import MetricType

SERVER_DERIVED_FIELD_REASON = "canonical_* fields are computed by the server and can't be sent."


class MeasurementServerDerivedFieldOut(BaseModel):
    code: Literal["server_derived_field"] = Field(
        default="server_derived_field",
        description="A write supplied an output-only canonical field.",
    )
    reason: Literal["canonical_* fields are computed by the server and can't be sent."] = Field(
        default=SERVER_DERIVED_FIELD_REASON,
        description="Static explanation without submitted data.",
    )


def reject_measurement_canonical_fields(value: object) -> object:
    """Reject output-only fields without reflecting their names or submitted data."""
    from pydantic_core import PydanticCustomError

    if isinstance(value, dict):
        for key, child in value.items():
            if isinstance(key, str) and key.strip().lower().startswith("canonical_"):
                raise PydanticCustomError("server_derived_field", SERVER_DERIVED_FIELD_REASON)
            reject_measurement_canonical_fields(child)
    elif isinstance(value, list):
        for child in value:
            reject_measurement_canonical_fields(child)
    return value


class AffineUnitOut(BaseModel):
    scale: float
    offset: float


class MeasurementBoundsOut(BaseModel):
    hard_min: float
    hard_max: float
    soft_min: float
    soft_max: float
    value2_hard_min: float | None = None
    value2_hard_max: float | None = None


class MetricBoundsOut(MeasurementBoundsOut):
    metric_type: MetricType
    unit: str | None = None


class MetricUnitDefinitionOut(BaseModel):
    canonical_unit: str
    dimension: str
    allowed_units: list[str]
    aliases: dict[str, str]
    scale_offset: dict[str, AffineUnitOut]
    bounds: MeasurementBoundsOut | None


class UrgentMedicalResourcesOut(BaseModel):
    version: int
    country: str | None
    emergency_action: str
    fallback_emergency_action: str


class MeasurementReferenceOut(BaseModel):
    registry_version: int
    metrics: dict[str, MetricUnitDefinitionOut]
    urgent_resources: UrgentMedicalResourcesOut


class MeasurementRefusalOut(BaseModel):
    code: Literal["measurement_unit_unsupported", "measurement_value_out_of_bounds"]
    metric_type: MetricType
    field: Literal["unit", "value", "value2"]
    entered_unit: str | None
    allowed_units: list[str]
    min: float | None = None
    max: float | None = None


class MeasurementRefusalResponse(BaseModel):
    detail: MeasurementRefusalOut


class MeasurementValidationErrorOut(BaseModel):
    loc: list[str | int]
    msg: str
    type: str
    ctx: dict[str, Any] | None = None


class MeasurementSchemaValidationResponse(BaseModel):
    detail: list[MeasurementValidationErrorOut] | MeasurementServerDerivedFieldOut


class PublicMeasurementRefusalOut(BaseModel):
    code: Literal[
        "measurement_unit_unsupported", "measurement_value_out_of_bounds", "server_derived_field"
    ] = Field(description="The measurement entry refusal category.")
    message: Literal["Measurement entry refused"] = Field(
        description="Static public explanation without submitted data."
    )


class PublicMeasurementRefusalResponse(BaseModel):
    error: PublicMeasurementRefusalOut = Field(description="Public measurement refusal envelope.")
    detail: MeasurementRefusalOut | MeasurementServerDerivedFieldOut = Field(
        description="Typed entry refusal or static server-derived-field refusal."
    )


class PublicMeasurementValidationOut(BaseModel):
    code: Literal["validation_error"] = Field(description="Public field validation error category.")
    message: str = Field(
        description="Invalid field locations and reasons without submitted values."
    )


class PublicMeasurementValidationResponse(BaseModel):
    error: PublicMeasurementValidationOut = Field(description="Public field validation envelope.")


class MeasurementSchemaRejectionOut(BaseModel):
    code: Literal["validation_error"] = "validation_error"
    loc: list[str | int]
    message: str


class MeasurementBatchRejectionOut(BaseModel):
    index: int = Field(ge=0)
    detail: MeasurementRefusalOut | MeasurementSchemaRejectionOut


def measurement_refusal_from_errors(errors: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Canonical input takes precedence; policy errors expose only allowlisted context."""
    if any(error.get("type") == "server_derived_field" for error in errors):
        return MeasurementServerDerivedFieldOut().model_dump()
    for error in errors:
        if error.get("type") in {"measurement_unit_unsupported", "measurement_value_out_of_bounds"}:
            detail = (error.get("ctx") or {}).get("measurement_refusal")
            if isinstance(detail, dict):
                return MeasurementRefusalOut.model_validate(detail).model_dump(exclude_unset=True)
    return None
