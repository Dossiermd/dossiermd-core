#!/usr/bin/env python3
"""Fail when a production service logged anything but its normal lines.

    docker compose logs --no-color --no-log-prefix api | python3 scripts/check_service_logs.py

The self-host gate (.github/scripts/selfhost-gate.sh) runs it after a new person's first use. A
service that starts with a setting missing often only warns, and stops one feature later: a
healthy first use logs no warning at all, so every other line is a problem until it is listed
below with its reason."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Iterable

NORMAL = re.compile(
    r"INFO:"  # uvicorn
    r"|\d{4}-\d\d-\d\d[ T][\d:,.]+Z? INFO "  # our services' own log format, Alembic included
    r"|\d\d:\d\d:\d\d: (?! *[\d.]+s ! )"  # arq, but not its failed jobs
)
# Lines of a healthy first use that look like a problem, each with its reason.
EXPECTED = re.compile(
    # The API starts before the edge it looks up, and looks again on the next request.
    r"Proxy peer resolution failed \(gaierror\)"
    # The parser reads one family's documents one at a time; the first refusal is tried again.
    r"|ai job failed kind=parse_document id=\S+ try=1 error=ParserFailure "
    # The test edge signs its own certificates and may not install them on the machine.
    r'|\{"level":"error",.*"msg":"failed to install root certificate"'
)


def problems(lines: Iterable[str]) -> list[str]:
    found = []
    for raw in lines:
        line = raw.rstrip()
        if not line or NORMAL.match(line) or EXPECTED.match(line):
            continue
        if line.startswith("{"):
            try:
                entry = json.loads(line)
            except ValueError:
                entry = {}
            # An access log line, or one of Caddy's: it warns about its own defaults.
            if "request_id" in entry or entry.get("level") in ("info", "warn"):
                continue
        found.append(line)
    return found


def main() -> int:
    lines = sys.stdin.read().splitlines()
    if not lines:
        print("No service logs to check.", file=sys.stderr)
        return 1
    found = problems(lines)
    if not found:
        print(f"Service logs: {len(lines)} lines, no warning or error.")
        return 0
    print("The services logged warnings or errors during a normal first use:", file=sys.stderr)
    for line in found:
        print(f"  {line}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
