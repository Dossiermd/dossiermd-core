"""Merge of the sharded security-foundation lane: refuses everything the single strict run refuses.

``python -m tests.security_foundation_merge [--deselect NODE]... EVIDENCE.json...``

Each ``--security-shard=K/N`` run writes one evidence file (``tests/pg_races.py``). This merge exits
0 only if the N files together prove exactly what ONE unsharded strict run proves:

* the files are shards 1..N, one each, of the same selection, and that selection is the strict one;
* their node lists are a partition of the full selection, recollected here, not taken on trust;
* every shard test ran to completion and no shard recorded a bad result;
* the whole-selection collection checks hold on the union (required migration/replay nodes, both
  marker groups, parser runtime selected);
* the session-end checks (``validate_session``, the SAME function the single run calls) pass over
  the merged evidence.

``--deselect NODE`` drops that node's evidence, as a real deselection would leave it. It is for the
broker-evidence negative; the partition check still runs on the full selection first.

Failure lines go to stderr, one per failure; information goes to stdout.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

# The edition of the shards, which tests/conftest.py sets: the required hosted nodes
# (tests/pg_races.py) and the policy inventory join only when the extension is loaded.
# The extension's test package (``DM_EXTENSION_TESTS``) names it; importing tests.edition here
# would read the settings before the edition is chosen.
_TESTS = os.environ.get("DM_EXTENSION_TESTS", "")
_HOSTED_EXTENSION = importlib.import_module(_TESTS).EXTENSION if _TESTS else ""
os.environ.setdefault("DM_EXTENSIONS", _HOSTED_EXTENSION)

from tests import pg_races  # noqa: E402 -- after the edition is chosen
from tests.route_policy_evidence import AdmissionEvidence  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
_NODE = re.compile(r"[^\s:]+\.py::")
_KEYS = {
    "format": int,
    "shard": int,
    "total": int,
    "selection": str,
    "keyword": str,
    "require_parser_runtime": bool,
    "full_digest": str,
    "full_count": int,
    "shard_nodes": list,
    "selected": list,
    "bad": list,
    "migration_calls": list,
    "optional_prerequisites": dict,
    "counts": dict,
    "groups": dict,
    "evidence": dict,
    "parser_runtime": dict,
}


def collect_selection(selection: str) -> list[str]:
    """The full selection, collected afresh: ``pytest --collect-only -q -m <selection>``."""
    result = subprocess.run(  # noqa: S603 -- fixed interpreter and arguments, repository cwd
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-W",
            "ignore",
            "-o",
            "addopts=",  # pyproject adds -q; a second one prints per-file counts, not node ids
            "--collect-only",
            "-q",
            "-m",
            selection,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=1800,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"collection exited {result.returncode}")
    return [line for line in result.stdout.splitlines() if _NODE.match(line)]


def _load(path: str, fail) -> dict | None:
    name = Path(path).name
    try:
        doc = json.loads(Path(path).read_text())
        if not isinstance(doc, dict):
            raise ValueError
        for key, kind in _KEYS.items():
            if type(doc.get(key)) is not kind:
                raise ValueError(key)
        if doc["format"] != pg_races.EVIDENCE_FORMAT:
            raise ValueError("format")
        for key in ("observations", "phases"):
            if not isinstance(doc["evidence"].get(key), dict):
                raise ValueError(key)
        for key in ("bad", "violations"):
            if not isinstance(doc["evidence"].get(key), list):
                raise ValueError(key)
        for key in ("selected", "nonpasses"):
            if not isinstance(doc["parser_runtime"].get(key), list):
                raise ValueError(key)
        return doc
    except Exception:
        fail(f"unreadable-evidence: {name}")
        return None


def _structure(docs, full, fail) -> None:
    """Shards 1..N once each, one selection, one digest, and a partition of the full selection."""
    totals = {doc["total"] for doc in docs}
    if len(totals) != 1:
        fail(f"shard-total-mismatch: {sorted(totals)}")
        return
    total = totals.pop()
    seen = Counter(doc["shard"] for doc in docs)
    for index in range(1, total + 1):
        if seen[index] == 0:
            fail(f"missing-shard: {index}/{total}")
        elif seen[index] > 1:
            fail(f"duplicate-shard: {index}/{total}")
    for index in sorted(set(seen) - set(range(1, total + 1))):
        fail(f"unexpected-shard: {index}/{total}")
    if len(docs) != total:
        fail(f"shard-file-count: expected {total}, got {len(docs)}")
    for doc in docs:
        if doc["selection"] != pg_races.STRICT_SELECTION:
            fail(f"selection-mismatch: shard {doc['shard']} ran -m {doc['selection']!r}")
        if doc["keyword"]:
            fail(f"selection-mismatch: shard {doc['shard']} ran with -k {doc['keyword']!r}")
        if not doc["require_parser_runtime"]:
            fail(f"parser-runtime-not-required: shard {doc['shard']}")
    digest = pg_races.selection_digest(full)
    for doc in docs:
        if doc["full_digest"] != digest or doc["full_count"] != len(full):
            fail(f"digest-mismatch: shard {doc['shard']} saw a different full selection")
    placed = Counter(node for doc in docs for node in doc["shard_nodes"])
    wanted = Counter(full)
    for node in sorted(wanted - placed):
        fail(f"node-in-no-shard: {node}")
    for node in sorted(placed - wanted):
        fail(f"node-in-two-shards: {node}" if node in wanted else f"node-not-selected: {node}")


def _merged(docs, dropped: set[str]):
    """Union of the shards' evidence, without the deselected nodes."""

    def keep(nodes):
        return sorted(set(nodes) - dropped)

    evidence = AdmissionEvidence()
    union = {
        "shard_nodes": [],
        "selected": [],
        "bad": [],
        "migration_calls": [],
        "optional": {},
        "counts": {group: 0 for group in pg_races.GROUPS},
        "groups": {group: [] for group in pg_races.GROUPS},
        "parser_selected": [],
        "parser_nonpasses": [],
    }
    for doc in docs:
        union["shard_nodes"] += keep(doc["shard_nodes"])
        union["selected"] += keep(doc["selected"])
        union["bad"] += [(doc["shard"], node) for node in keep(doc["bad"])]
        union["migration_calls"] += keep(doc["migration_calls"])
        union["optional"].update(
            {n: r for n, r in doc["optional_prerequisites"].items() if n not in dropped}
        )
        for group in pg_races.GROUPS:
            union["groups"][group] += keep(doc["groups"].get(group, []))
        union["parser_selected"] += keep(doc["parser_runtime"]["selected"])
        union["parser_nonpasses"] += keep(doc["parser_runtime"]["nonpasses"])
        data = doc["evidence"]
        for node, rows in data["observations"].items():
            if node not in dropped:
                evidence.observations[node] |= {
                    (service, limiter, pg_races_operation(method, path))
                    for service, limiter, method, path in rows
                }
        for node, phases in data["phases"].items():
            if node not in dropped:
                evidence.phases[node] |= set(phases)
        evidence.bad |= set(keep(data["bad"]))
        evidence.violations |= set(data["violations"])
    return evidence, union


def pg_races_operation(method: str, path: str):
    from scripts.route_policy import OperationKey

    return OperationKey(method, path)


def _checks(docs, evidence, union, fail) -> None:
    """Per-shard results, completeness and the whole-selection collection checks."""
    for shard, node in sorted(union["bad"]):
        fail(f"shard-bad: shard {shard}: {node}")
    optional = union["optional"]
    for node in sorted(union["shard_nodes"]):
        phases = evidence.phases.get(node, set())
        need = {"setup", "teardown"} if node in optional else {"setup", "call", "teardown"}
        if not need <= phases:
            fail(f"incomplete-run: {node}: reported {sorted(phases)}")
    selected = set(union["selected"])
    for node in sorted(pg_races._required_nodes() - selected):
        fail(f"missing-required-node: {node}")
    for group in pg_races.GROUPS:
        if not union["groups"][group]:
            fail(f"empty-group: no selected test in {group}")
    if not union["parser_selected"]:
        fail("empty-parser-runtime: no selected parser_runtime test")
    for node in sorted(set(union["parser_nonpasses"])):
        fail(f"parser-runtime-nonpass: {node}")


def merge(paths, deselect=()) -> int:
    failures: list[str] = []

    def fail(line):
        failures.append(line)
        print(line, file=sys.stderr)

    docs = [doc for path in paths if (doc := _load(path, fail)) is not None]
    if not docs:
        fail("no-evidence: no readable shard evidence")
        return 1
    try:
        full = collect_selection(pg_races.STRICT_SELECTION)
    except Exception as exc:
        fail("collection-failure: " + type(exc).__name__ + ": " + str(exc))
        return 1
    _structure(docs, full, fail)
    dropped = set(deselect)
    for node in sorted(dropped - set(full)):
        fail(f"deselect-not-selected: {node}")
    if failures:
        return 1
    evidence, union = _merged(docs, dropped)
    _checks(docs, evidence, union, fail)
    if failures:
        return 1
    for node, reason in sorted(union["optional"].items()):
        print(f"Optional owner acceptance skipped: {node}: {reason}")
    counts = {group: len(union["groups"][group]) for group in pg_races.GROUPS}
    print(
        "Security foundation groups: "
        + ", ".join(f"{key}={value}" for key, value in counts.items())
    )
    print(f"Parser runtime groups: parser_runtime={len(set(union['parser_selected']))}")
    bad = pg_races.validate_session(evidence, set(union["migration_calls"]), fail)
    if bad:
        print(
            "Security foundation refuses skipped, xfailed or non-passing security results",
            file=sys.stderr,
        )
        return 1
    print(f"Security foundation merge accepted {len(docs)} shards, {len(full)} tests")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.security_foundation_merge")
    parser.add_argument("--deselect", action="append", default=[], metavar="NODE")
    parser.add_argument("evidence", nargs="+")
    args = parser.parse_args(argv)
    return merge(args.evidence, args.deselect)


if __name__ == "__main__":
    sys.exit(main())
