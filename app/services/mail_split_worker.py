"""Secret-free child for Email-in MIME splitting.

Run as ``python -m app.services.mail_split_worker``. Stdin is one JSON header line
(``{"include_data": bool}``) followed by raw mail; stdout is a result or error frame.
A header of ``{"ics": {"tz", "part_id", "forwarded_at"}}`` instead parses one calendar
invite into appointment proposals, so hostile calendars never run in the worker.
Only the stdlib-only splitter is imported: no configuration, database, models or KMS.
The result frame preserves the boolean subject_undecodable privacy signal.
Errors report exception classes only, because their messages may quote mail content.
"""

from __future__ import annotations

import json
import sys

from app.services.inbound_mail.mime_split import result_to_json, split_message


def _ics(meta: object, data: bytes) -> int:
    import datetime

    from app.services.inbound_mail.ics import parse_ics, proposals_to_json

    try:
        if not isinstance(meta, dict) or set(meta) != {"tz", "part_id", "forwarded_at"}:
            raise ValueError
        tz, part_id, forwarded = meta["tz"], meta["part_id"], meta["forwarded_at"]
        if not isinstance(part_id, str) or not (tz is None or isinstance(tz, str)):
            raise ValueError
        forwarded_at = (
            None if forwarded is None else datetime.datetime.fromisoformat(str(forwarded))
        )
    except ValueError:
        json.dump({"ok": False, "error": "malformed request"}, sys.stdout)
        return 2
    try:
        proposals = parse_ics(data, tz, part_id=part_id, forwarded_at=forwarded_at)
        frame = {"ok": True, "proposals": proposals_to_json(proposals)}
    except Exception as exc:  # noqa: BLE001 - the message may quote PHI
        frame = {"ok": False, "error": type(exc).__name__}
    json.dump(frame, sys.stdout)
    return 0


def main() -> int:
    raw = sys.stdin.buffer.read()
    newline = raw.find(b"\n")
    try:
        if newline < 0:
            raise ValueError
        meta = json.loads(raw[:newline])
        if isinstance(meta, dict) and set(meta) == {"ics"}:
            return _ics(meta["ics"], raw[newline + 1 :])
        if not isinstance(meta, dict) or not isinstance(meta.get("include_data"), bool):
            raise ValueError
    except ValueError:
        json.dump({"ok": False, "error": "malformed request"}, sys.stdout)
        return 2
    try:
        result = split_message(raw[newline + 1 :], include_data=meta["include_data"])
        frame = {"ok": True, "result": result_to_json(result)}
    except Exception as exc:  # noqa: BLE001 - the message may quote PHI
        frame = {"ok": False, "error": type(exc).__name__}
    json.dump(frame, sys.stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
