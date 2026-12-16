"""Closed synthetic health inputs shared by measured workers and real-runner tests."""

import datetime
import io
import zipfile

FORMATS = ("csv", "apple_health", "google_fit", "libreview", "dexcom", "fitbit", "garmin")


def health_sample_ceiling_job(case):
    """Same request for the restricted runtime and the local wire regression."""
    from uuid import UUID

    from app.services.parser_algorithms import health_header
    from parser_runner.contract import UploadPart

    format, data = health_input(case, 20_001)
    return (
        health_header(UUID(int=1), format),
        (UploadPart(data, "application/octet-stream", "health"),),
    )


def health_input(case, size):
    if case in ("health_fitbit_steps", "health_fitbit_mixed"):
        import json

        from tests.zip_fixtures import zip_bytes

        start = datetime.date(2026, 1, 1)
        steps = [
            {"dateTime": (start + datetime.timedelta(days=i)).isoformat(), "value": "1000"}
            for i in range(size if case == "health_fitbit_steps" else size - 10000)
        ]
        files = {}
        if case == "health_fitbit_mixed":
            files["weight-2026.json"] = json.dumps(
                [{"weight": 80, "bmi": 25, "date": "03/01/24"}] * 5000
            ).encode()
        files["steps-2026.json"] = json.dumps(steps).encode()
        return "fitbit", zip_bytes(files, compression=zipfile.ZIP_DEFLATED)
    if case == "health_apple_mixed":
        _, data = health_input("health_apple_bp", size - 10000)
        regular = (
            b'<Record type="HKQuantityTypeIdentifierHeartRate" startDate="2026-10-16T12:00:00Z" value="60"/>'
            * 10000
        )
        return "apple_health", data.replace(b"<HealthData>", b"<HealthData>" + regular, 1)
    if case == "health_xml_text":
        return "apple_health", b"<HealthData><Ignored>" + b"x" * size + b"</Ignored></HealthData>"
    if case == "health_columns":
        return "csv", b",".join([b"x"] * size) + b"\n"
    if case == "health_cell":
        return "csv", b'"' + b"x" * size + b'"\n'
    if case == "health_row":
        return "csv", b",".join([b"x" * 65536] * 16) + b"x" * (size - (16 * 65536 + 15)) + b"\n"
    if case == "health_json_depth":
        return "fitbit", b"[" * size + b"0" + b"]" * size
    if case == "health_xml_depth":
        return "apple_health", b"<x>" * size + b"</x>" * size
    if case in ("health_apple_bp", "health_unmatched_bp"):
        start = datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC)
        kinds = (
            (("Systolic", 120), ("Diastolic", 80))
            if case == "health_apple_bp"
            else (("Systolic", 120),)
        )
        return "apple_health", (
            "<HealthData>"
            + "".join(
                f'<Record type="HKQuantityTypeIdentifierBloodPressure{k}" startDate="{(start + datetime.timedelta(minutes=i)).isoformat()}" value="{v}"/>'
                for i in range(size)
                for k, v in kinds
            )
            + "</HealthData>"
        ).encode()
    if case in ("health_zip_codec", "health_zip_expansion", "health_chunk_retention"):
        buf = io.BytesIO()
        with zipfile.ZipFile(
            buf, "w", zipfile.ZIP_BZIP2 if case == "health_zip_codec" else zipfile.ZIP_DEFLATED
        ) as z:
            body = b"<HealthData>" + b"<Ignored>" + b"x" * min(size, 65536) + b"</Ignored>"
            if case == "health_chunk_retention":
                body = b"<HealthData>" + (b"<Ignored>" + b"x" * 65536 + b"</Ignored>") * (
                    size // 65536
                )
                body += b'<Record type="HKQuantityTypeIdentifierBodyMass" startDate="2026-10-16T12:00:00Z" unit="kg" value="80"/>'
            elif case == "health_zip_expansion":
                body = b"x" * size
            z.writestr(
                zipfile.ZipInfo("export.xml", (2026, 10, 16, 12, 0, 0)),
                body + b"</HealthData>",
                compress_type=z.compression,
            )
        return "apple_health", buf.getvalue()
    format = case.removeprefix("health_")
    if format == "fitbit":
        return format, b"[" + b",".join(
            [b'{"weight":80,"bmi":25,"date":"03/01/24"}'] * ((size + 1) // 2)
        ) + b"]"
    header, row = {
        "csv": (b"metric,value,date\n", b"weight,80,2026-10-16\n"),
        "google_fit": (
            b"Date,Step count,Average weight,Average heart rate\n",
            b"2026-10-16,100,80,60\n",
        ),
        "garmin": (b"Date,Weight,BMI,Steps\n", b"2026-10-16,80,25,100\n"),
        "libreview": (b"Device Timestamp,Historic Glucose mg/dL\n", b"2026-10-16,100\n"),
        "dexcom": (b"Timestamp,Glucose Value mg/dL\n", b"2026-10-16,100\n"),
    }[format]
    return format, header + row * size
