"""Reviewed inventory inputs of the parser broker. Tooling: the broker never imports this."""

from pathlib import Path
from types import MappingProxyType


def policy_inputs():
    from scripts.generate_route_policy import load_review
    from scripts.limiter_policy import EnforcementRef, LimiterDefinition

    directory = Path(__file__).resolve().parents[1] / "tests/snapshots"
    policies, _ = load_review(directory / "parser-runner-policy-review.json")

    def ref(site, chain, node):
        return EnforcementRef(
            site, kind="service-call", phase="post-proof", call_chain=chain, regression_node=node
        )

    base = "tests/test_parser_runner.py::"
    reservation = base + "test_broker_reservation_admission_evidence"
    execution = base + "test_broker_execute_admission_evidence[upload_prepare]"
    # The same fixed broker route also carries C3 image_sanitize/dicom_preview;
    # their operation-specific executions are part of the strict evidence suite.
    cancellation = base + "test_broker_cancel_admission_evidence"
    budget = {
        "parser.runner": LimiterDefinition(
            "parser.runner",
            "family",
            None,
            None,
            2,
            120,
            "closed",
            65536,
            65536,
            (
                ref(
                    "parser_runner.scheduler.Scheduler.reserve",
                    (
                        "parser_runner.main.reserve",
                        "parser_runner.main.reserve_capacity",
                        "parser_runner.scheduler.Scheduler.reserve",
                    ),
                    reservation,
                ),
            ),
        ),
        "parser.execute": LimiterDefinition(
            "parser.execute",
            "family",
            None,
            None,
            2,
            120,
            "closed",
            100 * 1024**2 + 3 * 65536 + 4 * (100 + 400),
            113 * 1024**2,
            (
                ref(
                    "parser_runner.main.read_payload",
                    ("parser_runner.main.execute", "parser_runner.main.read_payload"),
                    execution,
                ),
            ),
        ),
        "parser.cancel": LimiterDefinition(
            "parser.cancel",
            "family",
            None,
            None,
            2,
            120,
            "closed",
            None,
            None,
            (
                ref(
                    "parser_runner.main.cancel_binding",
                    ("parser_runner.main.cancel", "parser_runner.main.cancel_binding"),
                    cancellation,
                ),
            ),
        ),
    }
    for control, source, maximum, node in (
        ("parser.family", "family", 1, reservation),
        ("parser.pending", "process", 100, base + "test_broker_pending_admission_evidence"),
        ("parser.family_pending", "family", 10, base + "test_broker_pending_admission_evidence"),
    ):
        budget[control] = LimiterDefinition(
            control,
            source,
            None,
            None,
            maximum,
            120,
            "closed",
            None,
            None,
            (
                ref(
                    "parser_runner.scheduler.Scheduler.reserve",
                    (
                        "parser_runner.main.reserve",
                        "parser_runner.main.reserve_capacity",
                        "parser_runner.scheduler.Scheduler.reserve",
                    ),
                    node,
                ),
            ),
        )
    return policies, MappingProxyType(budget)
