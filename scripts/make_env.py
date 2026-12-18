#!/usr/bin/env python3
"""Write .env from .env.example with freshly generated secrets. It starts nothing.

    python3 scripts/make_env.py          # a server: production settings
    python3 scripts/make_env.py --dev    # this computer only: development settings

Fills DM_MASTER_KEY, DM_JWT_SECRET, DM_POSTGRES_PASSWORD, the three key-service tokens and
the AI service's and parser runner's tokens,
and refuses to overwrite an existing .env. Without ``--dev`` it also switches the file to
production, so the server's start-up checks run and refuse to start until every
installation-specific choice (addresses, the reverse proxy, email) is made. Standard library
only, so it runs before anything is installed.
"""

from __future__ import annotations

import base64
import os
import secrets
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def configured(template: str) -> str:
    """The template with every required secret placeholder filled in."""
    values = {
        "DM_MASTER_KEY": base64.b64encode(os.urandom(32)).decode(),
        "DM_JWT_SECRET": secrets.token_urlsafe(48),
        "DM_KMS_SERVICE_TOKEN": secrets.token_urlsafe(48),
        "DM_KMS_WORKER_TOKEN": secrets.token_urlsafe(48),
        "DM_KMS_PROBE_TOKEN": secrets.token_urlsafe(48),
        "DM_AI_SERVICE_TOKEN": secrets.token_urlsafe(48),
        "DM_PARSER_RUNNER_TOKEN": secrets.token_urlsafe(48),
        "DM_POSTGRES_PASSWORD": secrets.token_urlsafe(32),
    }
    for name, value in values.items():
        placeholder = f"\n{name}=\n"
        if placeholder not in template:
            raise ValueError(f"{name}= is missing from .env.example")
        template = template.replace(placeholder, f"\n{name}={value}\n", 1)
    return template


#: The development values in .env.example that a server must never keep, and what replaces
#: them. Anything else installation-specific is left for the start-up checks to ask for.
PRODUCTION = {
    "DM_ENVIRONMENT": ("development", "production"),
    "DM_AUTO_CREATE_SCHEMA": ("true", "false"),
    "DM_BROWSER_COOKIE_MODE": ("loopback", "secure"),
}


def production(template: str) -> str:
    """The template switched from its development values to production ones."""
    # The deployment epoch is set once per installation and never changed.
    epoch = "\nDM_AUTH_DEPLOYMENT_EPOCH=00000000-0000-0000-0000-000000000001\n"
    if epoch not in template:
        raise ValueError("the development DM_AUTH_DEPLOYMENT_EPOCH is missing from .env.example")
    template = template.replace(epoch, f"\nDM_AUTH_DEPLOYMENT_EPOCH={uuid.uuid4()}\n", 1)
    for name, (dev, prod) in PRODUCTION.items():
        line = f"\n{name}={dev}\n"
        if line not in template:
            raise ValueError(f"{name}={dev} is missing from .env.example")
        template = template.replace(line, f"\n{name}={prod}\n", 1)
    return template


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if args not in ([], ["--dev"]):
        print("usage: python3 scripts/make_env.py [--dev]", file=sys.stderr)
        return 2
    dev = args == ["--dev"]
    target = ROOT / ".env"
    if target.exists():
        print(".env already exists; nothing written.", file=sys.stderr)
        return 1
    text = configured((ROOT / ".env.example").read_text(encoding="utf-8"))
    if not dev:
        text = production(text)
    target.touch(mode=0o600)
    target.write_text(text, encoding="utf-8")
    if dev:
        print("Created .env with generated secrets, for development on this computer only.")
    else:
        print(
            "Created .env with generated secrets and DM_ENVIRONMENT=production. The server "
            "refuses to start until you set your addresses, reverse proxy and email: see "
            "devdocs/docs/how-to/self-hosting/install-on-a-server.md. For a stack on this "
            "computer only, delete .env and run: python3 scripts/make_env.py --dev"
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
