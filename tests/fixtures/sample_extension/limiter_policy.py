"""The sample extension's reviewed limiters (``scripts/limiter_policy.py`` reads them)."""

from collections.abc import Mapping

from app.config import Settings
from scripts.limiter_policy import EnforcementRef, LimiterDefinition

CAPABILITY_ADAPTERS = ("tests.fixtures.sample_extension.capability_adapter",)


def limiters(settings: Settings) -> Mapping[str, LimiterDefinition]:
    ref = EnforcementRef("tests.fixtures.sample_extension.routes.ping", kind="service-call")
    return {
        "sample_extension.ping": LimiterDefinition(
            "sample_extension.ping", "network", 5, 60, None, 1.0, "closed", None, None, (ref,)
        )
    }
