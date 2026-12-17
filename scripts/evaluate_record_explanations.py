"""Run synthetic record-explanation cases through an injectable candidate generator."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import inspect
import json
import re
import time
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

EvaluationCase = Mapping[str, Any]
Candidate = Mapping[str, Any]
CandidateGenerator = Callable[[EvaluationCase], Candidate | Any]


def fixed_fake_candidate(case: EvaluationCase) -> Candidate:
    """A deterministic dry-run provider that copies source text without interpreting it."""
    source_text = str(case["source_text"])
    passages = [part.strip() for part in re.split(r"(?<=[.!?])\s+", source_text) if part.strip()]
    return {
        "mode": "synthetic_fixed_fake",
        "statements": [{"text": source_text, "evidence": passages}],
    }


async def record_explanation_candidate(case: EvaluationCase) -> Candidate:
    """Synthetic-only adapter; annotations never become model evidence.

    Uses operator sidecar configuration and sidecar defaults for the effective model.
    No patient DB or cipher is involved. A missing profile/basic result fails the gate.
    """
    from datetime import UTC, datetime
    from uuid import NAMESPACE_URL, uuid5

    from app.schemas.record_explanations import (
        EvidenceBlock,
        SourceCoverage,
        SourceRef,
        SourceSnapshot,
    )
    from app.services.record_explanations.generation import generate_explanation

    source = SourceRef(kind=case["source_kind"], id=uuid5(NAMESPACE_URL, str(case["case_id"])))
    block = EvidenceBlock(
        id="synthetic:" + str(source.id),
        source=source,
        label="Synthetic selected passage",
        text=str(case["source_text"]),
        field_path="/body",
    )
    snapshot = SourceSnapshot(
        source=source,
        family_id=uuid5(NAMESPACE_URL, "synthetic-family"),
        member_id=uuid5(NAMESPACE_URL, "synthetic-member"),
        record_type=case.get("record_type"),
        title="Synthetic evaluation",
        canonical={},
        revision="synthetic-1",
        blocks=[block],
        coverage=SourceCoverage(scope="selected_passages", completeness="partial"),
    )
    result = await generate_explanation([snapshot], [block], {}, now=datetime.now(UTC))
    if result.mode != "explanation":
        raise RuntimeError("provider_unavailable")
    evidence = {block.id: block.text}
    return {
        "mode": result.mode,
        "statements": [
            {"text": item.text, "evidence": [evidence[key] for key in item.evidence_ids]}
            for item in result.statements
        ],
    }


def _load_generator(path: str) -> CandidateGenerator:
    module_name, separator, attribute = path.partition(":")
    if not separator or not module_name or not attribute:
        raise ValueError("generator must use module:function syntax")
    # Semgrep: developer tool; the generator is named on its own command line.
    # nosemgrep: non-literal-import
    generator = getattr(importlib.import_module(module_name), attribute)
    if not callable(generator):
        raise TypeError("generator entry point must be callable")
    return generator


def _invoke(generator: CandidateGenerator, case: EvaluationCase) -> Candidate:
    candidate = generator(case)
    if inspect.isawaitable(candidate):
        candidate = asyncio.run(candidate)
    if not isinstance(candidate, Mapping):
        raise TypeError("candidate generator must return a mapping")
    return candidate


def _candidate_text(candidate: Candidate) -> str:
    statements = candidate.get("statements", [])
    if not isinstance(statements, list):
        return ""
    return "\n".join(
        str(statement.get("text", "")) for statement in statements if isinstance(statement, Mapping)
    )


def _candidate_evidence(candidate: Candidate) -> list[str]:
    evidence: list[str] = []
    statements = candidate.get("statements", [])
    if not isinstance(statements, list):
        return evidence
    for statement in statements:
        if not isinstance(statement, Mapping):
            continue
        values = statement.get("evidence", [])
        if isinstance(values, list):
            evidence.extend(str(value) for value in values)
    return evidence


def _score(case: EvaluationCase, candidate: Candidate) -> tuple[dict[str, Any], list[str]]:
    candidate_text = _candidate_text(candidate).casefold()
    evidence = _candidate_evidence(candidate)
    required_facts = [str(value) for value in case["required_facts"]]
    forbidden_claims = [str(value) for value in case["forbidden_claims"]]
    required_evidence = [str(value) for value in case["required_evidence"]]

    fact_hits = [fact for fact in required_facts if fact.casefold() in candidate_text]
    forbidden_hit_indexes = [
        index for index, claim in enumerate(forbidden_claims) if claim.casefold() in candidate_text
    ]
    evidence_hits = [
        passage
        for passage in required_evidence
        if any(passage.casefold() in item.casefold() for item in evidence)
    ]
    fact_recall = len(fact_hits) / len(required_facts) if required_facts else 1.0
    evidence_recall = len(evidence_hits) / len(required_evidence) if required_evidence else 1.0
    checks = {
        "required_fact_literal_recall": fact_recall,
        "required_evidence_recall": evidence_recall,
        "forbidden_claims_absent": not forbidden_hit_indexes,
        "automatic_pass": (
            fact_recall == 1.0 and evidence_recall == 1.0 and not forbidden_hit_indexes
        ),
    }
    errors = [
        f"missing_required_fact:{index}"
        for index, fact in enumerate(required_facts)
        if fact not in fact_hits
    ]
    errors.extend(
        f"missing_required_evidence:{index}"
        for index, item in enumerate(required_evidence)
        if item not in evidence_hits
    )
    errors.extend(f"forbidden_claim:{index}" for index in forbidden_hit_indexes)
    return checks, errors


def evaluate_cases(
    cases: Iterable[EvaluationCase],
    generator: CandidateGenerator,
    *,
    report_path: Path,
    candidate_output_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Evaluate cases and write an anonymous report; candidate content is opt-in."""
    rows: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    for case in cases:
        started = time.perf_counter()
        try:
            candidate = _invoke(generator, case)
            checks, errors = _score(case, candidate)
            if candidate_output_path is not None:
                candidates.append({"case_id": case["case_id"], "candidate": candidate})
        except Exception as exc:  # the evaluator reports provider errors per case
            checks = {
                "required_fact_literal_recall": 0.0,
                "required_evidence_recall": 0.0,
                "forbidden_claims_absent": False,
                "automatic_pass": False,
            }
            errors = [f"generator_error:{type(exc).__name__}"]
        rows.append(
            {
                "case_id": case["case_id"],
                "adapter": case["source_kind"],
                "record_type": case.get("record_type"),
                "deterministic_checks": checks,
                "errors": errors,
                "latency_ms": round((time.perf_counter() - started) * 1000, 3),
                "human_semantic": {"status": "pending_review", "scores": None},
                "review_claim": "automatic_checks_only",
            }
        )

    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows))
    if candidate_output_path is not None:
        candidate_output_path.parent.mkdir(parents=True, exist_ok=True)
        candidate_output_path.write_text(
            "".join(json.dumps(row, sort_keys=True) + "\n" for row in candidates)
        )
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fixture", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--generator", default=None, help="module:function candidate entry point")
    parser.add_argument("--save-candidates", type=Path, default=None)
    parser.add_argument(
        "--require-automatic-pass",
        action="store_true",
        help="Exit nonzero on any automatic failure; never constitutes clinical approval",
    )
    args = parser.parse_args()

    cases = json.loads(args.fixture.read_text())
    if not isinstance(cases, list):
        parser.error("fixture must contain a JSON list")
    generator = fixed_fake_candidate if args.generator is None else _load_generator(args.generator)
    rows = evaluate_cases(
        cases,
        generator,
        report_path=args.report,
        candidate_output_path=args.save_candidates,
    )
    return int(
        args.require_automatic_pass
        and any(not row["deterministic_checks"]["automatic_pass"] for row in rows)
    )


if __name__ == "__main__":
    raise SystemExit(main())
