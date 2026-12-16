"""Pure processor metadata shared by API and worker; no credentials or transport checks.

Incomplete/invalid metadata means policy unavailable. It is not a boot failure and
must never be interpreted as permission to receive or as a user's consent.
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from app.config import Settings
from app.extensions import inbound_disclosure


@dataclass(frozen=True)
class ProcessorPolicy:
    version: str
    processor: str
    processing_region: str
    retention_days: int
    disclosure: str
    privacy_url: str
    route_id: str
    deployment_region: str
    domain: str
    local_prefix: str
    via: str


def processor_policy(settings: Settings) -> ProcessorPolicy | None:
    version = settings.inbound_processor_policy_version.strip()
    processor = settings.inbound_processor_id.strip()
    region = settings.inbound_processing_region.strip()
    route = settings.inbound_processor_route_id.strip()
    url = settings.inbound_processor_privacy_url.strip()
    disclosure = settings.inbound_processor_disclosure.strip()
    domain = settings.inbound_address_domain.strip().lower()
    prefix = settings.inbound_local_prefix.strip().lower()
    days = settings.inbound_provider_retention_days
    if any(
        not value or len(value) > limit
        for value, limit in (
            (version, 64),
            (processor, 80),
            (region, 64),
            (route, 128),
            (url, 2048),
        )
    ):
        return None
    deployment_region = (settings.deployment_region or "").strip()
    if len(deployment_region) > 64 or days is None or days < 0:
        return None
    if (
        len(domain) > 253
        or not re.fullmatch(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?", domain)
        or any(
            not label or len(label) > 63 or label.startswith("-") or label.endswith("-")
            for label in domain.split(".")
        )
        or len(prefix) > 64
        or (prefix and not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+", prefix))
    ):
        return None
    try:
        parsed = urlsplit(url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.port == 0
            or any(char.isspace() or ord(char) < 32 for char in url)
        ):
            return None
        parsed.hostname.encode("idna")
    except (ValueError, UnicodeError):
        return None
    match = re.fullmatch(r"(postmark):([0-9]+):inbound|(imap|cli):([A-Za-z0-9_-]+)", route)
    if match is None:
        return None
    via = match[1] or match[3]
    shown = inbound_disclosure(settings, processor, via, region, days, disclosure)
    if shown is None:
        return None
    disclosure = shown
    if not disclosure or len(disclosure) > 2000:
        return None
    return ProcessorPolicy(
        version,
        processor,
        region,
        days,
        disclosure,
        url,
        route,
        deployment_region,
        domain,
        prefix,
        via,
    )


def processor_policy_digest(policy: ProcessorPolicy) -> str:
    canonical = json.dumps(
        asdict(policy), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
