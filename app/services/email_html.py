"""The one HTML renderer for outbound mail (the ``text/html`` half of multipart/alternative).

Every message is still built as plain text by its caller; the plain text is sent UNCHANGED as
the ``text/plain`` part. This module only restyles that same text: it adds no data, no link and
no wording the text part lacks. Pure function, no I/O, no settings.

Constraints (pinned by ``tests/test_email_html.py``): table layout with inline CSS (one tiny
``<style>`` block only for media queries), no script, no web font, no remote image, no tracking
pixel, no external request of any kind; every interpolated value is escaped.

The text carries user-controlled strings (family, inviter, display and document names), so
nothing is made clickable by looking at what the text says. The ONE anchor (the button, plus its
printed copy) exists only when, for the message's purpose, exactly one distinct URL on the app's
own origin with one of that purpose's capability landing paths appears anywhere in the text,
AND it stands alone on a line, byte-for-byte as the caller wrote it. Anything else (zero, two,
mid-sentence) renders no button and every URL stays inert text. A verification or sign-in code
gets the large box only from the caller's fixed line format, never from the subject or a name.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from app.services.output_encoding import markup_text

# Beyond this the message is sent as plain text only (the HTML is a nicety, never a requirement);
# well under Gmail's ~102 KB clip.
MAX_HTML_BYTES = 60_000

_URL = re.compile(r"https?://[^\s<>\"'`]+")
# Code formats of the callers that mail one (app/services/email_verification.py and
# invitation_proof.py: a six-digit code on the first line, mirrored in the subject;
# auth_links.py: the sign-in code on a line of its own).
# What a minted capability link is made of: unreserved characters, "%XX" escapes and the
# structural ?#&=: / of capability_fragment, the invite hints and the legacy reset query. A
# line with anything else (a closing bracket, a quote, prose punctuation) is not such a link.
_LINK_CHARS = re.compile(r"https?://[A-Za-z0-9\-._~:/?#&=%]+")
_NUMERIC_CODE_LINE = re.compile(r"Enter this code to [^\n]+?: (\d{6})")
_SIGNIN_CODE_LINE = re.compile(r"Sign-in code: ([0-9A-Z]{5}(?:-[0-9A-Z]{5}){4})")

# Purpose -> the CAPABILITY_LANDINGS keys its button may open (see app/services/email.py).
# "security", "export_notice", "secops" and "takeover_alert" mails carry no capability, so they
# never get a button. "gift" is deliberately absent: its claim link sits mid-sentence in its mail,
# so it can never qualify as a button.
_BUTTON_LANDINGS: dict[str, tuple[str, ...]] = {
    "verification": ("verify_email",),
    "access": ("signin",),
    "inbox_reset": ("reset",),
    "invitation": ("invite",),
    "sharing": ("document", "report", "intake"),
    "ordinary": ("support", "sender_confirmation"),
    "security": (),
    "export_notice": (),
    "secops": (),
    "takeover_alert": (),
}
_CODE_PURPOSES = frozenset({"verification", "invitation", "access"})

_CTA_LABELS = {
    "/accept-invite": "Accept the invitation",
    "/verify-email": "Confirm this email address",
    "/reset": "Reset your password",
    "/login": "Sign in",
    "/intake": "Open the form",
    "/report": "View the report",
    "/share": "View the document",
    "/contact/thread": "View the conversation",
    "/gift": "Redeem your gift",
    "/confirm-sender": "Confirm this sender",
}

_WHY = {
    "verification": "this address was used to create, change or confirm a DossierMD account.",
    "access": "someone asked to sign in to DossierMD with this address.",
    "inbox_reset": "a password reset or account recovery was requested for this address.",
    "invitation": "someone invited this address to DossierMD.",
    "sharing": "someone shared a link with this address using DossierMD.",
    "security": "something changed on, or was tried on, your DossierMD account.",
    "export_notice": "a full export was ordered of records you own on DossierMD.",
    "secops": (
        "this address receives DossierMD security notices, as one of this service's operators "
        "or for an account linked to it."
    ),
    "takeover_alert": "this address is on this DossierMD server's list for security alerts.",
    "ordinary": "this address is linked to activity on DossierMD.",
}

# No quote characters: these ride inside style="..." and go through markup_text like any other
# value, which must leave them byte-for-byte (unquoted multi-word family names are valid CSS).
_FONT = "-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,Helvetica,Arial,sans-serif"
_MONO = "SFMono-Regular,Consolas,Liberation Mono,Menlo,monospace"

# Light is the inline default (clients that drop <style> stay readable). The queries only swap
# colours / shrink a code; every colour pair is >= 4.5:1 (WCAG AA) in both schemes.
_CSS = (
    "@media (prefers-color-scheme: dark){"
    ".dm-page{background:#111418 !important}"
    ".dm-card{background:#1b2027 !important}"
    ".dm-text{color:#e6e9ee !important}"
    ".dm-muted{color:#a9b2bd !important}"
    ".dm-link{color:#8ab4ff !important}"
    ".dm-btn{background:#8ab4ff !important;color:#0b1220 !important}"
    ".dm-code,.dm-code-long{background:#252c35 !important;color:#ffffff !important}"
    "}"
    "@media (max-width:400px){"
    ".dm-code{font-size:24px !important;letter-spacing:0.12em !important}"
    "}"
)


def _origin(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return parts.scheme, parts.netloc.lower()


def _action_url(text: str, purpose: str | None, base_url: str | None) -> str | None:
    """The purpose's own capability link, or None (see the module docstring).

    Counting covers EVERY capability landing of the app's origin, not just the purpose's: a
    stranger's link to any landing (a gift message holding a support-thread link) makes the
    text ambiguous, and an ambiguous text gets no button."""
    from app.services.email import CAPABILITY_LANDINGS  # lazy: email.py imports this module

    origin = _origin(base_url) if base_url else None
    if origin is None:
        return None
    every = set(CAPABILITY_LANDINGS.values())
    seen = {
        m.group(0)
        for m in _URL.finditer(text)
        if _origin(m.group(0)) == origin and urlsplit(m.group(0)).path in every
    }
    if len(seen) != 1:
        return None
    (url,) = seen
    if not _LINK_CHARS.fullmatch(url):
        return None
    mine = {CAPABILITY_LANDINGS[k] for k in _BUTTON_LANDINGS.get(purpose or "", ())}
    if urlsplit(url).path not in mine:
        return None
    return url if any(line.strip() == url for line in text.split("\n")) else None


def _code_line(text: str, subject: str, purpose: str | None) -> tuple[int, int, int] | None:
    """(line index, start, end) of the code inside its line, from the caller's fixed format."""
    if purpose not in _CODE_PURPOSES:
        return None
    lines = text.split("\n")
    if purpose in {"verification", "invitation"}:
        m = _NUMERIC_CODE_LINE.fullmatch(lines[0]) if lines else None
        # The subject mirrors the code in these mails; it confirms the line, never supplies it.
        if m and subject == f"Your DossierMD code: {m.group(1)}":
            return 0, m.start(1), m.end(1)
        return None
    hits = [(i, m) for i, ln in enumerate(lines) if (m := _SIGNIN_CODE_LINE.fullmatch(ln))]
    return (hits[0][0], hits[0][1].start(1), hits[0][1].end(1)) if len(hits) == 1 else None


# Markup is composed only of literal tags and ``markup_text`` values (the registered seam,
# ``tests/test_format_encoding_inventory.py``): a finished fragment is never interpolated into
# another, so nothing is escaped twice. Builders append flat pieces to a list and join it.


def _code_box(code: str) -> str:
    out: list[str] = []
    if len(code) > 10:  # sign-in code: wraps only between its 5-character groups
        font = "font-size:17px;letter-spacing:0.1em;"
        cls = "dm-code-long"
    else:
        # Spacing is CSS letter-spacing, not literal spaces: a copied code stays contiguous.
        font = (
            "font-size:32px;letter-spacing:0.3em;"
            if len(code) <= 6
            else "font-size:26px;letter-spacing:0.2em;"
        )
        cls = "dm-code"
    out.append(
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" width="100%" '
        'style="margin:4px 0 20px;"><tr>'
    )
    out.append(
        f'<td class="{markup_text(cls)}" align="center" '
        'bgcolor="#eef1f5" style="background:#eef1f5;color:#111827;border-radius:8px;'
        f"padding:16px 4px;font-family:{markup_text(_MONO)};{markup_text(font)}font-weight:700;"
        'line-height:1.3;">'
    )
    for i, group in enumerate(code.split("-") if len(code) > 10 else [code]):
        if i:
            out.append("-")
        out.append(f'<span style="white-space:nowrap;">{markup_text(group)}</span>')
    out.append("</td></tr></table>")
    return "".join(out)


def _button(url: str, label: str) -> str:
    # Padding sits on the <td>: Outlook ignores it on <a>; the anchor fills the cell.
    return (
        '<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
        'style="margin:8px 0 12px;"><tr><td class="dm-btn" align="center" bgcolor="#1d4ed8" '
        'style="background:#1d4ed8;border-radius:8px;padding:14px 28px;">'
        f'<a class="dm-btn" href="{markup_text(url)}" '
        f'style="display:block;font-family:{markup_text(_FONT)};'
        "font-size:16px;font-weight:700;color:#ffffff;text-decoration:none;"
        f'background:#1d4ed8;">{markup_text(label)}</a></td></tr></table>'
    )


def _cta(url: str) -> str:
    label = _CTA_LABELS.get(urlsplit(url).path, "Open DossierMD")
    # The button first, then the raw address so nothing is lost if the button fails.
    return (
        _button(url, label)
        + f'<p class="dm-muted" style="margin:0 0 20px;font-family:{markup_text(_FONT)};'
        'font-size:13px;line-height:1.5;color:#52606d;">If the button does not work, copy this '
        f'address into your browser:<br><a class="dm-link" href="{markup_text(url)}" '
        f'style="color:#1d4ed8;word-break:break-all;">{markup_text(url)}</a></p>'
    )


def render_html(
    subject: str, text: str, purpose: str | None = None, base_url: str | None = None
) -> str | None:
    """HTML twin of ``text``, or ``None`` when it would exceed ``MAX_HTML_BYTES``.

    ``base_url`` is the app's own origin (``web_base_url()``)."""
    text = text.strip()
    cta = _action_url(text, purpose, base_url)
    code_at = _code_line(text, subject, purpose)
    text_style = f"font-family:{_FONT};font-size:16px;line-height:1.55;color:#1f2933;"

    parts: list[str] = []
    chunk: list[str] = []

    def flush() -> None:
        if chunk:
            para = [f'<p class="dm-text" style="margin:0 0 16px;{markup_text(text_style)}">']
            for n, ln in enumerate(chunk):
                para.append("<br>" if n else "")
                para.append(markup_text(ln))
            para.append("</p>")
            parts.append("".join(para))
            chunk.clear()

    for i, line in enumerate(text.split("\n")):
        if cta is not None and line.strip() == cta:
            flush()
            parts.append(_cta(cta))  # the lone link line becomes the button + printed address
            cta = None  # one button only (a second copy of the same bytes stays text)
        elif code_at is not None and i == code_at[0]:
            lead = line[: code_at[1]].rstrip()  # cut by offsets: only the matched span goes
            chunk.append(lead + line[code_at[2] :])
            flush()
            parts.append(_code_box(line[code_at[1] : code_at[2]]))
        elif not line.strip():
            flush()
        else:
            chunk.append(line)
    flush()

    host = urlsplit(base_url).hostname if base_url else None
    sender = "Sent by DossierMD" + (f" ({host})" if host else "")
    why = _WHY.get(purpose or "", _WHY["ordinary"])
    footer = f"{sender}. You are receiving this because {why}"
    muted = f"font-family:{_FONT};font-size:13px;line-height:1.5;color:#52606d;"
    head = [
        "<!DOCTYPE html>\n"
        '<html lang="en" xmlns="http://www.w3.org/1999/xhtml">\n<head>\n'
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        '<meta name="supported-color-schemes" content="light dark">\n',
        f"<title>{markup_text(subject)}</title>\n<style>",
        _CSS,  # a literal constant of this module, never escaped (a <style> body is raw text)
        "</style>\n</head>\n"
        '<body class="dm-page" style="margin:0;padding:0;background:#f4f5f7;">\n'
        '<table role="presentation" class="dm-page" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" bgcolor="#f4f5f7" style="background:#f4f5f7;"><tr>'
        '<td align="center" style="padding:24px 16px;">\n'
        '<table role="presentation" class="dm-card" width="100%" cellpadding="0" cellspacing="0" '
        'border="0" bgcolor="#ffffff" style="max-width:600px;width:100%;background:#ffffff;'
        'border-radius:12px;"><tr><td style="padding:28px 24px;">\n',
        f'<p class="dm-text" style="margin:0 0 20px;font-family:{markup_text(_FONT)};'
        'font-size:20px;font-weight:700;letter-spacing:0.02em;color:#1f2933;">DossierMD</p>\n'
        f'<h1 class="dm-text" style="margin:0 0 16px;font-family:{markup_text(_FONT)};'
        f'font-size:22px;line-height:1.3;color:#1f2933;">{markup_text(subject)}</h1>\n',
    ]
    tail = [
        "\n</td></tr></table>\n"
        f'<p class="dm-muted" style="max-width:600px;margin:16px auto 0;{markup_text(muted)}">'
        f"{markup_text(footer)}</p>\n"
        "</td></tr></table>\n</body>\n</html>\n"
    ]
    doc = "".join([*head, "\n".join(parts), *tail])
    return doc if len(doc.encode()) <= MAX_HTML_BYTES else None
