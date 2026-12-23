"""A reviewed row may name a parametrized regression by its bare node (no ``[id]``): that means
every variant of it. ``AdmissionEvidence.passed`` must then credit the bare node with the union
of its variants' observations, and only while every variant that reported is complete and passing.
Without this, a bare reference never matched pytest's ``node[param]`` ids and the strict lane
ended red with ``missing_admission_observation`` for the whole /capabilities family."""

from __future__ import annotations

from scripts.route_policy import OperationKey
from tests.route_policy_evidence import AdmissionEvidence

BARE = "tests/test_x.py::test_enforced"
FIRST = OperationKey("POST", "/first")
SECOND = OperationKey("POST", "/second")
ALL_PHASES = ("setup", "call", "teardown")


def _run(evidence: AdmissionEvidence, node: str, operation, *, phases=ALL_PHASES, passed=True):
    evidence.observations[node].add(("api", "anonymous.global", operation))
    for phase in phases:
        evidence.phases[node].add(phase)
    if not passed:
        evidence.bad.add(node)


def test_a_bare_node_holds_the_union_of_its_passing_variants():
    evidence = AdmissionEvidence()
    _run(evidence, f"{BARE}[a]", FIRST)
    _run(evidence, f"{BARE}[b]", SECOND)
    passed = evidence.passed()
    assert passed[BARE] == {("anonymous.global", FIRST), ("anonymous.global", SECOND)}
    assert passed[f"{BARE}[a]"] == {("anonymous.global", FIRST)}


def test_a_failed_variant_leaves_the_bare_node_without_evidence():
    evidence = AdmissionEvidence()
    _run(evidence, f"{BARE}[a]", FIRST)
    _run(evidence, f"{BARE}[b]", SECOND, passed=False)
    passed = evidence.passed()
    assert BARE not in passed and f"{BARE}[b]" not in passed
    assert f"{BARE}[a]" in passed  # an exact reference to the passing variant still holds


def test_a_variant_that_never_finished_leaves_the_bare_node_without_evidence():
    evidence = AdmissionEvidence()
    _run(evidence, f"{BARE}[a]", FIRST)
    _run(evidence, f"{BARE}[b]", SECOND, phases=("setup", "call"))
    assert BARE not in evidence.passed()


def test_a_variant_that_observed_nothing_but_failed_still_blocks_the_bare_node():
    evidence = AdmissionEvidence()
    _run(evidence, f"{BARE}[a]", FIRST)
    evidence.phases[f"{BARE}[b]"].update(ALL_PHASES)
    evidence.bad.add(f"{BARE}[b]")
    assert BARE not in evidence.passed()


def test_an_unparametrized_node_is_unchanged_and_other_tests_do_not_leak_in():
    evidence = AdmissionEvidence()
    _run(evidence, BARE, FIRST)
    _run(evidence, "tests/test_x.py::test_other[a]", SECOND)
    passed = evidence.passed()
    assert passed[BARE] == {("anonymous.global", FIRST)}
    assert "tests/test_x.py::test_other" in passed
    assert ("anonymous.global", SECOND) not in passed[BARE]
