"""Closed synthetic route inputs shared by host and actual parser-runtime tests."""

import struct

TCX_GOLDEN = (
    b'<TrainingCenterDatabase><Activity Sport="Biking"><Trackpoint>'
    b"<Time>2024-01-01T08:00:00Z</Time><Position><LatitudeDegrees>51.5</LatitudeDegrees>"
    b"<LongitudeDegrees>-0.1</LongitudeDegrees></Position><HeartRateBpm><Value>120</Value>"
    b"</HeartRateBpm><Cadence>80</Cadence></Trackpoint></Activity></TrainingCenterDatabase>"
)


def fit_file(body: bytes) -> bytes:
    from garmin_fit_sdk import CrcCalculator

    raw = struct.pack("<BBHI4s", 12, 0x20, 2200, len(body), b".FIT") + body
    return raw + struct.pack("<H", CrcCalculator.calculate_crc(raw, 0, len(raw)))


def fit_definition(number: int, fields=(), local=0) -> bytes:
    return (
        bytes((0x40 | local, 0, 0))
        + struct.pack("<H", number)
        + bytes((len(fields),))
        + b"".join(bytes(f) for f in fields)
    )


def fit_golden() -> bytes:
    sessions = fit_definition(18, ((5, 1, 0),), local=1) + b"\x01\xff\x01\x01\x01\x02"
    records = fit_definition(20, ((253, 4, 134), (0, 4, 133), (1, 4, 133)))
    records += b"".join(
        b"\0" + struct.pack("<Iii", 1150000000 + i, 613343778, -3261783) for i in range(3)
    )
    hr = fit_definition(132, ((253, 4, 134), (0, 2, 132), (6, 1, 2), (9, 4, 134)), local=2)
    hr += b"".join(
        b"\x02" + struct.pack("<IHBI", 1150000000 + i, 0, 120 + i * 10, i * 1024) for i in range(4)
    )
    return fit_file(sessions + records + hr)


def fit_developer_golden() -> bytes:
    developer = fit_definition(207, ((3, 1, 2),), local=1) + b"\x01\0"
    description = (
        fit_definition(206, ((0, 1, 2), (1, 1, 2), (2, 1, 2)), local=2) + b"\x02\0\0\x02" * 2
    )
    definition = fit_definition(20, ((253, 4, 134), (0, 4, 133), (1, 4, 133)))
    definition = bytes([0x60]) + definition[1:] + b"\x01\0\x01\0"
    record = b"\0" + struct.pack("<IiiB", 1150000000, 1 << 29, 0, 77)
    return fit_file(developer + description + definition + record)


def route_input(case: str, size: int) -> bytes:
    if case == "route_depth":
        depth = size if size <= 65 else 65
        return (
            b"<gpx>"
            + b"<x>" * (depth - 2)
            + b'<trkpt lat="1" lon="2"/>'
            + b"</x>" * (depth - 2)
            + b"</gpx>"
        )
    if case == "route_nested_points":
        return b"<gpx>" + b'<trkpt lat="1" lon="2">' * 65 + b"</trkpt>" * 65 + b"</gpx>"
    if case == "route_text":
        return b"<gpx><ignored>" + b"a" * size + b'</ignored><trkpt lat="1" lon="2"/></gpx>'
    if case == "route_point_flood":
        # Invalid coordinates still spend point slots.
        return b"<gpx>" + b"<trkpt/>" * size + b"</gpx>"
    if case == "route_valid_point_flood":
        return b"<gpx>" + b'<trkpt lat="1" lon="2"/>' * size + b"</gpx>"
    if case == "route_attribute":
        return b'<gpx ignored="' + b"a" * size + b'"><trkpt lat="1" lon="2"/></gpx>'
    if case in ("route_utf16_attribute_le", "route_utf16_attribute_be"):
        little = case.endswith("_le")
        deceptive = "\u0122>" if little else "\u2201>"
        return (
            '\n<gpx ignored="' + deceptive + "a" * size + '"><trkpt lat="1" lon="2"/></gpx>'
        ).encode("utf-16-le" if little else "utf-16-be")
    if case == "route_fit_record_flood":
        return fit_file(fit_definition(20) + b"\0" * size)
    if case == "route_fit_nonrecord_flood":
        return fit_file(fit_definition(21) + b"\0" * size)
    if case == "route_fit_unknown_flood":
        return fit_file(fit_definition(60000) + b"\0" * size)
    if case == "route_fit_session_flood":
        return fit_file(fit_definition(18, ((5, 1, 0),)) + b"\0\x01" * size)
    if case == "route_fit_hr_array_flood":
        return fit_file(
            fit_definition(132, ((6, 60, 2), (9, 240, 134)))
            + (b"\0" + bytes([120]) * 60 + struct.pack("<60I", *range(60))) * size
        )
    if case == "route_fit_definition_flood":
        return fit_file(
            fit_definition(206, ((0, 1, 2), (1, 1, 2), (2, 1, 2)))
            + fit_definition(207, ((3, 1, 2),), local=1)
            + b"\x01\0"
            + b"\0\0\0\0" * size
        )
    if case == "route_fit_developer_lookup":
        body = fit_definition(206, ((0, 1, 2), (1, 1, 2), (2, 1, 2)))
        body += fit_definition(207, ((3, 1, 2),), local=1) + b"\x01\0"
        body += b"\0\0\0\0" * size
        body += bytes((0x60, 0, 0)) + struct.pack("<H", 20) + bytes((0, 1, 1, 1, 0))
        return fit_file(body + b"\0\x01" * size)
    raise ValueError("unknown route fixture")
