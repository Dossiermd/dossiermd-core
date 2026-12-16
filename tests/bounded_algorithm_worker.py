"""Fixed synthetic cases for the deadline/resource harness. Never accepts source text."""

# Start diagnostics before the remaining stdlib and application imports.
# ruff: noqa: E402

from __future__ import annotations

import resource
import time

_WORKER_STARTED = time.monotonic()
_WORKER_CPU_STARTED = time.process_time()

import asyncio
import io
import json
import logging
import signal
import sys
import tracemalloc
from contextlib import aclosing, contextmanager, redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from tests.bounded_algorithm_helpers import PHASE_BUDGETS, process_peak_rss


class WorkerMetrics:
    def __init__(self):
        self.phase = "startup"
        self.phase_metrics = {}
        self.started = _WORKER_STARTED
        self.cpu_started = _WORKER_CPU_STARTED
        # Keep the protocol outside redirected application stdout/stderr.
        self.stream = sys.stdout
        signal.signal(signal.SIGPROF, signal.SIG_DFL)
        signal.setitimer(
            signal.ITIMER_PROF,
            max(0.001, PHASE_BUDGETS["startup"] - (time.process_time() - self.cpu_started)),
        )
        self.emit()

    def advance(self, phase):
        now, cpu = time.monotonic(), time.process_time()
        self.phase_metrics[self.phase] = dict(
            elapsed_seconds=now - self.started,
            cpu_seconds=cpu - self.cpu_started,
            # Process high-water RSS at this boundary, not an additive phase allocation.
            peak_rss_bytes=process_peak_rss("self"),
        )
        self.phase = phase
        self.started, self.cpu_started = now, cpu
        # SIGPROF terminates even during native work; the parent kills/reaps the group.
        signal.setitimer(signal.ITIMER_PROF, PHASE_BUDGETS.get(phase, 0))
        self.emit()

    def emit(self, **payload):
        print(
            json.dumps(
                dict(
                    phase=self.phase,
                    phase_started=self.started,
                    phase_metrics=self.phase_metrics,
                    peak_rss_bytes=process_peak_rss("self"),
                    **payload,
                )
            ),
            file=self.stream,
            flush=True,
        )


class AuditObserver:
    def __init__(self):
        import app.audit.log as audit

        self.audit = audit
        self.guard = audit.bounded_audit_input
        self.tokens = audit._evidence_tokens
        self.counts = dict(
            scanner_input_chars=0, audit_opcodes=0, scanner_opcodes=0, audit_peak_alloc_bytes=0
        )
        self.scanned = self.opcodes = self.scanner_opcodes = 0
        self.redacting = False

    def bounded(self, text, *, max_chars):
        value = self.guard(text, max_chars=max_chars)
        if self.redacting and value is not None and value != "[redacted]":
            self.scanned += len(value)
        return value

    def evidence(self, text):
        self.scanned += len(text) if text is not None else 0
        return self.tokens(text)

    def trace(self, frame, event, arg):
        if frame.f_code.co_filename != self.audit.__file__:
            return None
        if event == "call":
            frame.f_trace_opcodes = True
            frame.f_trace_lines = False
        elif event == "opcode":
            self.opcodes += 1
            if frame.f_code is self.tokens.__code__:
                self.scanner_opcodes += 1
        return self.trace

    def measure(self, operation, *args, redacting=False, **kwargs):
        self.scanned = self.opcodes = self.scanner_opcodes = 0
        self.redacting = redacting
        # Inputs, imports and observers already exist; measure just the actual pure call.
        # Python 3.12 needs an opcode-enabled frame when the trace is first installed.
        sys._getframe().f_trace_opcodes = True
        sys.settrace(self.trace)
        tracemalloc.start()
        try:
            result = operation(*args, **kwargs)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            sys.settrace(None)
            tracemalloc.stop()
        for name, value in (
            ("scanner_input_chars", self.scanned),
            ("audit_opcodes", self.opcodes),
            ("scanner_opcodes", self.scanner_opcodes),
            ("audit_peak_alloc_bytes", peak),
        ):
            self.counts[name] = max(self.counts[name], value)
        return result


def audit_case(case, size, metrics=None):
    from app.models.audit import AuditAction

    observer = AuditObserver()
    audit = observer.audit
    if metrics is not None:
        metrics.advance("operation")
    if case == "audit_guard_bypass":
        # Disposable child only: linear scanner stays intact, but admission is bypassed.
        observer.guard = lambda text, *, max_chars: text
    with (
        patch.object(audit, "bounded_audit_input", observer.bounded),
        patch.object(audit, "_evidence_tokens", observer.evidence),
    ):
        if case != "audit_admitted_runs":
            samples = ["a" * size]
            if case == "audit_near_email":
                samples = ["a@" * (size // 2), "a." * ((size - 4) // 2) + "a@x."]
            for text in samples:
                assert len(text) == size
                fields = observer.measure(
                    audit.sanitize_audit_fields, AuditAction.document_create, text, text
                )
                redacted = observer.measure(audit._redact, text, redacting=True)
            result = dict(
                resource=fields.resource,
                reason=fields.reason,
                evidence_ids=list(fields.evidence_ids),
                redacted=redacted,
            )
        else:
            exact = True
            vectors = 0
            for cap in (200, 500):
                samples = [
                    (None, None),
                    ("", ""),
                    *[(char * cap, char * cap) for char in ("a", "+", ".", "-", "é", "!")],
                    ("a@" * (cap // 2), "[email]"),
                    ("a." * (cap // 2 - 1) + "a@", "[email]"),
                    ("Zoë+care@example.test", "[email]"),
                    ("a@@b", "[email]"),
                    ("(a@b)\u00a0c@d!", "([email])\u00a0[email]!"),
                    ("a@b " * (cap // 4), "[redacted]"),
                    ("a" * (cap + 1), "[redacted]"),
                ]
                for text, expected in samples:
                    got = observer.measure(audit._redact, text, max_chars=cap, redacting=True)
                    exact &= got == expected
                    vectors += 1
            identifier = "10000000-0000-0000-0000-000000000001"
            projection = [
                (None, None, None, ()),
                ("", "", None, ()),
                (identifier, None, identifier, (identifier,)),
                ("device:" + identifier, identifier.upper(), identifier, (identifier,)),
                ("f" + identifier, identifier + "f", None, ()),
                ("-" + identifier, identifier + "-", None, ()),
                (None, "(" + identifier.upper() + ")", None, (identifier,)),
                ("a" * 200, "+" * 500, None, ()),
                (identifier + "a" * 200, identifier + "a" * 500, None, ()),
            ]
            for source, reason, expected_resource, evidence in projection:
                fields = observer.measure(
                    audit.sanitize_audit_fields, AuditAction.document_create, source, reason
                )
                exact &= (
                    fields.resource == expected_resource
                    and fields.reason == "Action recorded."
                    and fields.evidence_ids == evidence
                    and fields.format_version == 1
                )
                vectors += 1
            observer.counts["vectors"] = vectors
            result = {"exact_vectors": exact}
    if metrics is not None:
        metrics.advance("verification")
    return observer.counts, result


@contextmanager
def capture_worker_logs():
    logs = io.StringIO()

    class CaptureLogs(logging.Handler):
        def emit(self, record):
            logs.write(repr(record.__dict__) + self.format(record))

    handler = CaptureLogs()
    loggers = [logging.getLogger()] + [
        logger
        for logger in logging.root.manager.loggerDict.values()
        if isinstance(logger, logging.Logger) and not logger.disabled
    ]
    levels = [(logger, logger.level) for logger in loggers]
    sinks = [logger for logger in loggers if logger is logging.getLogger() or not logger.propagate]
    try:
        for logger in loggers:
            logger.setLevel(logging.DEBUG)
        for logger in sinks:
            logger.addHandler(handler)
        with redirect_stdout(logs), redirect_stderr(logs):
            yield logs
    finally:
        for logger in sinks:
            logger.removeHandler(handler)
        for logger, level in levels:
            logger.setLevel(level)


async def malware_case(case, size, conftest, metrics=None):
    import uuid

    import pytest
    from fastapi import HTTPException
    from sqlalchemy import event, func, select
    from sqlalchemy.orm import Session

    import app.api.exercise as exercise
    import app.db as db
    from app.api.uploads import record_malware_block, scan_uploads
    from app.main import app
    from app.models.audit import ActorType, AuditAction, AuditLog
    from app.models.exercise import WorkoutSession
    from app.services import blobstore, parser_client, route_import
    from app.services.malware import MalwareFound, get_scanner
    from tests.test_malware_scan import _auth, _ctx

    counts = dict(malware_actions=0, parser_calls=0, clinical_writes=0, storage_writes=0)
    filename = "PATIENT_SENTINEL" + "a@" * ((size - 20) // 2) + ".gpx"
    assert len(filename) == size
    signature = "SIGNATURE_SENTINEL"

    class PositiveScanner:
        async def scan(self, data, name):
            raise MalwareFound(name, signature)

        scan_if_warm = scan

    def parser_called(*args, **kwargs):
        counts["parser_calls"] += 1
        raise AssertionError("rejected_upload_reached_parser")

    async def storage_called(*args, **kwargs):
        counts["storage_writes"] += 1
        raise AssertionError("rejected_upload_reached_storage")

    def clinical_flush(session, context, instances):
        for obj in session.new | session.dirty:
            if obj.__tablename__ in {
                "workout_sessions",
                "workout_exercises",
                "workout_sets",
                "documents",
                "measurements",
            }:
                counts["clinical_writes"] += 1

    request = SimpleNamespace(
        path=Path(__file__),
        node=SimpleNamespace(name="bounded_algorithm_worker", get_closest_marker=lambda _: None),
    )
    with capture_worker_logs() as logs, TemporaryDirectory(prefix="bounded-algorithm-") as tmp:
        with pytest.MonkeyPatch.context() as monkeypatch:
            conftest.fresh_console_mail_budgets.__wrapped__(monkeypatch, request)
            auth_policy = conftest.memory_auth_policy.__wrapped__(monkeypatch, request)
            fixture = conftest.client.__wrapped__(
                None, monkeypatch, request, auth_policy, Path(tmp)
            )
            parser_fixture = conftest.configured_parser_client.__wrapped__(monkeypatch)
            async with aclosing(fixture), aclosing(parser_fixture):
                await anext(parser_fixture)
                client = await anext(fixture)
                family, actor = uuid.UUID(int=1), uuid.UUID(int=2)
                if case == "malware_multipart_warm":
                    token, unit, member = await _ctx(client, "bounded-worker@example.com")
                    family = uuid.UUID(unit)
                    me = (await client.get("/me", headers=_auth(token))).json()
                    actor = uuid.UUID(me["id"])
                monkeypatch.setattr(route_import, "parse_route_file", parser_called)
                monkeypatch.setattr(exercise, "import_route_session", parser_called)
                monkeypatch.setattr(parser_client.ClientReservation, "execute", parser_called)
                for store in (blobstore.DbBlobStore, blobstore.FsBlobStore, blobstore.S3BlobStore):
                    monkeypatch.setattr(store, "put", storage_called)
                event.listen(Session, "before_flush", clinical_flush)
                try:
                    if metrics is not None:
                        metrics.advance("operation")
                    status, detail, response_text = None, None, ""
                    if case == "malware_multipart_warm":
                        app.dependency_overrides[get_scanner] = PositiveScanner
                        response = await client.post(
                            f"/families/{family}/workout-sessions/import",
                            data={"member_id": member},
                            files={
                                "file": (
                                    filename,
                                    b"synthetic-positive-scan",
                                    "application/gpx+xml",
                                )
                            },
                            headers=_auth(token),
                        )
                        status = response.status_code
                        detail = response.json().get("detail")
                        response_text = response.text
                    else:
                        async with db.SessionLocal() as session:
                            if case == "malware_filename":
                                await record_malware_block(
                                    session, family, actor, MalwareFound(filename, signature)
                                )
                                await session.commit()
                            else:
                                try:
                                    await scan_uploads(
                                        PositiveScanner(),
                                        [(filename, b"synthetic-positive-scan")],
                                        session,
                                        family,
                                        actor,
                                    )
                                except HTTPException as exc:
                                    status, detail = exc.status_code, exc.detail
                                    response_text = str(exc.detail)
                                # A rejection rollback cannot erase the committed audit.
                                await session.rollback()
                    if metrics is not None:
                        metrics.advance("verification")
                    async with db.SessionLocal() as session:
                        rows = (await session.scalars(select(AuditLog))).all()
                        blocked = [
                            r for r in rows if r.action == AuditAction.document_malware_blocked
                        ]
                        counts["malware_actions"] = len(blocked)
                        counts["clinical_writes"] += await session.scalar(
                            select(func.count()).select_from(WorkoutSession)
                        )
                        safe = len(blocked) == 1
                        for row in blocked:
                            safe &= (
                                row.resource is not None
                                and str(uuid.UUID(row.resource)) == row.resource
                                and row.evidence_ids == [row.resource]
                                and row.reason == "Action recorded."
                                and row.format_version == 1
                                and row.actor_type == ActorType.user
                                and row.actor_id == str(actor)
                                and row.family_id == family
                            )
                        persisted = repr([(r.resource, r.reason, r.evidence_ids) for r in rows])
                    result = dict(
                        status=status,
                        fixed_response=detail == "malware_detected",
                        committed_safe_audit=bool(safe),
                    )
                finally:
                    event.remove(Session, "before_flush", clinical_flush)
                # Finish the fixture's ordinary teardown as well as its generator cleanup.
                with pytest.raises(StopAsyncIteration):
                    await anext(fixture)
    result["no_sentinels"] = all(
        sentinel not in surface
        for sentinel in ("PATIENT_SENTINEL", "SIGNATURE_SENTINEL")
        for surface in (persisted, response_text, logs.getvalue())
    )
    return counts, result


def route_case(case, size, metrics):
    from garmin_fit_sdk import Decoder

    from app.services import route_import
    from parser_runner.contract import ParserFailure
    from tests.route_fixtures import route_input

    data = route_input(case, size)
    counts = dict(
        max_depth=0,
        retained_points=0,
        max_element_text_bytes=0,
        point_slots=0,
        point_allocations=0,
        retained_unused_sdk_messages=0,
        retained_session_sports=0,
        peak_sdk_state_slots=0,
        developer_field_visits=0,
        xml_start_calls=0,
    )
    original = Decoder.read
    observed = []
    targets = []
    target_init = route_import._RouteTarget.__init__

    def init(target):
        target_init(target)
        targets.append(target)

    def iterate(values):
        for value in list.__iter__(values):
            if values.kind == "fields":
                counts["developer_field_visits"] += 1
            yield value

    xml_start = route_import.BoundedXmlTarget.start

    def start(target, tag, attrs):
        counts["xml_start_calls"] += 1
        return xml_start(target, tag, attrs)

    def read(decoder, *args, **kwargs):
        try:
            result = original(decoder, *args, **kwargs)
            messages = result[0]
            counts["retained_unused_sdk_messages"] = sum(
                len(v)
                for k, v in messages.items()
                if k not in ("record_mesgs", "hr_mesgs", "session_mesgs")
            )
            counts["retained_session_sports"] = len(messages.get("session_mesgs", []))
            return result
        finally:
            observed.append(decoder)

    metrics.advance("operation")
    failure = None
    with (
        patch.object(route_import._FitList, "__iter__", iterate),
        patch.object(route_import.BoundedXmlTarget, "start", start),
        patch.object(Decoder, "read", read),
        patch.object(route_import._RouteTarget, "__init__", init),
    ):
        try:
            result = route_import.parse_route_file("opaque", data)
        except ParserFailure as exc:
            failure, result = exc.code.value, None
    metrics.advance("verification")
    for target in targets:
        counts.update(
            max_depth=target.max_depth,
            max_element_text_bytes=target.max_element_text_bytes,
            retained_points=len(target.points),
            point_slots=target.point_slots,
            point_allocations=target.point_slots,
        )
    for decoder in observed:
        budget = getattr(decoder, "budget", None)
        if budget is not None:
            counts.update(
                point_slots=budget.points,
                point_allocations=budget.points,
                peak_sdk_state_slots=budget.peak,
                retained_session_sports=int(decoder.sport is not None),
            )
    return counts, {"points": len(result["points"])} if result else {}, failure


def health_case(case, size, metrics):
    from app.services import health_import
    from app.services.parser_limits import HealthBudget
    from parser_runner.contract import ParserFailure
    from tests.health_fixtures import health_input

    format, data = health_input(
        case, size * 16 * 1024**2 if case == "health_chunk_retention" else size
    )
    budgets = []

    class ObservedBudget(HealthBudget):
        def __init__(self):
            super().__init__()
            budgets.append(self)

    from app.services import parser_limits, zip_decode

    real_feed = parser_limits._XmlLexicalAdmission.feed
    real_decode = zip_decode._decode
    real_sniff = health_import._detect_prefix
    real_rows = health_import.iter_csv_rows
    observed = dict(
        joined_member_bytes=0, max_sniff_bytes=0, max_csv_row_bytes=0, max_xml_token_bytes=0
    )

    def feed(admission, raw, **kwargs):
        # Observe before every possible token reset, including tokens ending mid-feed.
        # The real persistent lexer still admits every byte; no source is retained here.
        if not raw:
            return real_feed(admission, raw, **kwargs)
        start = 0
        while start < len(raw):
            markers = [pos for marker in (b"<", b"&") if (pos := raw.find(marker, start + 1)) >= 0]
            end = min(markers) if markers else len(raw)
            real_feed(admission, raw[start:end], **kwargs)
            observed["max_xml_token_bytes"] = max(
                observed["max_xml_token_bytes"], admission.token_bytes
            )
            start = end

    def materialize(*args, **kwargs):
        result = real_decode(*args, **kwargs)
        observed["joined_member_bytes"] += len(result)
        return result

    def sniff(prefix):
        observed["max_sniff_bytes"] = max(observed["max_sniff_bytes"], len(prefix))
        return real_sniff(prefix)

    def rows(chunks):
        iterator = real_rows(chunks)
        for row in iterator:
            observed["max_csv_row_bytes"] = max(
                observed["max_csv_row_bytes"], iterator.gi_frame.f_locals["row_bytes"]
            )
            yield row

    metrics.advance("operation")
    failure = None
    result = None
    with (
        patch.object(health_import, "HealthBudget", ObservedBudget),
        patch.object(parser_limits._XmlLexicalAdmission, "feed", feed),
        patch.object(zip_decode, "_decode", materialize),
        patch.object(health_import, "_detect_prefix", sniff),
        patch.object(health_import, "iter_csv_rows", rows),
    ):
        try:
            result = health_import.parse_health(
                data,
                format=format,
                max_unpacked_bytes=1024**2 if case == "health_zip_expansion" else 100 * 1024**2,
            )
        except ParserFailure as exc:
            failure = exc.code.value
    metrics.advance("verification")
    budget = budgets[0]
    counts = dict(
        samples=len(result.samples) if result else 0,
        retained_rows=budget.retained_rows,
        pending_bp=budget.pending_bp,
        **observed,
    )
    payload = dict(
        parse_limit_reached=result.parse_limit_reached if result else False,
        has_tail_warning=any("Additional input" in e for e in result.errors) if result else False,
        value=result.samples[0].value if result and result.samples else None,
    )
    return counts, payload, failure


def candidate_voice_case(case, size, metrics):

    from app.services import extract, voice_intent
    from parser_runner import algorithms
    from parser_runner.contract import Operation, ParserFailure
    from tests.candidate_voice_fixtures import candidate_input, voice_input

    counts = dict(
        context_builds=0,
        date_searches=0,
        qualifier_searches=0,
        combined_candidates=0,
        optional_json_loads=0,
        optional_candidate_dataclasses=0,
        optional_merge_allocations=0,
        text_index_builds=0,
        source_line_full_scans=0,
        unsafe_numeric_conversions=0,
        loggable_actions=0,
        parsed_hypotheses=0,
    )
    result, failure = {}, None
    context = extract.SourceContextIndex.context
    dates = extract._find_datetime
    init = extract.SourceContextIndex.__init__

    def observed_context(index, start, end, day_first):
        if (start, end, day_first) not in index.cache:
            counts["context_builds"] += 1
            counts["qualifier_searches"] += 1
        return context(index, start, end, day_first)

    def observed_date(*args, **kwargs):
        counts["date_searches"] += 1
        return dates(*args, **kwargs)

    def observed_init(*args, **kwargs):
        counts["text_index_builds"] += 1
        return init(*args, **kwargs)

    if case.startswith("voice_"):
        hypotheses = (
            ("I didn't take my vitamin D", *("weight 82 kg" for _ in range(min(size - 1, 4))))
            if case == "voice_hypotheses"
            else (voice_input(case, size),)
        )
        payload = algorithms.voice_json(
            dict(
                hypotheses=hypotheses,
                supplements=[],
                members=[],
                custom_metrics=[],
                now={"iso": "2026-10-16T12:00:00+00:00", "zone": "Europe/London"},
                unit_system="metric",
                temperature_unit="C",
            )
        )
        parse = voice_intent.parse_actions

        def observed_parse(*args, **kwargs):
            counts["parsed_hypotheses"] += 1
            return parse(*args, **kwargs)

        import math

        from app.services import voice_time

        def observed_int(value):
            if isinstance(value, float) and not math.isfinite(value):
                counts["unsafe_numeric_conversions"] += 1
            if isinstance(value, str) and len(value) > 64:
                counts["unsafe_numeric_conversions"] += 1
            return int(value)

        def observed_round(value, *args):
            if not math.isfinite(value):
                counts["unsafe_numeric_conversions"] += 1
            return round(value, *args)

        metrics.advance("operation")
        with (
            patch.object(voice_intent, "parse_actions", observed_parse),
            patch.object(voice_intent, "int", observed_int, create=True),
            patch.object(voice_intent, "round", observed_round, create=True),
            patch.object(voice_time, "int", observed_int, create=True),
            patch.object(voice_time, "round", observed_round, create=True),
        ):
            _, actions = algorithms.voice_operation(payload, Operation.voice_parse)
        counts["loggable_actions"] = sum(a.kind != "unknown" for a in actions)
        result = dict(reason=actions[0].reason, negation_preserved=actions[0].reason == "negated")
    elif case == "extract_unclosed_html":
        text = "<" * size
        metrics.advance("operation")
        result = dict(preserved=extract._strip_html(text) == text)
    elif case == "extract_cda_depth":
        data = (
            b"<ClinicalDocument><section><text>"
            + b"<b>" * size
            + b"x"
            + b"</b>" * size
            + b"</text></section></ClinicalDocument>"
        )
        metrics.advance("operation")
        try:
            extract._extract_cda(data)
        except ParserFailure as exc:
            failure = exc.code.value
    else:
        text, payload, mode = candidate_input(case, size)
        loads = json.loads
        replace = algorithms._replace
        candidate = algorithms._candidate
        coerce = algorithms._coerce_optional
        find_line = algorithms._find_source_line

        def observed_candidate(*args, **kwargs):
            counts["optional_candidate_dataclasses"] += 1
            return candidate(*args, **kwargs)

        def observed_coerce(*args, **kwargs):
            result = coerce(*args, **kwargs)
            counts["optional_candidate_dataclasses"] += len(result.measurements) + len(result.labs)
            return result

        def observed_find_line(*args, **kwargs):
            counts["source_line_full_scans"] += 1
            return find_line(*args, **kwargs)

        def observed_loads(*args, **kwargs):
            counts["optional_json_loads"] += 1
            return loads(*args, **kwargs)

        def observed_replace(*args, **kwargs):
            counts["optional_merge_allocations"] += 1
            return replace(*args, **kwargs)

        metrics.advance("operation")
        with (
            patch.object(extract.SourceContextIndex, "context", observed_context),
            patch.object(extract, "_find_datetime", observed_date),
            patch.object(extract.SourceContextIndex, "__init__", observed_init),
            patch.object(json, "loads", observed_loads),
            patch.object(algorithms, "_replace", observed_replace),
            patch.object(algorithms, "_candidate", observed_candidate),
            patch.object(algorithms, "_coerce_optional", observed_coerce),
            patch.object(algorithms, "_find_source_line", observed_find_line),
        ):
            try:
                candidates = algorithms.candidate_operation(text, payload, mode=mode)
                counts["combined_candidates"] = len(candidates.measurements) + len(candidates.labs)
                if "second_reader" in case or "legacy" in case:
                    result = dict(
                        optional_discarded=(
                            not candidates.measurements
                            if mode == "second_read"
                            else all(c.source == "regex" for c in candidates.measurements)
                        ),
                        deterministic_preserved=(
                            mode == "second_read" or candidates.measurements[0].value == 82
                        ),
                    )
                if case == "extract_second_reader_absent_context":
                    result = dict(
                        absent_context_preserved=all(not c.context for c in candidates.measurements)
                    )
                if case == "extract_second_reader_context":
                    result = dict(
                        provenance_golden_matches=all(
                            c.context == f"heart rate {i}"
                            for i, c in enumerate(candidates.measurements)
                        )
                    )
            except ParserFailure as exc:
                failure = exc.code.value
    metrics.advance("verification")
    return counts, result, failure


def main():
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_CPU, (60, 60))
    from tests.bounded_algorithm_helpers import CASES

    case, size = sys.argv[1], int(sys.argv[2])
    if case not in CASES or not 0 < size <= 4 * 1024**2:
        raise ValueError("invalid_algorithm_case")
    metrics = WorkerMetrics()
    failure = None
    if case.startswith(("extract_", "voice_")):
        counts, result, failure = candidate_voice_case(case, size, metrics)
    elif case.startswith("health_"):
        counts, result, failure = health_case(case, size, metrics)
    elif case.startswith("route_"):
        counts, result, failure = route_case(case, size, metrics)
    elif case.startswith("audit_"):
        counts, result = audit_case(case, size, metrics)
    else:
        # Install the existing synthetic settings before importing any cached app settings.
        from tests import conftest

        counts, result = asyncio.run(malware_case(case, size, conftest, metrics))
    metrics.advance("complete")
    metrics.emit(failure_code=failure, counts=counts, result=result)


if __name__ == "__main__":
    main()
