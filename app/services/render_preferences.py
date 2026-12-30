"""Pure report/archive presentation resolution.

Policy and clock twins: web/src/lib/utils.ts ↔ Android ui/DateFormat.kt ↔ iOS
UI/DateFormat.swift. Device policy arrives as a canonical regional BCP-47 hint;
the server uses the committed country table, never its process locale.
"""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from app.country_formats import country_format
from app.localization import ISO_COUNTRY_CODES, is_valid_timezone
from app.schemas import DateStyle, RenderPreferencesOut, TimeStyle

if TYPE_CHECKING:
    from app.models.user import User


@dataclass(frozen=True)
class DisplayFallback:
    locale: str | None = None
    timezone: str | None = None


def _locale_policy(locale: str) -> tuple[str, str]:
    """Validate bounded BCP-47 syntax and read only region and Unicode hour cycle."""
    if not 1 <= len(locale) <= 35 or not re.fullmatch(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*", locale):
        raise ValueError("Invalid display preferences")
    parts = locale.lower().split("-")
    if parts[0] == "x":
        if len(parts) < 2 or any(len(part) > 8 for part in parts[1:]):
            raise ValueError("Invalid display preferences")
        return country_format("GB")
    language = parts[0]
    if not language.isalpha() or not 2 <= len(language) <= 8:
        raise ValueError("Invalid display preferences")
    i = 1
    if len(language) <= 3:
        for _ in range(3):
            if i < len(parts) and len(parts[i]) == 3 and parts[i].isalpha():
                i += 1
            else:
                break
    if i < len(parts) and len(parts[i]) == 4 and parts[i].isalpha():
        i += 1
    region = "GB"
    if i < len(parts) and (
        (len(parts[i]) == 2 and parts[i].isalpha()) or (len(parts[i]) == 3 and parts[i].isdigit())
    ):
        region = parts[i].upper()
        i += 1
    variants: set[str] = set()
    while i < len(parts) and (
        5 <= len(parts[i]) <= 8 or (len(parts[i]) == 4 and parts[i][0].isdigit())
    ):
        if parts[i] in variants:
            raise ValueError("Invalid display preferences")
        variants.add(parts[i])
        i += 1
    singletons: set[str] = set()
    unicode_parts: list[str] = []
    while i < len(parts):
        singleton = parts[i]
        if len(singleton) != 1 or singleton in singletons:
            raise ValueError("Invalid display preferences")
        singletons.add(singleton)
        i += 1
        start = i
        if singleton == "x":
            if i == len(parts) or any(len(part) > 8 for part in parts[i:]):
                raise ValueError("Invalid display preferences")
            break
        while i < len(parts) and 2 <= len(parts[i]) <= 8:
            i += 1
        if i == start:
            raise ValueError("Invalid display preferences")
        if singleton == "u":
            unicode_parts = parts[start:i]
    order, cycle = country_format(region)
    for index, part in enumerate(unicode_parts):
        if part == "hc" and index + 1 < len(unicode_parts):
            value = unicode_parts[index + 1]
            if value in ("h11", "h12"):
                cycle = "h12"
            elif value in ("h23", "h24"):
                cycle = "h24"
            break
    return order, cycle


def validate_display_fallback(locale: str | None, timezone: str | None) -> DisplayFallback:
    """Refuse invalid supplied hints without retaining their values in errors."""
    if locale is not None:
        _locale_policy(locale)
    if timezone is not None and (len(timezone) > 64 or not is_valid_timezone(timezone)):
        raise ValueError("Invalid display preferences")
    return DisplayFallback(locale, timezone)


def resolve_render_preferences(
    *,
    country: str | None,
    date_style: str | None,
    time_style: str | None,
    timezone: str | None,
    fallback: DisplayFallback = DisplayFallback(),
) -> RenderPreferencesOut:
    country = country or None
    if country:
        order, cycle = country_format(country if country in ISO_COUNTRY_CODES else "GB")
    else:
        try:
            order, cycle = _locale_policy(fallback.locale or "en-GB")
        except ValueError:
            order, cycle = country_format("GB")
    date = cast(DateStyle, date_style if date_style in ("dmy", "mdy", "ymd", "long") else "auto")
    time = cast(TimeStyle, time_style if time_style in ("h12", "h24") else "auto")
    zone = next(
        (value for value in (timezone, fallback.timezone) if value and is_valid_timezone(value)),
        "UTC",
    )
    return RenderPreferencesOut(
        country=country,
        date_style=date,
        time_style=time,
        date_order=cast(
            Literal["dmy", "mdy", "ymd"],
            "dmy" if date == "long" else order if date == "auto" else date,
        ),
        hour_cycle=cast(Literal["h12", "h24"], cycle if time == "auto" else time),
        timezone=zone,
    )


def render_preferences_for_user(
    user: User | None, *, fallback: DisplayFallback = DisplayFallback()
) -> RenderPreferencesOut:
    return resolve_render_preferences(
        country=user.country if user else None,
        date_style=user.date_style if user else None,
        time_style=user.time_style if user else None,
        timezone=user.timezone if user else None,
        fallback=fallback if user is not None else DisplayFallback(),
    )


def render_clock(value: str | None, preferences: RenderPreferencesOut) -> str:
    """Display a wall clock for describe_schedule, without any timezone conversion."""
    if value is None or value == "":
        return ""
    if not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value):
        return "Time unavailable"
    if preferences.hour_cycle == "h24":
        return value
    hour = int(value[:2])
    return f"{hour % 12 or 12}:{value[3:]} {'AM' if hour < 12 else 'PM'}"


_ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")


def render_dates(text: str, preferences: RenderPreferencesOut) -> str:
    """``text`` with its ISO civil dates as the account writes them. ↔ web ``formatDate``."""

    def render(match: re.Match[str]) -> str:
        try:
            day = datetime.date.fromisoformat(match.group())
        except ValueError:
            return match.group()
        if preferences.date_style == "long":
            return f"{day.day} {day:%b} {day.year}"
        parts = {"d": f"{day:%d}", "m": f"{day:%m}", "y": f"{day.year:04d}"}
        separator = "-" if preferences.date_order == "ymd" else "/"
        return separator.join(parts[key] for key in preferences.date_order)

    return _ISO_DATE.sub(render, text)
