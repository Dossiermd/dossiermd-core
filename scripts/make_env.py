#!/usr/bin/env python3
"""Write .env for a server, or for this computer, with freshly generated secrets.

    python3 scripts/make_env.py          # a server: asks for your addresses, name and email
    python3 scripts/make_env.py --dev    # this computer only: development settings

Fills DM_MASTER_KEY, DM_JWT_SECRET, DM_POSTGRES_PASSWORD, the three key-service tokens, the AI
service's and parser runner's tokens and a new deployment epoch, and never overwrites an
existing .env (written readable only by its owner). Without ``--dev`` it writes production
settings for compose.selfhost.yml (or, with ``--quick-start``, compose.quickstart.yml): the
two host names, who runs the server, the links to its terms, and SMTP (or no email, which
makes sign-up invite-only). On a terminal it asks for each; without one, the flags (``--help``)
supply them and a missing one stops it. The SMTP password comes from $DM_SMTP_PASSWORD or the
prompt, never a flag. It can send a test email, and never prints a secret. Standard library
only, so it runs before anything is installed.
"""

from __future__ import annotations

import argparse
import base64
import getpass
import ipaddress
import os
import re
import secrets
import smtplib
import ssl
import sys
import uuid
from email.message import EmailMessage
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


SAFE = re.compile(r"^[A-Za-z0-9._@:/+,=-]*$")


def env_value(value: str) -> str:
    """A value as Compose reads it back unchanged: single quotes turn off its `$` interpolation
    and its ` #` comments."""
    return value if SAFE.match(value) else f"'{value}'"


def set_value(text: str, name: str, value: str) -> str:
    """Set one line of the env file: the line itself, else its commented-out example, else a
    new line at the end."""
    value = env_value(value)
    for pattern in (rf"^{name}=.*$", rf"^# {name}=.*$"):
        line = re.compile(pattern, re.MULTILINE)
        if line.search(text):
            return line.sub(lambda _: f"{name}={value}", text, count=1)
    return text.rstrip("\n") + f"\n{name}={value}\n"


def answers_to_settings(answers: argparse.Namespace) -> dict[str, str]:
    """The installation's choices as .env lines."""
    values = {
        "COMPOSE_FILE": "compose.quickstart.yml" if answers.quick_start else "compose.selfhost.yml",
        "DM_APP_HOST": answers.app_host,
        "DM_ADMIN_HOST": answers.admin_host,
        "DM_ACCOUNT_POLICY_CONTROLLER": answers.controller,
    }
    if answers.private_address:
        values |= {
            "DM_EDGE_BIND": answers.private_address,
            "DM_EDGE_GLOBAL_OPTIONS": "local_certs",
        }
    if answers.quick_start:
        # Reading documents is the opt-in `documents` profile; without it there is no parser.
        values["DM_PARSER_SANDBOX"] = "false"
    if answers.terms_url:
        values["DM_ACCOUNT_TERMS_URL"] = answers.terms_url
    if answers.privacy_url:
        values["DM_ACCOUNT_PRIVACY_URL"] = answers.privacy_url
    if answers.no_email:
        # Nobody could receive a sign-up code, so only invited people can sign up.
        values |= {
            "DM_EMAIL_BACKEND": "console",
            "DM_EMAIL_VERIFICATION": "false",
            "DM_SIGNUP_MODE": "invite",
        }
    else:
        values |= {
            "DM_EMAIL_BACKEND": "smtp",
            "DM_EMAIL_FROM": answers.email_from,
            "DM_SMTP_HOST": answers.smtp_host,
            "DM_SMTP_PORT": str(answers.smtp_port),
            "DM_SMTP_USERNAME": answers.smtp_user or "",
            "DM_SMTP_PASSWORD": answers.smtp_password or "",
            "DM_SMTP_USE_TLS": "false" if answers.smtp_no_tls else "true",
        }
    return values


HOST = re.compile(r"^(?=.{1,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z][a-z0-9-]*[a-z0-9]$")


# Home networks (RFC 1918) and the range Tailscale gives its devices (RFC 6598).
PRIVATE = [
    ipaddress.ip_network(net)
    for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10")
]


def is_private(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(ip in net for net in PRIVATE)


def _ask(prompt: str, *, default: str = "", secret: bool = False) -> str:
    shown = f"{prompt} [{default}]: " if default else f"{prompt}: "
    answer = getpass.getpass(shown) if secret else input(shown)
    return answer.strip() or default


def complete(answers: argparse.Namespace, interactive: bool) -> list[str]:
    """Fill the missing answers, asking when there is a terminal. Returns what is still
    missing or wrong, as the flags that would supply it."""
    problems: list[str] = []

    def need(attr: str, flag: str, prompt: str, default: str = "") -> None:
        if not getattr(answers, attr) and interactive:
            setattr(answers, attr, _ask(prompt, default=default))
        if not getattr(answers, attr):
            problems.append(f"{flag} is required")

    need("app_host", "--app-host", "Address of the web app (e.g. app.example.com)")
    answers.app_host = answers.app_host.lower()
    domain = answers.app_host.split(".", 1)[1] if answers.app_host.count(".") > 1 else ""
    need(
        "admin_host",
        "--admin-host",
        "Address of the operator console",
        f"admin.{domain}" if domain else "",
    )
    answers.admin_host = answers.admin_host.lower()
    for flag, host in (("--app-host", answers.app_host), ("--admin-host", answers.admin_host)):
        if host and not HOST.match(host):
            problems.append(f"{flag} must be a host name, like app.example.com")
    if answers.app_host and answers.app_host == answers.admin_host:
        problems.append("--app-host and --admin-host must differ")
    if answers.internet and answers.private_address:
        problems.append("--private-address and --internet cannot be used together")
    elif not answers.internet:
        need(
            "private_address",
            "--private-address (or --internet, which we strongly advise against)",
            "The server's address on your home network or VPN, such as 192.168.1.20 (for a\n"
            "rented server only its VPN address: its own network may be open to the internet)",
        )
        if answers.private_address and not is_private(answers.private_address):
            problems.append(
                "--private-address must be an address on your home network or VPN, "
                "like 192.168.1.20: any other could put the server on the internet"
            )
    need("controller", "--controller", "Who runs this server (shown to people who sign up)")
    if interactive and answers.terms_url is None:
        answers.terms_url = _ask("Link to your terms (blank for none)")
    if interactive and answers.privacy_url is None:
        answers.privacy_url = _ask("Link to your privacy notice (blank for none)")
    for flag, url in (("--terms-url", answers.terms_url), ("--privacy-url", answers.privacy_url)):
        if url and not url.startswith("https://"):
            problems.append(f"{flag} must start with https://")
    if not answers.no_email and not answers.smtp_host and interactive:
        answers.smtp_host = _ask("SMTP server for sign-up codes (blank to run without email)")
        answers.no_email = not answers.smtp_host
    if answers.no_email:
        return problems
    if not answers.smtp_host:
        problems.append("--smtp-host (or --no-email) is required")
        return problems
    need("email_from", "--email-from", "Send email from")
    if interactive and answers.smtp_user is None:
        answers.smtp_user = _ask("SMTP user name (blank for none)")
    if answers.smtp_password is None:
        answers.smtp_password = os.environ.get("DM_SMTP_PASSWORD")
    if answers.smtp_password is None and answers.smtp_user and interactive:
        answers.smtp_password = _ask("SMTP password", secret=True)
    if answers.smtp_user and not answers.smtp_password:
        problems.append("the SMTP password is required: set DM_SMTP_PASSWORD")
    return problems


def send_test_email(settings: dict[str, str], to: str) -> str | None:
    """Send one message with the SMTP settings. Returns why it failed, never a secret."""
    message = EmailMessage()
    message["From"] = settings["DM_EMAIL_FROM"]
    message["To"] = to
    message["Subject"] = "DossierMD test message"
    message.set_content("This test message from scripts/make_env.py reached you.")
    # The way the server connects (app/services/email.py): plain, then STARTTLS when set.
    try:
        with smtplib.SMTP(
            settings["DM_SMTP_HOST"], int(settings["DM_SMTP_PORT"]), timeout=20
        ) as smtp:
            if settings["DM_SMTP_USE_TLS"] == "true":
                smtp.starttls(context=ssl.create_default_context())
            if settings["DM_SMTP_USERNAME"]:
                smtp.login(settings["DM_SMTP_USERNAME"], settings["DM_SMTP_PASSWORD"])
            smtp.send_message(message)
    except (OSError, smtplib.SMTPException) as exc:
        return type(exc).__name__
    return None


def parse(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="python3 scripts/make_env.py",
        description="Write .env with fresh secrets. On a terminal it asks for anything missing.",
    )
    parser.add_argument("--dev", action="store_true", help="this computer only")
    parser.add_argument(
        "--quick-start", action="store_true", help="the three-container compose.quickstart.yml"
    )
    parser.add_argument("--app-host", default="", help="the web app's host name")
    parser.add_argument("--admin-host", default="", help="the operator console's host name")
    parser.add_argument(
        "--private-address", default="", help="the server's address on your home network or VPN"
    )
    parser.add_argument(
        "--internet",
        action="store_true",
        help="open the web app on every network interface (strongly advised against)",
    )
    parser.add_argument("--controller", default="", help="who runs this server")
    parser.add_argument("--terms-url", default=None)
    parser.add_argument("--privacy-url", default=None)
    parser.add_argument("--no-email", action="store_true", help="run without SMTP")
    parser.add_argument("--smtp-host", default="")
    parser.add_argument("--smtp-port", type=int, default=587)
    parser.add_argument("--smtp-user", default=None, help="password from $DM_SMTP_PASSWORD")
    parser.add_argument("--smtp-no-tls", action="store_true")
    parser.add_argument("--email-from", default="")
    parser.add_argument("--test-email", default=None, help="send a test message here")
    args = parser.parse_args(argv)
    args.smtp_password = None
    return args


def main(argv: list[str] | None = None, *, interactive: bool | None = None) -> int:
    try:
        answers = parse(sys.argv[1:] if argv is None else argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    target = ROOT / ".env"
    if target.exists():
        print(".env already exists; nothing written.", file=sys.stderr)
        return 1
    text = configured((ROOT / ".env.example").read_text(encoding="utf-8"))
    settings: dict[str, str] = {}
    if not answers.dev:
        if interactive is None:
            interactive = sys.stdin.isatty()
        problems = complete(answers, interactive)
        if any(isinstance(a, str) and ("'" in a or "\n" in a) for a in vars(answers).values()):
            problems.append("an answer cannot hold a single quote or a line break")
        if problems:
            print("Nothing written: " + "; ".join(problems) + ".", file=sys.stderr)
            return 2
        settings = answers_to_settings(answers)
        text = production(text)
        for name, value in settings.items():
            text = set_value(text, name, value)
    target.touch(mode=0o600)
    target.write_text(text, encoding="utf-8")
    if answers.dev:
        print("Created .env with generated secrets, for development on this computer only.")
        return 0
    print("Created .env with generated secrets and your settings, readable only by you.")
    to = answers.test_email
    if to is None and interactive and not answers.no_email:
        to = _ask("Send a test email to (blank to skip)")
    if to and not answers.no_email:
        failure = send_test_email(settings, to)
        if failure:
            print(f"The test email was not sent ({failure}). Check the DM_SMTP_* lines in .env.")
        else:
            print(f"Sent a test email to {to}.")
    owner = (
        "server dossiermd-server bootstrap-owner"
        if answers.quick_start
        else "api python -m app.cli bootstrap-owner"
    )
    if answers.internet:
        print(
            "Warning: with --internet, anyone who can reach this server can try its sign-in page.\n"
            "We strongly advise against it: see the guide Keep your installation private."
        )
    print(
        "Next:\n"
        "  docker compose build\n"
        "  docker compose up -d --wait\n"
        f"  docker compose exec {owner}\n"
        f"The operator console is at https://{answers.admin_host}:7402. See the guide Create an\n"
        "operator account."
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
