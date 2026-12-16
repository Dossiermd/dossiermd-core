"""Independent, fixed provider goldens; no decoder-derived expectations."""

import io
import json
import zipfile

FORMAT_FIXTURES = {
    "csv": b"metric,value,unit,date,notes\nblood pressure,128/82,mmHg,2026-10-16T12:00:00Z,fixture\n",
    "apple_health": (
        b"<HealthData>"
        b'<Record type="HKQuantityTypeIdentifierBloodPressureSystolic" '
        b'unit="mmHg" startDate="2026-10-16 12:00:00 +0000" value="128"/>'
        b'<Record type="HKQuantityTypeIdentifierBloodPressureDiastolic" '
        b'unit="mmHg" startDate="2026-10-16 12:00:00 +0000" value="82"/>'
        b"</HealthData>"
    ),
    "google_fit": b"Date,Average weight (kg)\n2026-10-16T12:00:00Z,70\n",
    "libreview": b"Device Timestamp,Historic Glucose mmol/L\n10-16-2026 12:00,5.6\n",
    "dexcom": b"Timestamp (YYYY-MM-DDThh:mm:ss),Glucose Value (mg/dL)\n2026-10-16T12:00:00,101\n",
    "fitbit": b'[{"date":"10/16/26","time":"12:00:00","weight":70}]',
    "garmin": b"Time,Weight\n2026-10-16T12:00:00Z,70 kg\n",
}
EXPECTED_SAMPLE_TUPLES = dict(
    zip(
        FORMAT_FIXTURES,
        [
            ("blood_pressure", 128.0, 82.0, "mmHg", "fixture"),
            ("blood_pressure", 128.0, 82.0, "mmHg", None),
            ("weight", 70.0, None, "kg", None),
            ("blood_glucose", 5.6, None, "mmol/L", None),
            ("blood_glucose", 101.0, None, "mg/dL", None),
            ("weight", 70.0, None, None, None),
            ("weight", 70.0, None, "kg", None),
        ],
        strict=True,
    )
)
EXPECTED_SAMPLE_BYTES = {
    fmt: json.dumps(
        [
            {
                "m": metric,
                "v": value,
                "v2": value2,
                "u": unit,
                "t": "2026-10-16T12:00:00+00:00",
                "c": None,
                "n": notes,
            }
        ]
    ).encode()
    for fmt, (metric, value, value2, unit, notes) in EXPECTED_SAMPLE_TUPLES.items()
}
ROW_8_CSV = (
    b"metric,value,unit,date,notes\n"
    + b"".join(
        f"blood pressure,128/82,mmHg,2026-10-16T12:0{i}:00Z,fixture\n".encode() for i in range(6)
    )
    + b"weight,abc,kg,2026-10-16T12:06:00Z,fixture\n"
)


def fixed_zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        for name, content in members.items():
            archive.writestr(zipfile.ZipInfo(name, (2026, 10, 16, 12, 0, 0)), content)
    return buf.getvalue()
