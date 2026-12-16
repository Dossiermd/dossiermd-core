"""Golden-corpus + safety tests for the voice-intent grammar.

The data (and the one matcher) live in ``tests/voice_corpus.py``; this file only replays it.
Every case runs through each ``NOISE`` variant (trailing full stop, leading filler, …) because
that is what a speech engine hands the parser. The SAFETY set must stay at 100%.
"""

from __future__ import annotations

import pytest

from app.services.voice_intent import parse_actions, parse_intent
from tests.voice_corpus import CASES, MULTI, NOISE, SAFETY, build_context, mismatches

VOCAB, MEMBERS, KWARGS, NAMES = build_context()
_LOGGABLE = {
    "supplement",
    "measurement",
    "water",
    "sleep",
    "dose",
    "journal",
    "symptom",
    "food",
    "exercise",
}


def _noisy(say: str) -> list[tuple[str, str]]:
    return [(tpl.format(say), label) for tpl, label in NOISE]


@pytest.mark.parametrize(("say", "want", "opts"), CASES, ids=[c[0] for c in CASES])
def test_corpus_case(say: str, want: dict, opts: dict) -> None:
    failures = []
    for text, label in _noisy(say):
        got = parse_intent(text, **KWARGS, **opts)
        bad = mismatches(got, want, NAMES)
        if bad:
            failures.append(
                f"[{label}] {text!r}: {', '.join(bad)} — got {got.kind} {got.summary!r}"
            )
    assert not failures, "\n".join(failures)


@pytest.mark.parametrize(("say", "want", "opts"), MULTI, ids=[c[0] for c in MULTI])
def test_corpus_multi_action(say: str, want: list[dict], opts: dict) -> None:
    for text, label in _noisy(say):
        got = parse_actions(text, **KWARGS, **opts)
        assert len(got) == len(want), (
            f"[{label}] {text!r}: {len(got)} actions {[(a.kind, a.summary) for a in got]}"
        )
        for i, (g, w) in enumerate(zip(got, want, strict=True)):
            bad = mismatches(g, w, NAMES)
            assert not bad, f"[{label}] {text!r} action {i}: {', '.join(bad)}"


@pytest.mark.parametrize(("say", "never", "reason"), SAFETY, ids=[c[0] for c in SAFETY])
def test_safety(say: str, never: set[str], reason: str | None) -> None:
    for text, label in _noisy(say):
        actions = parse_actions(text, **KWARGS)
        forbidden = [a for a in actions if a.kind in never]
        assert not forbidden, f"[{label}] {text!r} proposed {[a.summary for a in forbidden]}"
        if reason is not None:
            assert any(a.reason == reason for a in actions), (
                f"[{label}] {text!r}: reasons {[a.reason for a in actions]} (want {reason})"
            )


def test_negated_intake_explains_itself() -> None:
    # The card needs something to SAY when nothing is logged, or a negation looks like a
    # recognition failure and the user repeats it louder.
    r = parse_intent("I didn't take my metformin", **KWARGS)
    assert r.kind == "unknown" and r.reason == "negated"
    assert "nothing" in r.summary.lower()


def test_parse_intent_is_the_first_action() -> None:
    first = parse_intent("my weight is 82 and blood pressure 120 over 80", **KWARGS)
    assert first.metric_type == "weight" and first.value == 82


def test_known_product_hook_widens_new_item_evidence() -> None:
    # Without "my" and with no built-in evidence, an unfamiliar name is not proposed…
    assert parse_intent("took quercetin", supplements=[]).kind == "unknown"
    # …but the endpoint's catalogue check (a callable) is enough positive evidence.
    r = parse_intent("took quercetin", supplements=[], is_known_product=lambda n: n == "quercetin")
    assert r.kind == "supplement" and (r.supplement_name or "").lower() == "quercetin"


def test_time_is_never_in_the_future() -> None:
    # "at 10" said at 3 pm is this morning; "tonight" said at 3 pm is clamped to now.
    r = parse_intent("took my metformin tonight", **KWARGS)
    assert r.occurred_at is not None and r.occurred_at <= KWARGS["now"]


def test_loggable_kinds_are_exhaustive() -> None:
    # A new kind must be added to the safety sweep's vocabulary deliberately.
    assert {c[1]["kind"] for c in CASES} <= _LOGGABLE | {"unknown"}
