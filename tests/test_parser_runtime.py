"""Runtime contract units plus opt-in actual host execution (never fake isolation)."""

import ast
import asyncio
import zipfile
from pathlib import Path
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case,size,code",
    [
        ("route_depth", 65, "input_limit_exceeded"),
        ("route_nested_points", 65, "input_limit_exceeded"),
        ("route_text", 1024**2 + 1, "input_limit_exceeded"),
        ("route_point_flood", 100_001, "input_limit_exceeded"),
        ("route_fit_record_flood", 100_001, "input_limit_exceeded"),
        ("route_fit_definition_flood", 100_001, "input_limit_exceeded"),
        ("route_fit_hr_array_flood", 1001, "input_limit_exceeded"),
        ("route_attribute", 1024**2 + 1, "input_limit_exceeded"),
        ("route_fit_nonrecord_flood", 100_001, None),
        ("route_fit_unknown_flood", 100_001, None),
        ("route_fit_session_flood", 100_001, None),
        ("route_fit_developer_lookup", 16000, None),
        ("route_utf16_attribute_le", 1024**2 + 1, "input_limit_exceeded"),
        ("route_utf16_attribute_be", 1024**2 + 1, "input_limit_exceeded"),
    ],
)
async def test_route_algorithm_runtime_limits_and_cleanup(
    parser_runtime, case, size, code, record_property
):
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.route_fixtures import route_input

    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(family_id=UUID(int=1), operation=Operation.route_import),
        (UploadPart(route_input(case, size), "application/octet-stream", "route"),),
    )
    assert result is None
    assert (failure.value if failure else None) == code
    _assert_route_runtime_bounds(metrics, record_property)


def _assert_route_runtime_bounds(metrics, record_property):
    for name in (
        "memory_peak",
        "cpu_usage_usec",
        "wall_seconds",
        "wire_bytes",
        "live_job_pids_after_cleanup",
    ):
        record_property(name, metrics[name])
    assert 0 < metrics["memory_peak"] <= 2 * 1024**3
    assert 0 < metrics["cpu_usage_usec"] <= 61_000_000
    assert 0 < metrics["wall_seconds"] <= 125
    assert 0 < metrics["wire_bytes"] <= 16 * 1024**2
    assert metrics["cleanup"]
    assert metrics["live_job_pids_after_cleanup"] == []


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case,size,count",
    [
        ("route_depth", 64, 1),
        ("route_text", 1024**2, 1),
        ("route_valid_point_flood", 100000, 100000),
    ],
)
async def test_route_algorithm_runtime_exact_limits(
    parser_runtime, case, size, count, record_property
):
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.route_fixtures import route_input

    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(family_id=UUID(int=1), operation=Operation.route_import),
        (UploadPart(route_input(case, size), "application/octet-stream", "route"),),
    )
    assert failure is None and len(result["points"]) == count
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize("kind", ["gpx", "tcx", "fit", "fit_hr", "fit_developer"])
async def test_route_algorithm_runtime_goldens(parser_runtime, kind, record_property):
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.route_fixtures import TCX_GOLDEN, fit_developer_golden, fit_golden
    from tests.test_workout_route import _GPX, _fixture

    data = {
        "gpx": _GPX,
        "tcx": TCX_GOLDEN,
        "fit_hr": fit_golden(),
        "fit_developer": fit_developer_golden(),
        "fit": _fixture("sample.fit"),
    }[kind]
    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(family_id=UUID(int=1), operation=Operation.route_import),
        (UploadPart(data, "application/octet-stream", "route"),),
    )
    assert failure is None
    assert result["activity_type"] == ("cycling" if kind == "tcx" else "running")
    assert (
        len(result["points"])
        == {"gpx": 3, "tcx": 1, "fit": 20, "fit_hr": 3, "fit_developer": 1}[kind]
    )
    if kind == "fit_hr":
        assert [p["hr"] for p in result["points"]] == [120, 123, 133]
    _assert_route_runtime_bounds(metrics, record_property)


def assert_preparation_bounds(report, record_property=None):
    if record_property is not None:
        for name in (
            "memory_peak",
            "cpu_usage_usec",
            "wall_seconds",
            "wire_output_bytes",
            "parent_peak_staged_bytes",
            "live_job_pids_after_cleanup",
        ):
            record_property(name, getattr(report, name))
        record_property("preparation_outcome", report.failure_code or "success")
    assert 0 < report.memory_peak <= 2 * 1024**3
    assert 0 < report.cpu_usage_usec <= 61_000_000
    assert 0 < report.wall_seconds <= 125
    assert 0 < report.wire_output_bytes <= 113 * 1024**2
    assert 0 <= report.parent_peak_staged_bytes <= 100 * 1024**2
    assert report.live_job_pids_after_cleanup == []


async def test_preparation_report_uses_host_samples_and_parent_allocation_peak(
    monkeypatch, tmp_path
):
    from tests import parser_runner_helpers

    harness = parser_runner_helpers.RuntimeHarness("unused", "unused", str(tmp_path / "lock"))
    assert hasattr(harness, "prepare_upload"), "the measured preparation harness is missing"
    from parser_runner.contract import Operation, PreparationResult, UploadPart

    parts = (
        UploadPart(b"Synthetic clinical report", "text/plain", "source.txt"),
        UploadPart(b"Another synthetic report", "text/plain", "second.txt"),
    )
    result = PreparationResult((), 0, 0)

    async def observed(image, header, sent, *, staging_observer):
        assert image == "unused" and sent is parts
        assert header.operation == Operation.upload_prepare
        assert header.family_id == UUID(int=1) and header.part_count == 2
        assert header.limits.max_files == 200
        assert header.limits.input_total_bytes == 100 * 1024**2
        for current in (3, 43, 0, 11):
            staging_observer(current)
        return (
            result,
            None,
            {
                "memory_peak": 123456,
                "cpu_usage_usec": 234567,
                "wall_seconds": 3.25,
                "wire_bytes": 4567,
                "cleanup": True,
                "live_job_pids_after_cleanup": [],
            },
        )

    monkeypatch.setattr(harness, "_run", observed)
    report = await harness.prepare_upload(parts)
    assert report.result is result and report.failure_code is None
    assert report.memory_peak == 123456 and report.cpu_usage_usec == 234567
    assert report.wall_seconds == 3.25 and report.wire_output_bytes == 4567
    assert report.parent_peak_staged_bytes == 43
    assert report.live_job_pids_after_cleanup == []


@pytest.mark.parametrize(
    "missing",
    [
        "memory_peak",
        "cpu_usage_usec",
        "wall_seconds",
        "wire_bytes",
        "cleanup",
        "live_job_pids_after_cleanup",
    ],
)
async def test_preparation_report_never_invents_missing_host_samples(
    monkeypatch, tmp_path, missing
):
    from tests.parser_runner_helpers import RuntimeHarness

    harness = RuntimeHarness("unused", "unused", str(tmp_path / "lock"))
    assert hasattr(harness, "prepare_upload"), "the measured preparation harness is missing"
    from parser_runner.contract import UploadPart

    async def incomplete(*args, **kwargs):
        measurements = {
            "memory_peak": 123456,
            "cpu_usage_usec": 234567,
            "wall_seconds": 3.25,
            "wire_bytes": 4567,
            "cleanup": True,
            "live_job_pids_after_cleanup": [],
        }
        del measurements[missing]
        return None, "invalid_archive", measurements

    monkeypatch.setattr(harness, "_run", incomplete)
    with pytest.raises(KeyError, match=missing):
        await harness.prepare_upload((UploadPart(b"x", "application/zip", "source.zip"),))


@pytest.mark.parametrize("current", [-1, True, 1.5])
async def test_preparation_report_refuses_invalid_parent_allocation_samples(
    monkeypatch, tmp_path, current
):
    from tests.parser_runner_helpers import RuntimeHarness

    harness = RuntimeHarness("unused", "unused", str(tmp_path / "lock"))
    assert hasattr(harness, "prepare_upload"), "the measured preparation harness is missing"
    from parser_runner.contract import UploadPart

    async def invalid(*args, staging_observer):
        staging_observer(current)
        raise AssertionError("invalid staging sample was accepted")

    monkeypatch.setattr(harness, "_run", invalid)
    with pytest.raises(ValueError, match="staging"):
        await harness.prepare_upload((UploadPart(b"x", "text/plain", "source.txt"),))


def test_runtime_cleanup_inspects_the_entire_cgroup_tree(tmp_path):
    from tests.parser_runner_helpers import RuntimeHarness

    (tmp_path / "cgroup.procs").write_text("17\n")
    descendant = tmp_path / "child" / "grandchild"
    descendant.mkdir(parents=True)
    (descendant / "cgroup.procs").write_text("29\n17\n")
    assert RuntimeHarness.cgroup_pids(tmp_path) == [17, 29]
    assert RuntimeHarness.cgroup_pids(tmp_path / "removed-job") == []


@pytest.mark.parametrize(
    "field,value",
    [
        ("memory_peak", 2 * 1024**3 + 1),
        ("cpu_usage_usec", 61_000_001),
        ("wall_seconds", 125.01),
        ("wire_output_bytes", 113 * 1024**2 + 1),
        ("parent_peak_staged_bytes", 100 * 1024**2 + 1),
        ("live_job_pids_after_cleanup", [17]),
        ("memory_peak", 0),
        ("cpu_usage_usec", 0),
        ("wall_seconds", 0),
        ("wire_output_bytes", 0),
        ("parent_peak_staged_bytes", -1),
    ],
)
def test_preparation_bounds_require_measured_resources_and_cleanup(field, value):
    from dataclasses import replace

    from tests.parser_runner_helpers import PreparationReport

    report = PreparationReport(None, "invalid_archive", 1, 1, 0.01, 1, 0, [])
    assert_preparation_bounds(report)
    with pytest.raises(AssertionError):
        assert_preparation_bounds(replace(report, **{field: value}))


async def test_protection_report_uses_the_same_authenticated_measured_operation(
    monkeypatch, tmp_path
):
    from parser_runner.contract import Operation, ProtectionResult, UploadPart
    from tests.parser_runner_helpers import RuntimeHarness

    harness = RuntimeHarness("unused", "unused", str(tmp_path / "lock"))
    part = UploadPart(b"%PDF synthetic", "application/pdf", "source.pdf")
    result = ProtectionResult("pdf", True)

    async def observed(image, header, sent, *, staging_observer):
        assert image == "unused" and sent == (part,)
        assert header.operation == Operation.protection_probe
        assert header.family_id == UUID(int=1) and header.part_count == 1
        staging_observer(0)
        return (
            result,
            None,
            {
                "memory_peak": 123456,
                "cpu_usage_usec": 234567,
                "wall_seconds": 3.25,
                "wire_bytes": 4567,
                "cleanup": True,
                "live_job_pids_after_cleanup": [],
            },
        )

    monkeypatch.setattr(harness, "_run", observed)
    report = await harness.protection_probe(part)
    assert report.result is result and report.failure_code is None
    assert report.parent_peak_staged_bytes == 0
    assert_preparation_bounds(report)


@pytest.mark.parser_runtime
@pytest.mark.parametrize("compression", [zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED])
@pytest.mark.parametrize("depth", [64, 256])
async def test_nested_zip_runtime_bounds(parser_runtime, compression, depth, record_property):
    from parser_runner.contract import UploadPart
    from tests.zip_fixtures import nested_zip_chain

    outer, inner = nested_zip_chain(depth=depth, compression=compression)
    report = await parser_runtime.prepare_upload(
        (UploadPart(outer, "application/zip", "outer.zip"),)
    )
    assert report.failure_code is None
    assert report.result is not None
    assert report.result.used_files == len(report.result.files) == 1
    assert report.result.files[0].data == inner
    assert report.result.used_bytes == len(inner)
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case", ["shared_local_offset", "partial_data_overlap", "central_directory_alias"]
)
async def test_overlapping_zip_runtime_bounds(parser_runtime, case, record_property):
    from parser_runner.contract import UploadPart
    from tests.zip_fixtures import overlapping_zip

    report = await parser_runtime.prepare_upload(
        (UploadPart(overlapping_zip(case), "application/zip", "outer.zip"),)
    )
    assert report.failure_code == "invalid_archive"
    assert report.result is None
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case,code",
    [
        ("forged_stored", "invalid_archive"),
        ("forged_deflate", "input_limit_exceeded"),
        ("bzip2", "invalid_archive"),
        ("lzma", "invalid_archive"),
        ("unknown_codec", "invalid_archive"),
        ("aes_bzip2", "invalid_archive"),
        ("aes_lzma", "invalid_archive"),
        ("crc_plain", "invalid_archive"),
        ("crc_aes", "invalid_archive"),
        ("crc_zipcrypto", "invalid_archive"),
        ("truncated", "invalid_archive"),
        ("directory_records", "input_limit_exceeded"),
        ("directory_metadata", "input_limit_exceeded"),
        ("directory_extra", "input_limit_exceeded"),
        ("zero_entries", "input_limit_exceeded"),
    ],
)
async def test_adversarial_preparation_runtime_bounds(parser_runtime, case, code, record_property):
    from parser_runner.contract import UploadPart
    from tests.zip_fixtures import adversarial_zip

    report = await parser_runtime.prepare_upload(
        (UploadPart(adversarial_zip(case), "application/zip", "outer.zip", "clinical-password"),)
    )
    assert report.failure_code == code and report.result is None
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize("over_limit", [False, True])
async def test_preparation_maximum_response_runtime_bounds(
    parser_runtime, over_limit, record_property
):
    from parser_runner.contract import UploadPart
    from tests.zip_fixtures import zip_bytes

    payload = b"x" * (25 * 1024**2)
    files = dict.fromkeys((f"clinical-{i}.txt" for i in range(4)), payload)
    if over_limit:
        files["overflow.txt"] = b"x"
    raw = zip_bytes(files, compression=zipfile.ZIP_DEFLATED)
    report = await parser_runtime.prepare_upload((UploadPart(raw, "application/zip", "outer.zip"),))
    if over_limit:
        assert report.failure_code == "input_limit_exceeded" and report.result is None
    else:
        assert report.failure_code is None and report.result is not None
        assert report.result.used_files == len(report.result.files) == 4
        assert report.result.used_bytes == 100 * 1024**2
        assert all(file.data == payload for file in report.result.files)
        assert report.parent_peak_staged_bytes == 100 * 1024**2
        assert report.wire_output_bytes > 100 * 1024**2
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
async def test_truncated_preparation_runtime_discards_staged_files(parser_runtime, record_property):
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.parser_runner_helpers import PreparationReport

    report = await parser_runtime._operation_report(
        JobHeader(family_id=UUID(int=1), operation=Operation.upload_prepare),
        (UploadPart(b'{"case":"truncated_preparation"}', "text/plain", "probe.txt"),),
        report_type=PreparationReport,
        image=parser_runtime.probe_image,
    )
    assert report.failure_code == "parser_unavailable" and report.result is None
    assert report.parent_peak_staged_bytes == 4
    assert_preparation_bounds(report, record_property)


OFFICE_FIXTURE_PADDING_NAME = "customXml/padding.bin"


def clinical_preparation_part(kind):
    import io
    from email.message import EmailMessage

    from parser_runner.contract import UploadPart
    from tests.test_record_explanation_documents import _pdf
    from tests.zip_fixtures import zip_bytes

    if kind == "pdf":
        return UploadPart(
            _pdf(["Synthetic clinical report", "Blood pressure 128/82 mmHg"]),
            "application/pdf",
            "source.pdf",
        )
    if kind == "email":
        msg = EmailMessage()
        msg["Date"] = "Fri, 16 Oct 2026 12:00:00 +0000"
        msg["Subject"] = "Synthetic clinical report"
        msg.set_content("Blood pressure 128/82 mmHg", cte="quoted-printable")
        msg.add_alternative("<p>Blood pressure 128/82 mmHg</p>", subtype="html")
        return UploadPart(msg.as_bytes(), "message/rfc822", "source.eml")
    if kind == "dicom":
        from tests.dicom_fixture import build_slice

        return UploadPart(build_slice(16, 16, 0, 1), "application/dicom", "slice.dcm")
    if kind in ("docx", "office_encrypted"):
        raw = zip_bytes(
            {
                "[Content_Types].xml": b'<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/><Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/></Types>',
                "_rels/.rels": b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/></Relationships>',
                "word/document.xml": b'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Synthetic clinical report</w:t></w:r></w:p></w:body></w:document>',
                # msoffcrypto-tool 6.0.0 cannot round-trip its own encrypt() output below
                # ~4 KiB (the encrypted stream lands in the OLE mini-stream): a correct
                # password then reads as password_incorrect. Real Office packages are larger.
                OFFICE_FIXTURE_PADDING_NAME: bytes(range(256)) * 16,
            }
        )
        if kind == "office_encrypted":
            import msoffcrypto

            output = io.BytesIO()
            msoffcrypto.OfficeFile(io.BytesIO(raw)).encrypt("clinical-password", output)
            raw = output.getvalue()
        return UploadPart(
            raw,
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            "source.docx",
        )
    if kind == "pdf_encrypted":
        from tests.test_document_password import _encrypted_pdf

        return UploadPart(_encrypted_pdf("clinical-password"), "application/pdf", "source.pdf")
    if kind in ("zip", "zip_encrypted", "zipcrypto_encrypted"):
        from tests.zip_fixtures import aes_zip, zipcrypto_zip

        if kind == "zipcrypto_encrypted":
            raw, _ = zipcrypto_zip()
        else:
            raw = (
                aes_zip()
                if kind == "zip_encrypted"
                else zip_bytes({"scan.txt": b"clinical result"})
            )
        return UploadPart(raw, "application/zip", "source.zip")
    assert kind == "plain"
    return UploadPart(
        b"Synthetic clinical report\nBlood pressure 128/82 mmHg", "text/plain", "source.txt"
    )


@pytest.mark.parser_runtime
@pytest.mark.parametrize("kind", ["pdf", "email", "plain", "docx", "dicom"])
async def test_valid_clinical_preparation_corpus(parser_runtime, kind, record_property):
    part = clinical_preparation_part(kind)
    report = await parser_runtime.prepare_upload((part,))
    assert report.failure_code is None and report.result is not None
    assert report.result.used_files == len(report.result.files) == 1
    assert report.result.used_bytes == len(part.data)
    assert report.result.files[0].part_index == 0
    assert report.result.files[0].filename is None
    assert report.result.files[0].data == part.data
    assert report.parent_peak_staged_bytes >= len(part.data)
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "kind,protected_kind,needs_password",
    [
        ("plain", None, False),
        ("pdf", None, False),
        ("docx", None, False),
        ("pdf_encrypted", "pdf", True),
        ("office_encrypted", "office", True),
        ("zip", "zip", False),
        ("zip_encrypted", "zip", True),
        ("zipcrypto_encrypted", "zip", True),
    ],
)
async def test_protection_runtime_corpus(
    parser_runtime, kind, protected_kind, needs_password, record_property
):
    report = await parser_runtime.protection_probe(clinical_preparation_part(kind))
    assert report.failure_code is None and report.result is not None
    assert report.result.kind == protected_kind
    assert report.result.needs_password is needs_password
    assert report.parent_peak_staged_bytes == 0
    assert_preparation_bounds(report, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "kind", ["pdf_encrypted", "office_encrypted", "zip_encrypted", "zipcrypto_encrypted"]
)
@pytest.mark.parametrize(
    "password",
    [None, "wrong-password", "clinical-password"],
    ids=["missing", "incorrect", "correct"],
)
async def test_protected_preparation_runtime_corpus(
    parser_runtime, kind, password, record_property
):
    import io
    from dataclasses import replace

    part = replace(clinical_preparation_part(kind), password=password)
    report = await parser_runtime.prepare_upload((part,))
    if password != "clinical-password":
        expected = (
            "password_required"
            if password is None
            else ("zip_password_invalid" if kind.startswith("zip") else "password_incorrect")
        )
        assert report.failure_code == expected and report.result is None
    else:
        assert report.failure_code is None and report.result is not None
        assert report.result.used_files == len(report.result.files) == 1
        data = report.result.files[0].data
        assert report.result.used_bytes == len(data)
        if kind == "pdf_encrypted":
            import pikepdf

            with pikepdf.open(io.BytesIO(data)) as pdf:
                assert not pdf.is_encrypted and len(pdf.pages) == 1
        elif kind == "office_encrypted":
            assert data == clinical_preparation_part("docx").data
        else:
            assert data == b"clinical result" * (50 if kind == "zipcrypto_encrypted" else 100)
    assert_preparation_bounds(report, record_property)


async def test_in_process_broker_task_cancel_is_a_dropped_connection_not_a_cancelled_test():
    import asyncio

    import httpx

    from tests.parser_runner_helpers import broker_on_own_task

    seen = {}

    async def cancelling_broker(scope, receive, send):
        # What expire_binding/cancel_binding do to `binding.task` at the wall deadline.
        seen["task"] = asyncio.current_task()
        asyncio.current_task().cancel()
        await asyncio.sleep(30)

    async def parked_broker(scope, receive, send):
        seen["parked"] = asyncio.current_task()
        try:
            await asyncio.sleep(30)
        finally:
            seen["cleaned"] = True

    caller = asyncio.current_task()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=broker_on_own_task(cancelling_broker)),
        base_url="http://runtime-test",
    ) as client:
        with pytest.raises(httpx.ReadError):
            await client.get("/")
    assert seen["task"] is not caller and caller.cancelling() == 0

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=broker_on_own_task(parked_broker)),
        base_url="http://runtime-test",
    ) as client:
        request = asyncio.ensure_future(client.get("/"))
        await asyncio.sleep(0.1)
        request.cancel()
        with pytest.raises(asyncio.CancelledError):
            await request
    assert seen["cleaned"] and seen["parked"].done()


def test_office_encrypted_fixture_round_trips_in_process():
    """The encrypted-Office corpus fixture must decrypt with its own password.

    Needs no container: it pins the fixture (>= 4 KiB, see OFFICE_FIXTURE_PADDING_NAME) so a
    shrunk fixture fails here, not as a misleading ``password_incorrect`` in the runtime lane.
    """
    from app.services.decrypt import decrypt_file

    plain = clinical_preparation_part("docx").data
    encrypted = clinical_preparation_part("office_encrypted")
    assert len(plain) >= 4096 and encrypted.data != plain
    assert (
        decrypt_file(encrypted.data, "clinical-password", "office", max_output_bytes=1 << 20)
        == plain
    )


def test_cgroup_measurement_survives_container_teardown_race(tmp_path, monkeypatch):
    """Sampling a cgroup the engine is removing (ENOENT/ENODEV) keeps the last sample.

    The watcher samples every 100 ms; a job that exits quickly used to fail as
    parser_unavailable when a sample landed between its last process and the rmdir.
    """
    import errno

    from parser_runner.runtime import ContainerRuntime, JobState

    group = tmp_path / "job"
    group.mkdir()
    for name, text in {
        "cpu.stat": "usage_usec 7\nuser_usec 5\n",
        "memory.peak": "11\n",
        "memory.max": "2147483648\n",
        "pids.max": "32\n",
    }.items():
        (group / name).write_text(text)
    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    state = JobState(cgroup_path=group)
    runtime._measure(state)
    assert state.measurements == {
        "cpu_usage_usec": 7,
        "memory_peak": 11,
        "memory_max": 2147483648,
        "pids_max": 32,
    }

    real_read_text = Path.read_text
    failure = {"errno": errno.ENODEV}

    def racing_read_text(self, *args, **kwargs):
        if self.name == "memory.peak":
            raise OSError(failure["errno"], "cgroup is being removed")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", racing_read_text)
    (group / "cpu.stat").write_text("usage_usec 99\n")
    for code in (errno.ENODEV, errno.ENOENT):
        failure["errno"] = code
        runtime._measure(state)
        assert state.measurements["cpu_usage_usec"] == 7  # partial sample is not merged
    failure["errno"] = errno.EACCES
    with pytest.raises(PermissionError):
        runtime._measure(state)


def test_the_harness_runtime_samples_survive_the_same_teardown_race(tmp_path, monkeypatch):
    """PostgreSQL lane: the harness subclass reads pids.current / memory.events after
    exists(); a job that finished let the engine remove the cgroup in between, and the
    FileNotFoundError reached execute()'s catch-all as parser_unavailable (runtime.py:446)."""
    import errno

    from parser_runner.runtime import JobState
    from tests.parser_runner_helpers import measured_runtime_class

    group = tmp_path / "job"
    group.mkdir()
    for name, text in {
        "cpu.stat": "usage_usec 7\n",
        "memory.peak": "11\n",
        "memory.max": "2147483648\n",
        "pids.max": "32\n",
        "pids.current": "3\n",
        "memory.events": "low 0\noom_kill 0\n",
    }.items():
        (group / name).write_text(text)
    runtime = measured_runtime_class()(
        "sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock")
    )
    state = JobState(cgroup_path=group)
    runtime._measure(state)
    assert state.measurements["pids_peak"] == 3 and state.measurements["oom_kill"] == 0

    real_read_text = Path.read_text
    failing = {"name": "pids.current", "errno": errno.ENOENT}

    def racing_read_text(self, *args, **kwargs):
        if self.name == failing["name"]:
            raise OSError(failing["errno"], "cgroup is being removed")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", racing_read_text)
    (group / "pids.current").write_text("9\n")
    for name in ("pids.current", "memory.events"):
        for code in (errno.ENOENT, errno.ENODEV):
            failing.update(name=name, errno=code)
            runtime._measure(state)
            assert state.measurements["pids_peak"] == 3  # the last complete sample stands
    # Any other read error is still a failure.
    failing.update(name="pids.current", errno=errno.EACCES)
    with pytest.raises(PermissionError):
        runtime._measure(state)


def test_cleanup_reads_a_removed_cgroup_as_empty_and_other_errors_as_failure(tmp_path, monkeypatch):
    """Cleanup's populated check races the engine's rmdir the same way."""
    import errno

    from parser_runner.runtime import _cgroup_populated

    group = tmp_path / "job"
    group.mkdir()
    (group / "cgroup.events").write_text("populated 1\nfrozen 0\n")
    assert _cgroup_populated(group) is True
    (group / "cgroup.events").write_text("populated 0\nfrozen 0\n")
    assert _cgroup_populated(group) is False
    (group / "cgroup.events").unlink()
    assert _cgroup_populated(group) is False  # removed between exists() and the read

    def failing_read_text(self, *args, **kwargs):
        raise OSError(failure, "cgroup read")

    monkeypatch.setattr(Path, "read_text", failing_read_text)
    failure = errno.ENODEV
    assert _cgroup_populated(group) is False
    failure = errno.EACCES
    with pytest.raises(PermissionError):
        _cgroup_populated(group)


def test_runtime_refuses_mutable_image():
    from parser_runner.contract import ParserFailure
    from parser_runner.runtime import ContainerRuntime

    for image in ("latest", "parser:reviewed", "", "sha256:bad"):
        with pytest.raises(ParserFailure, match="parser_unavailable"):
            ContainerRuntime(image)


def test_runtime_launch_is_fixed_and_has_one_writable_budget(tmp_path):
    from parser_runner.runtime import ContainerRuntime

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    argv = runtime.create_arguments(UUID(int=1))
    assert "--network=none" in argv and "--user=10001:10001" in argv
    assert "--read-only" in argv and "--memory=2g" in argv and "--memory-swap=2g" in argv
    assert "--pids-limit=32" in argv and "--cpus=1" in argv
    assert "--cap-drop=ALL" in argv and "--security-opt=no-new-privileges" in argv
    assert "--ipc=none" in argv
    assert sum(a.startswith("--tmpfs") for a in argv) == 1
    assert "--tmpfs=/tmp:rw,noexec,nosuid,nodev,size=268435456,mode=1777" in argv
    assert not any(a in ("-v", "--volume", "--mount", "--privileged") for a in argv)
    assert str(UUID(int=1)) in " ".join(argv)


@pytest.mark.security_foundation
def test_child_transitive_imports_are_pure():
    # Follow application imports rather than trusting only the top-level worker.
    todo = [
        "app.services.sandbox_worker",
        "app.services.extract",
        "app.services.voice_intent",
        "app.services.voice_time",
        "app.services.supplement_classify",
        "parser_runner.contract",
        "app.services.route_import",
        "app.services.health_import",
        "app.services.import_issues",
        "app.services.zip_decode",
        "app.services.parser_limits",
        "parser_runner.algorithms",
        "parser_runner.clinical_types",
    ]
    seen = set()
    while todo:
        name = todo.pop()
        if name in seen:
            continue
        seen.add(name)
        path = ROOT / (name.replace(".", "/") + ".py")
        if not path.is_file():
            path = ROOT / name.replace(".", "/") / "__init__.py"
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            imported = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module]
                if isinstance(node, ast.ImportFrom) and node.module
                else []
            )
            for child in imported:
                assert not child.startswith(
                    (
                        "app.config",
                        "app.db",
                        "app.security",
                        "app.models",
                        "app.schemas",
                        "app.services.sandbox.",
                        "app.services.parser_client",
                    )
                ), child
                assert child != "app.services.sandbox"
                if child.startswith(("app.", "parser_runner.")):
                    if child == "app.services":
                        todo.extend("app.services." + alias.name for alias in node.names)
                    else:
                        todo.append(child)


def test_parent_protection_precedes_settings_import():
    import subprocess
    import sys

    code = "import app,sys; from app.process_guard import assert_parent_protected; assert_parent_protected(); assert 'app.config' not in sys.modules"
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, check=False)  # noqa: S603 -- fixed clean-interpreter probe
    assert result.returncode == 0, result.stderr


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
async def test_real_runtime_text_and_coverage(parser_runtime):
    from parser_runner.contract import JobHeader, UploadPart

    result = await parser_runtime.extract(
        JobHeader(family_id=UUID(int=1)),
        (UploadPart(b"Exact synthetic clinical report", "text/plain", "source.txt"),),
    )
    assert result.text == "Exact synthetic clinical report"
    assert result.coverage.completeness == "complete"
    assert not await parser_runtime.live_jobs()


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case",
    [
        "secret_boundary",
        "fork_tree",
        "cpu_tree",
        "memory",
        "temp_files",
        "stdout_flood",
        "truncated_result",
        "stderr_flood",
        "held_pipe",
        "read_only",
    ],
)
async def test_actual_runtime_bounds(parser_runtime, case):
    report = await parser_runtime.probe(case)
    assert report["cleanup"]
    assert report["memory_max"] == 2 * 1024**3
    assert report["pids_max"] == 32
    assert report["cpu_usage_usec"] <= 61000000
    assert report["memory_peak"] <= 2 * 1024**3
    assert report["wall_seconds"] <= 125
    assert report.get("wire_bytes", 0) <= 16 * 1024**2


@pytest.mark.parametrize(
    "case",
    ["memory", "temp_files", "fork_tree", "cpu_tree", "stdout_flood", "stderr_flood", "held_pipe"],
)
async def test_resource_probe_rejects_unrelated_failure(monkeypatch, case, tmp_path):
    from parser_runner.contract import ParserCode
    from tests.parser_runner_helpers import RuntimeHarness

    harness = RuntimeHarness("unused", "unused", str(tmp_path / "lock"))

    async def unrelated(*args):
        return (
            None,
            ParserCode.parser_unavailable,
            {"wall_seconds": 0, "memory_peak": 2 * 1024**3},
        )

    async def no_jobs():
        return []

    monkeypatch.setattr(harness, "_run", unrelated)
    monkeypatch.setattr(harness, "live_jobs", no_jobs)
    with pytest.raises(AssertionError):
        await harness.probe(case)


@pytest.mark.parametrize("cause", ["oom", "wall_timeout"])
async def test_temp_probe_rejects_other_resource_limits(monkeypatch, tmp_path, cause):
    from parser_runner.contract import ParserCode
    from tests.parser_runner_helpers import RuntimeHarness

    harness = RuntimeHarness("unused", "unused", str(tmp_path / "lock"))

    async def wrong_limit(*args):
        return (
            None,
            ParserCode.parser_unavailable,
            {
                "oom_kill": int(cause == "oom"),
                "memory_peak": 2 * 1024**3,
                "wall_seconds": 120 if cause == "wall_timeout" else 1,
            },
        )

    async def no_jobs():
        return []

    monkeypatch.setattr(harness, "_run", wrong_limit)
    monkeypatch.setattr(harness, "live_jobs", no_jobs)
    with pytest.raises(AssertionError):
        await harness.probe("temp_files")


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case",
    ["memory", "temp_files", "fork_tree", "cpu_tree", "stdout_flood", "stderr_flood", "held_pipe"],
)
async def test_actual_resource_probe_requires_its_bound(parser_runtime, case):
    # Same finite adversary, with its relevant bound raised/removed in a
    # test-only engine launch. The positive evidence checker must reject it.
    result, failure, report = await parser_runtime.probe(case, remove_bound=True)
    assert failure is None
    if case == "stdout_flood":
        assert report["wire_bytes"] == 257 * 65536
    elif case == "held_pipe":
        assert report["wall_seconds"] >= 121
    else:
        import json

        child = json.loads(result.text)
        if case == "memory":
            assert child["allocated"] == 65 * 32 * 1024**2
            assert child["address_space_limit"] == 3 * 1024**3
            assert "memory_error" not in child
        elif case == "temp_files":
            assert child["written"] == 257 * 1024**2
            assert child["capacity"] == 512 * 1024**2 and "errno" not in child
        elif case == "fork_tree":
            assert child["forked"] == 40 and "errno" not in child
        elif case == "stderr_flood":
            assert child["stderr_written"] == report["stderr_bytes"] == 131072
        else:
            assert child["cpu_complete"] is True
    with pytest.raises(AssertionError):
        parser_runtime.assert_probe_bound(case, result, failure, report)


@pytest.mark.parser_runtime
async def test_restart_recovers_labelled_job_mapping(parser_runtime):
    await parser_runtime.restart_case()


@pytest.mark.parser_runtime
async def test_cancel_uses_reserved_job_identity(parser_runtime):
    await parser_runtime.targeted_cancel_case()


@pytest.mark.parser_runtime
@pytest.mark.parametrize("kind", ["pdf", "email", "plain", "scan"])
async def test_valid_clinical_extraction_corpus(parser_runtime, kind):
    import io
    from email.message import EmailMessage

    from parser_runner.contract import JobHeader, UploadPart
    from tests.test_record_explanation_documents import _pdf

    if kind == "pdf":
        data, mime = (
            _pdf(["Synthetic clinical report", "Blood pressure 128/82 mmHg"]),
            "application/pdf",
        )
    elif kind == "email":
        msg = EmailMessage()
        msg["Date"] = "Fri, 16 Oct 2026 12:00:00 +0000"
        msg["Subject"] = "Synthetic clinical report"
        msg.set_content("Blood pressure 128/82 mmHg", cte="quoted-printable")
        msg.add_alternative("<p>Blood pressure 128/82 mmHg</p>", subtype="html")
        data, mime = msg.as_bytes(), "message/rfc822"
    elif kind == "scan":
        from PIL import Image, ImageDraw, ImageFont

        image = Image.new("RGB", (1000, 400), "white")
        draw = ImageDraw.Draw(image)
        draw.text(
            (40, 40),
            "Synthetic clinical report\nBlood pressure 128/82 mmHg",
            fill="black",
            font=ImageFont.load_default(size=32),
        )
        buf = io.BytesIO()
        image.save(buf, format="PDF")
        data, mime = buf.getvalue(), "application/pdf"
    else:
        data, mime = b"Synthetic clinical report\nBlood pressure 128/82 mmHg", "text/plain"
    result = await parser_runtime.extract(
        JobHeader(family_id=UUID(int=1), want_pages=kind == "scan"),
        (UploadPart(data, mime, "source"),),
    )
    assert "clinical" in result.text.lower()
    if kind == "pdf":
        assert result.coverage.pages_total == result.coverage.pages_read == 2
    if kind == "scan":
        assert result.coverage.method == "ocr"
        assert result.pages and result.pages[0].startswith(b"\x89PNG\r\n\x1a\n")
    assert not await parser_runtime.live_jobs()


@pytest.mark.parametrize("required", [False, True])
def test_missing_daemon_skips_nested_zip_unless_runtime_is_required(tmp_path, required):
    import os
    import subprocess
    import sys

    plugin = tmp_path / "absent_parser_daemon.py"
    plugin.write_text(
        "from tests import parser_runtime_support as runtime\n"
        "runtime.prerequisite = lambda: 'requires local dedicated Docker daemon'\n"
    )
    result = subprocess.run(  # noqa: S603 -- fixed real runtime nodes with a missing-daemon probe
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-p",
            plugin.stem,
            "-W",
            "ignore",
            "tests/test_parser_runtime.py::test_nested_zip_runtime_bounds",
            *(["--require-parser-runtime"] if required else []),
        ],
        cwd=ROOT,
        env={**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), str(tmp_path)])},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    output = result.stdout + result.stderr
    if required:
        assert result.returncode == 4, output
        assert "ERROR: requires local dedicated Docker daemon" in output
    else:
        assert result.returncode == 0, output
        assert "4 skipped" in output
        assert "ERROR" not in output and "FAILED" not in output


@pytest.mark.parametrize(
    "body",
    [
        "def test_plain(): pass",
        "@pytest.mark.parser_runtime\n"
        '@pytest.mark.skip(reason="synthetic")\ndef test_runtime(): pass',
    ],
)
def test_required_runtime_guard_rejects_zero_or_skipped_cases(tmp_path, body):
    import os
    import subprocess
    import sys

    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers =\n parser_runtime: actual runtime\n")
    (tmp_path / "conftest.py").write_text(
        "from tests import parser_runtime_support as r\nr.prerequisite=lambda:None\npytest_addoption=r.addoption\npytest_configure=r.configure\npytest_collection_finish=r.collection_finish\npytest_runtest_logreport=r.logreport\ndef pytest_sessionfinish(session,exitstatus): r.sessionfinish(session)\n"
    )
    (tmp_path / "test_case.py").write_text("import pytest\n" + body)
    result = subprocess.run(  # noqa: S603 -- fixed synthetic pytest guard harness
        [
            sys.executable,
            "-m",
            "pytest",
            "-p",
            "no:cacheprovider",
            "-c",
            str(tmp_path / "pytest.ini"),
            str(tmp_path),
            "--require-parser-runtime",
        ],
        env={**os.environ, "PYTHONPATH": str(ROOT)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )  # noqa: S603 -- synthetic guard harness
    assert result.returncode != 0


@pytest.mark.parametrize(
    "field,value",
    [
        ("NetworkMode", "host"),
        ("ReadonlyRootfs", False),
        ("Binds", ["/secret:/secret"]),
        ("IpcMode", "private"),
        ("MemorySwap", 4 * 1024**3),
    ],
)
def test_runtime_verifies_actual_engine_configuration(field, value):
    from parser_runner.contract import ParserFailure
    from parser_runner.runtime import ContainerRuntime

    row = {
        "Config": {"User": "10001:10001", "Env": []},
        "Mounts": [],
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "Binds": None,
            "VolumesFrom": None,
            "CapDrop": ["ALL"],
            "SecurityOpt": ["no-new-privileges"],
            "Memory": 2 * 1024**3,
            "MemorySwap": 2 * 1024**3,
            "PidsLimit": 32,
            "NanoCpus": 1000000000,
            "IpcMode": "none",
            "Tmpfs": {"/tmp": "rw,noexec,nosuid,nodev,size=268435456,mode=1777"},  # noqa: S108 -- inspected private mount
        },
    }
    row["HostConfig"][field] = value
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        ContainerRuntime.verify_inspection(row)


async def test_cpu_watchdog_kills_the_tree_even_when_stdout_already_closed(monkeypatch, tmp_path):
    from parser_runner.contract import ParserFailure
    from parser_runner.runtime import ContainerRuntime, JobState

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    state = JobState(container_id="b" * 64, measurements={"cpu_usage_usec": 60000000})
    commands = []
    monkeypatch.setattr(runtime, "_measure", lambda state: None)

    async def command(*args):
        commands.append(args)
        return b""

    monkeypatch.setattr(runtime, "_command", command)
    with pytest.raises(ParserFailure):
        await runtime._watch(state)
    assert commands == [("kill", "--signal=KILL", "b" * 64)]


@pytest.mark.parametrize("still_running", [False, True])
async def test_cancel_reads_a_refused_kill_of_an_exited_job_as_stopped(
    monkeypatch, tmp_path, still_running
):
    """PostgreSQL lane: stdout_flood exited between inspect and kill, and the refused
    kill replaced input_limit_exceeded with parser_unavailable."""
    from parser_runner.contract import ParserCode, ParserFailure
    from parser_runner.runtime import ContainerRuntime, JobState

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    runtime.ready = True
    ident = UUID(int=7002)
    runtime.jobs[ident] = JobState(used=True, container_id="b" * 64, cgroup_path=tmp_path)
    rows = [{"State": {"Running": True, "Status": "running", "Pid": 1}}]
    rows.append(
        {"State": {"Running": still_running, "Status": "running" if still_running else "exited"}}
    )
    commands = []

    async def inspect(container_id):
        return rows.pop(0)

    async def command(*args):
        commands.append(args[0])
        if args[0] == "kill":
            raise ParserFailure(ParserCode.parser_unavailable)
        return b""

    monkeypatch.setattr(runtime, "_inspect", inspect)
    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "_measure", lambda state: None)
    if still_running:
        with pytest.raises(ParserFailure, match="parser_unavailable"):
            await runtime.cancel(ident)
        assert not runtime.ready and not runtime.jobs[ident].cleanup_confirmed
        assert commands == ["kill"]
    else:
        await runtime.cancel(ident)
        assert runtime.jobs[ident].cleanup_confirmed and runtime.ready
        assert commands == ["kill", "wait", "rm"]


async def test_a_cancelled_job_still_records_its_wall_time(monkeypatch, tmp_path):
    """PostgreSQL lane, held_pipe: a cancellation that arrives again during cleanup
    skipped the wall_seconds measurement."""
    from parser_runner.contract import JobHeader, UploadPart
    from parser_runner.runtime import ContainerRuntime

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    runtime.ready = True
    ident = UUID(int=7003)
    created, in_cleanup, release = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def command(*args):
        if args[0] == "create":
            created.set()
            await asyncio.sleep(0.05)
            return b"c" * 64
        return b""

    async def inspect(container_id):
        in_cleanup.set()
        await release.wait()
        return {"State": {"Running": False, "Status": "created"}}

    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "_inspect", inspect)

    async def consume():
        async for _ in runtime.execute(
            JobHeader(family_id=UUID(int=1)),
            (UploadPart(b"Synthetic", "text/plain", "source.txt"),),
            job_id=ident,
        ):
            pass

    task = asyncio.create_task(consume())
    await created.wait()
    task.cancel()
    await in_cleanup.wait()
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert runtime.jobs[ident].cleanup_confirmed
    assert runtime.jobs[ident].measurements["wall_seconds"] > 0


async def test_a_direct_cancel_of_a_started_job_records_its_wall_time(monkeypatch, tmp_path):
    """PostgreSQL lane, held_pipe: the broker deadline cancels the job directly while
    execute() is still suspended, so its finally has not run when cleanup is read."""
    import time

    from parser_runner.runtime import ContainerRuntime, JobState

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    ident = UUID(int=7004)
    runtime.jobs[ident] = JobState(used=True, container_id="b" * 64, started=time.monotonic() - 2)

    async def inspect(container_id):
        return {"State": {"Running": False, "Status": "exited"}}

    async def command(*args):
        return b""

    monkeypatch.setattr(runtime, "_inspect", inspect)
    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "_measure", lambda state: None)
    await runtime.cancel(ident)
    assert runtime.jobs[ident].cleanup_confirmed
    assert runtime.jobs[ident].measurements["wall_seconds"] >= 2


async def test_unused_reservation_cancellation_has_bounded_tombstones(tmp_path):
    from parser_runner.runtime import ContainerRuntime, JobState

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    active = UUID(int=999999)
    runtime.jobs[active] = JobState(used=True, container_id="b" * 64)
    for index in range(1, 5001):
        await runtime.cancel(UUID(int=index))
    assert active in runtime.jobs and not runtime.jobs[active].cleanup_confirmed
    assert len(runtime.jobs) <= 1024


async def test_ambiguous_engine_create_failure_keeps_admission_closed(monkeypatch, tmp_path):
    from parser_runner.contract import JobHeader, ParserFailure, UploadPart
    from parser_runner.runtime import ContainerRuntime

    runtime = ContainerRuntime("sha256:" + "a" * 64, lock_path=str(tmp_path / "controller.lock"))
    runtime.ready = True
    ident = UUID(int=7001)

    async def lost_acknowledgement(*args):
        assert args[0] == "create"
        raise TimeoutError

    monkeypatch.setattr(runtime, "_command", lost_acknowledgement)
    with pytest.raises(ParserFailure, match="parser_unavailable"):
        async for _ in runtime.execute(
            JobHeader(family_id=UUID(int=1)),
            (UploadPart(b"Synthetic", "text/plain", "source.txt"),),
            job_id=ident,
        ):
            pytest.fail("unknown creation produced output")
    assert not runtime.ready
    assert not runtime.jobs[ident].cleanup_confirmed


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case,size,code",
    [
        ("health_columns", 257, "input_limit_exceeded"),
        ("health_cell", 65537, "input_limit_exceeded"),
        ("health_row", 1048577, "input_limit_exceeded"),
        ("health_json_depth", 65, "input_limit_exceeded"),
        ("health_xml_depth", 65, "input_limit_exceeded"),
        ("health_xml_text", 1048577, "input_limit_exceeded"),
        ("health_zip_codec", 1, "invalid_archive"),
        ("health_zip_expansion", 1024**2 + 1, "input_limit_exceeded"),
    ],
)
async def test_health_algorithm_runtime_limits_and_cleanup(
    parser_runtime, case, size, code, record_property
):
    from parser_runner.contract import JobHeader, JobLimits, Operation, UploadPart
    from tests.health_fixtures import health_input

    format, data = health_input(case, size)
    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(
            family_id=UUID(int=1),
            operation=Operation.health_import,
            algorithm_options={"format": format},
            limits=JobLimits(output_total_bytes=1024**2),
        ),
        (UploadPart(data, "application/octet-stream", "health"),),
    )
    assert result is None and failure.value == code
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case",
    [
        "health_csv",
        "health_apple_mixed",
        "health_fitbit_steps",
        "health_fitbit_mixed",
        "health_apple_bp",
        "health_google_fit",
        "health_libreview",
        "health_dexcom",
        "health_fitbit",
        "health_garmin",
        "health_unmatched_bp",
    ],
)
async def test_health_algorithm_runtime_sample_ceiling(parser_runtime, case, record_property):
    from tests.health_fixtures import health_sample_ceiling_job

    header, parts = health_sample_ceiling_job(case)
    result, failure, metrics = await parser_runtime.algorithm(header, parts)
    assert failure is None and len(result.samples) <= 20_000
    assert (
        result.parse_limit_reached
        and "Additional input was not counted; split the file to import the rest." in result.errors
    )
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize("zipped", [False, True])
async def test_health_algorithm_runtime_apple_doctype(parser_runtime, zipped, record_property):
    from app.services.parser_algorithms import health_header
    from parser_runner.contract import UploadPart
    from tests.test_health_import import APPLE_XML_WITH_DOCTYPE
    from tests.zip_fixtures import zip_bytes

    data = zip_bytes({"export.xml": APPLE_XML_WITH_DOCTYPE}) if zipped else APPLE_XML_WITH_DOCTYPE
    result, failure, metrics = await parser_runtime.algorithm(
        health_header(UUID(int=1), None),
        (UploadPart(data, "application/octet-stream", "health"),),
    )
    assert failure is None and result.guess.format == "apple_health"
    assert not result.errors and len(result.samples) == 5
    assert result.samples[0].value == 81.2
    assert (result.samples[-1].value, result.samples[-1].value2) == (122, 79)
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "path,form,status",
    [
        ("/measurements/import/preview", "format", 201),
        ("/measurements/import", "fmt", 201),
    ],
)
async def test_health_issues_from_real_image_reach_both_routes(
    parser_runtime,
    client,
    monkeypatch,
    path,
    form,
    status,
    record_property,
):
    import httpx

    from app.services import parser_client
    from parser_runner.main import create_app
    from parser_runner.runtime import ContainerRuntime
    from tests.import_issue_fixtures import ROW_8_CSV
    from tests.test_import_issue_flow import ROW_8_ISSUE, _ctx, _upload

    token, unit, member = await _ctx(client, "s08-real-image@example.com")
    runtime = ContainerRuntime(parser_runtime.image, lock_path=parser_runtime.lock_path)
    broker = create_app(runtime=runtime, token="t" * 32)
    parser = parser_client.ParserClient(
        "http://runtime-test", "t" * 32, transport=httpx.ASGITransport(app=broker)
    )
    monkeypatch.setattr(parser_client, "get_parser_client", lambda: parser)
    async with broker.router.lifespan_context(broker):
        response = await _upload(client, token, unit, member, ROW_8_CSV, path, form)
    assert response.status_code == status, response.text
    body = response.json()
    assert body["issues"] == [ROW_8_ISSUE]
    assert body["errors"] == [ROW_8_ISSUE["message"]]
    assert body["skipped"] == 1
    if form == "format":
        assert (body["rows"], body["staged"]) == (6, 6)
    else:
        assert body["created"] == 6
    states = [state for state in runtime.jobs.values() if state.used]
    assert len(states) == 1
    state = states[0]
    assert state.cleanup_confirmed and state.cgroup_path is not None
    state.measurements["live_job_pids_after_cleanup"] = parser_runtime.cgroup_pids(
        state.cgroup_path
    )
    _assert_route_runtime_bounds(state.measurements, record_property)
    assert not await parser_runtime.live_jobs()


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
async def test_health_issue_cap_from_real_image(parser_runtime, record_property):
    from app.services.parser_algorithms import health_header
    from app.services.parser_limits import STOP_WARNING, TAIL_WARNING
    from parser_runner.contract import UploadPart

    data = b"metric,value,unit,date\n" + b"weight,abc,kg,2026-10-16\n" * 40
    data += b"weight,70,kg,2026-10-16\n" * 20_000
    result, failure, metrics = await parser_runtime.algorithm(
        health_header(UUID(int=1), "csv"),
        (UploadPart(data, "text/csv", "health"),),
    )
    assert failure is None
    assert len(result.issues) == 25 and len(result.samples) == 19_960
    assert result.issues[0].row == 2 and result.issues[-1].row == 26
    assert len(result.errors) == 42 and result.errors[:2] == (STOP_WARNING, TAIL_WARNING)
    assert result.parse_limit_reached
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "format", ["csv", "apple_health", "google_fit", "libreview", "dexcom", "fitbit", "garmin"]
)
async def test_health_algorithm_runtime_goldens(parser_runtime, format, record_property):
    from dataclasses import asdict

    from app.services.health_import import parse_health
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.test_health_import import (
        APPLE_XML,
        DEXCOM_CSV,
        GARMIN_WEIGHT_CSV,
        GFIT_CSV,
        LIBRE_CSV,
    )

    data = {
        "csv": b"metric,value,date\nweight,80,2026-10-16\n",
        "apple_health": APPLE_XML,
        "google_fit": GFIT_CSV,
        "libreview": LIBRE_CSV,
        "dexcom": DEXCOM_CSV,
        "garmin": GARMIN_WEIGHT_CSV,
        "fitbit": b'[{"weight":80,"bmi":25,"date":"03/01/24"}]',
    }[format]
    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(
            family_id=UUID(int=1),
            operation=Operation.health_import,
            algorithm_options={"format": format},
        ),
        (UploadPart(data, "application/octet-stream", "health"),),
    )
    assert failure is None and asdict(result) == asdict(parse_health(data, format=format))
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
async def test_health_algorithm_runtime_streamed_member(parser_runtime, record_property):
    from parser_runner.contract import JobHeader, Operation, UploadPart
    from tests.health_fixtures import health_input

    format, data = health_input("health_chunk_retention", 32 * 1024**2)
    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(
            family_id=UUID(int=1),
            operation=Operation.health_import,
            algorithm_options={"format": format},
        ),
        (UploadPart(data, "application/octet-stream", "health"),),
    )
    assert failure is None and len(result.samples) == 1 and result.samples[0].value == 80
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "case,size,code",
    [
        ("extract_repeated_line", 2000, None),
        ("extract_numeric_line", 64000, None),
        ("extract_respiratory_suffix", 4000, None),
        ("extract_many_lines", 4 * 1024**2, None),
        ("extract_candidate_flood", 2001, "input_limit_exceeded"),
        ("extract_merge_flood", 2000, "input_limit_exceeded"),
        ("extract_second_reader_rows", 2001, None),
        ("extract_second_reader_bytes", 2001, None),
        ("extract_legacy_rows", 2001, None),
        ("extract_legacy_bytes", 2001, None),
        ("extract_second_reader_context", 2000, None),
        ("extract_second_reader_absent_context", 4 * 1024**2, None),
    ],
)
async def test_candidate_algorithm_runtime(parser_runtime, record_property, case, size, code):
    from app.services.parser_algorithms import candidate_header
    from parser_runner.contract import UploadPart
    from tests.candidate_voice_fixtures import candidate_input

    text, payload, mode = candidate_input(case, size)
    header = candidate_header(UUID(int=1), mode=mode, payload=payload is not None)
    parts = (UploadPart(text.encode(), "text/plain", "text"),)
    if payload is not None:
        parts += (UploadPart(payload, "application/json", "candidates"),)
    result, failure, metrics = await parser_runtime.algorithm(header, parts)
    assert (failure.value if failure else None) == code
    if result is not None:
        assert len(result.measurements) + len(result.labs) <= 2000
        if case in ("extract_repeated_line", "extract_legacy_rows", "extract_legacy_bytes"):
            assert len(result.measurements) == 1 and not result.labs
            assert result.measurements[0].value == 82
            assert result.measurements[0].source == "regex"
        elif case in ("extract_second_reader_context", "extract_second_reader_absent_context"):
            assert len(result.measurements) == 2000 and not result.labs
            assert all(c.source == "llm" for c in result.measurements)
        else:
            assert not result.measurements and not result.labs
        if case == "extract_second_reader_context":
            assert all(c.context == f"heart rate {i}" for i, c in enumerate(result.measurements))
        elif case == "extract_second_reader_absent_context":
            assert all(not c.context for c in result.measurements)
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize(
    "text,kind,reason",
    [
        ("weight 82 kg", "measurement", None),
        ("I didn't take my vitamin D", "unknown", "negated"),
        ("journal: felt well... please...", "journal", None),
        ("journal: felt well" + "." * 15000 + " please...", "journal", None),
        ("weight " + "1 " * 7990 + "kg", "measurement", None),
        ("weight " + "9" * 500 + " kg", "unknown", "unavailable"),
        ("weight 1e999 kg", "unknown", "unavailable"),
        ("weight one point " + "nine " * 2000, "unknown", "unavailable"),
        (("I didn't take my vitamin D", *("weight 82 kg",) * 4), "unknown", "negated"),
    ],
    ids=[
        "measurement",
        "negated",
        "journal",
        "journal_suffix",
        "numeric_flood",
        "long_digits",
        "nonfinite",
        "spoken_overflow",
        "hypotheses",
    ],
)
async def test_voice_algorithm_runtime(parser_runtime, record_property, text, kind, reason):
    from app.services.parser_algorithms import voice_header
    from parser_runner.algorithms import voice_json
    from parser_runner.contract import Operation, UploadPart

    payload = voice_json(
        dict(
            hypotheses=list(text) if isinstance(text, tuple) else [text],
            supplements=[],
            members=[],
            custom_metrics=[],
            now={"iso": "2026-10-16T12:00:00+00:00", "zone": "Europe/London"},
            unit_system="metric",
            temperature_unit="C",
        )
    )
    result, failure, metrics = await parser_runtime.algorithm(
        voice_header(UUID(int=1), Operation.voice_parse),
        (UploadPart(payload, "application/json", "voice"),),
    )
    assert failure is None
    assert result[1][0].kind == kind and result[1][0].reason == reason
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
async def test_voice_member_algorithm_runtime(parser_runtime, record_property):
    from app.services.parser_algorithms import voice_header
    from app.services.voice_intent import MemberVocab
    from parser_runner.algorithms import voice_json
    from parser_runner.contract import Operation, UploadPart

    payload = voice_json(
        {
            "text": "Sam's temperature is 38 degrees",
            "members": [MemberVocab(UUID(int=2), "Sam", "child", False)],
        }
    )
    result, failure, metrics = await parser_runtime.algorithm(
        voice_header(UUID(int=1), Operation.voice_member),
        (UploadPart(payload, "application/json", "voice"),),
    )
    assert failure is None and result == UUID(int=2)
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.security_foundation
@pytest.mark.parametrize("kind", ["cda", "html"])
async def test_imported_text_algorithm_runtime(parser_runtime, record_property, kind):
    from parser_runner.contract import JobHeader, UploadPart

    data = (
        b"<ClinicalDocument><section><text>"
        + b"<b>" * 65
        + b"Weight 82 kg"
        + b"</b>" * 65
        + b"</text></section></ClinicalDocument>"
        if kind == "cda"
        else b"MIME-Version: 1.0\nContent-Type: text/html\n\n" + b"<" * 65536
    )
    result, failure, metrics = await parser_runtime.algorithm(
        JobHeader(family_id=UUID(int=1)),
        (
            UploadPart(
                data,
                "application/xml" if kind == "cda" else "message/rfc822",
                "synthetic.xml" if kind == "cda" else "synthetic.eml",
            ),
        ),
    )
    if kind == "cda":
        assert result is None and failure.value == "input_limit_exceeded"
    else:
        assert failure is None and "<" * 65536 in result.text
    _assert_route_runtime_bounds(metrics, record_property)


@pytest.mark.parser_runtime
@pytest.mark.parametrize("operation", ["image_sanitize", "dicom_preview"])
async def test_file_preview_runtime_isolation(parser_runtime, operation, record_property):
    report = await parser_runtime.file_preview_probe(operation)
    assert report.parent_secret_reads == []
    assert report.network_successes == []
    assert report.max_memory_bytes <= 2 * 1024**3
    assert report.max_pids <= 32
    # Existing cgroup watchdog sampling tolerance, not synthetic CPU counters.
    assert report.cpu_seconds <= 61
    assert report.result_bytes <= 16 * 1024**2
    assert report.cleanup_confirmed
    for name, value in vars(report).items():
        record_property(name, value)


@pytest.mark.parser_runtime
@pytest.mark.parametrize(
    "case",
    [
        "image_bomb",
        "image_near_limit",
        "dicom_bomb",
        "dicom_samples",
        "dicom_zero",
        "dicom_multiframe",
        "dicom_near_limit",
        "dicom_color",
        "dicom_mono1",
    ],
)
async def test_file_preview_runtime_adversarial_and_clinical(parser_runtime, case, record_property):
    from parser_runner.contract import UploadPart
    from parser_runner.file_previews import preview_header
    from tests.file_safety_helpers import preview_input

    operation = "image_sanitize" if case.startswith("image_") else "dicom_preview"
    result, failure, metrics = await parser_runtime.algorithm(
        preview_header(UUID(int=26), operation),
        (UploadPart(preview_input(case), "application/octet-stream", "synthetic.bin"),),
    )
    assert failure is None
    if case in {"image_bomb", "dicom_bomb", "dicom_samples", "dicom_zero"}:
        assert result[0].skipped
    else:
        assert result[0].width <= 1024 and result[0].height <= 1024
    _assert_route_runtime_bounds(metrics, record_property)


async def test_cpu_kill_that_closes_stdout_first_is_still_the_input_limit(monkeypatch, tmp_path):
    """The CPU watcher kills the container once the budget is spent; the kill closes stdout, so the
    reader can reach the non-zero exit before the watcher task has raised. That must still report
    the limit, not an unavailable parser (the intermittent `cpu_tree` red on hosted CI)."""
    from parser_runner import runtime as runtime_module
    from parser_runner.contract import JobHeader, Operation, ParserCode, ParserFailure, UploadPart

    runtime = runtime_module.ContainerRuntime(
        "example.invalid/parser@sha256:" + "0" * 64, lock_path=str(tmp_path / "controller.lock")
    )
    runtime.ready = True
    container_id = "a" * 64

    async def command(*args):
        if args and args[0] == "kill":
            await asyncio.sleep(0.5)  # the watcher is still inside its kill when the reader wakes
            return b""
        return container_id.encode()

    async def no_op(*_args, **_kwargs):
        return None

    class Sink:
        def write(self, _data):
            pass

        async def drain(self):
            pass

        def close(self):
            pass

    class Process:
        def __init__(self):
            self.stdin, self.stdout, self.stderr = (
                Sink(),
                asyncio.StreamReader(),
                asyncio.StreamReader(),
            )
            self.stdout.feed_eof()
            self.stderr.feed_eof()

        async def wait(self):
            return 137

    async def start(*_args, **_kwargs):
        return Process()

    monkeypatch.setattr(runtime, "_command", command)
    monkeypatch.setattr(runtime, "_verify_started", no_op)
    monkeypatch.setattr(runtime, "cancel", no_op)
    monkeypatch.setattr(
        runtime, "_measure", lambda state: state.measurements.update(cpu_usage_usec=60_000_000)
    )
    monkeypatch.setattr(runtime_module.asyncio, "create_subprocess_exec", start)

    header = JobHeader(family_id=UUID(int=1), operation=Operation.route_import)
    parts = (UploadPart(b"x", "application/octet-stream", "a.bin"),)
    with pytest.raises(ParserFailure) as raised:
        async for _ in runtime.execute(header, parts[: header.part_count], job_id=UUID(int=2)):
            pass
    assert raised.value.code == ParserCode.input_limit_exceeded
