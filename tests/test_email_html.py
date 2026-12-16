"""The HTML half of outbound mail (`app/services/email_html.py`, sent by `SMTPEmailSender`).

Every message stays plain text first: the text part must be byte-identical to what the caller
wrote, and the HTML part may only restyle it (same link bytes, same code, nothing extra).
"""

from __future__ import annotations

import re
from email.message import EmailMessage
from html.parser import HTMLParser

import pytest

from app.config import get_settings
from app.services import email as email_module
from app.services.email import capability_fragment
from app.services.email_html import MAX_HTML_BYTES, render_html

BASE = "https://app.example.test"
TOKEN = "synthetic+token/&?=é"
HOSTILE = "<script>alert(1)</script> \"Eve\" & 'Co'"

# (purpose, subject, text) — the shapes real callers build, one or more per MailPurpose.
SAMPLES = {
    "verification-code": (
        "verification",
        "Your DossierMD code: 123456",
        "Enter this code to verify your DossierMD email address: 123456\n\nOr open this link:\n"
        f"{BASE}/verify-email#{capability_fragment(TOKEN)}\n"
        "If you use the link, you'll be asked for the password you chose when you signed up.\n\n"
        "The code and link expire in 30 minutes. If this wasn't you, you can ignore this email.",
    ),
    "already-registered": (
        "verification",
        "You already have a DossierMD account",
        f"Someone — probably you — tried to create a DossierMD account.\n\nSign in: {BASE}/login\n"
        f"Forgot your password? {BASE}/forgot\n\nIf this wasn't you, you can ignore this email.",
    ),
    "signin-link": (
        "access",
        "Your DossierMD sign-in link",
        "Use this link or sign-in code within 30 minutes to try signing in.\n\n"
        f"{BASE}/login#{capability_fragment(TOKEN)}\n\n"
        "Sign-in code: 0A1B2-C3D4E-F5G6H-J7K8M-N9P0Q\n\n"
        "If you didn't request this, you can ignore this email.",
    ),
    "password-reset": (
        "inbox_reset",
        "Reset your DossierMD password",
        "We received a request to reset your DossierMD password.\n\nOpen this link to choose a "
        f"new one (valid for 30 minutes):\n{BASE}/reset#{capability_fragment(TOKEN)}\n\n"
        "If you didn't request this, you can ignore this email.",
    ),
    "invitation": (
        "invitation",
        f"You're invited to {HOSTILE} on DossierMD",
        f"{HOSTILE} invited you to join “{HOSTILE}” on DossierMD.\n\nOpen this link to create "
        f"your login and join:\n{BASE}/accept-invite#{capability_fragment(TOKEN)}"
        "&challenge_id=abc&mode=new\n\nThis invite expires in 7 days.",
    ),
    "share-link": (
        "sharing",
        "A document was shared with you",
        f"{HOSTILE} shared a document.\n\n{BASE}/share#{capability_fragment(TOKEN)}\n\n"
        "The sender will give you the password separately.\n\nThis link will expire.",
    ),
    "support-thread": (
        "ordinary",
        "Your support request",
        "An operator replied to your support request.\n\nView the conversation and reply here:\n"
        f"{BASE}/contact/thread#{capability_fragment(TOKEN)}\n\n"
        "You're receiving this because this address was entered on our contact form.",
    ),
    "gift": (
        "ordinary",
        "A gift for you",
        "Someone sent you a gift.\n\nA note with your gift:\n"
        '"Enjoy!"\n\n'
        f"Claim your gift in one click: {BASE}/gift#{capability_fragment(TOKEN)}\n"
        "(Sign in or create a free account when prompted.)\n\n"
        "Prefer a code? Your gift code is: ABCD-1234\nThe gift can be used once.",
    ),
    "security-notice": (
        "security",
        "Passkey added to DossierMD",
        "A passkey was added to your account. If this was you, no action is needed.",
    ),
    "erasure-notice": (
        "ordinary",
        "Your DossierMD account was deleted",
        "Your account is closed. Deletion finishes within minutes.",
    ),
    "secops-secured": (
        "secops",
        "We secured your DossierMD account",
        "We saw activity on your DossierMD account that may not be yours, so we stepped in.\n\n"
        "If you weren't expecting this, contact support.",
    ),
    "secops-deadman": (
        "secops",
        "DossierMD security monitoring has stopped",
        "The DossierMD security tick has not run for over five minutes, so detection is not "
        f"running. Check the worker.\n\n{BASE}/security/alerts",
    ),
}


NO_BUTTON = {
    "already-registered",
    "gift",
    "security-notice",
    "erasure-notice",
    "secops-secured",
    "secops-deadman",
}


class _Parse(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tags: list[tuple[str, dict[str, str | None]]] = []
        self.text: list[str] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))

    def handle_data(self, data):
        self.text.append(data)

    def all(self, name: str) -> list[dict[str, str | None]]:
        return [a for t, a in self.tags if t == name]


def _parsed(html: str) -> _Parse:
    p = _Parse()
    p.feed(html)
    return p


def _links(text: str) -> list[str]:
    return re.findall(r"https?://[^\s<>\"']+", text)


@pytest.mark.parametrize("name", SAMPLES)
def test_html_is_a_safe_restyle_of_the_text(name: str) -> None:
    purpose, subject, text = SAMPLES[name]
    html = render_html(subject, text, purpose, BASE)
    assert html is not None and len(html.encode()) < 20_000 < MAX_HTML_BYTES
    page = _parsed(html)

    # Nothing active, nothing remote.
    names = {t for t, _ in page.tags}
    assert not names & {"script", "img", "iframe", "link", "object", "embed", "form", "video"}
    assert "<script" not in html.lower() and "javascript:" not in html.lower()
    assert "@import" not in html and "url(" not in html and "src=" not in html
    assert re.search(r"<img[^>]*src\s*=\s*[\"']?http", html, re.I) is None
    for attrs in page.all("a"):
        assert (attrs["href"] or "").startswith(("http://", "https://"))
    assert page.all("html")[0]["lang"] == "en"
    assert page.all("meta")[1]["name"] == "viewport"
    assert len(page.all("style")) == 1 and "prefers-color-scheme: dark" in html
    assert "max-width:600px" in html

    # Exactly one heading, the subject; the wordmark and a footer reason are present.
    assert [t for t, _ in page.tags if t in {"h1", "h2", "h3"}] == ["h1"]
    body = "".join(page.text)
    assert "DossierMD" in body and "You are receiving this because" in body

    # Every anchor is a link that stands alone on a line of the text, byte-for-byte.
    own_lines = {ln.strip() for ln in text.split("\n")}
    hrefs = [a["href"] for a in page.all("a")]
    assert set(hrefs) <= own_lines
    buttons = [a for a in page.all("a") if "dm-btn" in (a.get("class") or "")]
    if name in NO_BUTTON:  # no link, or the link sits mid-sentence: text only, no anchor
        assert not hrefs
    else:
        assert len(buttons) == 1 and buttons[0]["href"] == _links(text)[0]
        assert _links(text)[0] in body  # the raw address is printed beside the button


def _code_cells(html: str) -> list[str]:
    return [
        re.sub(r"<[^>]+>", "", m)
        for m in re.findall(r'<td class="dm-code(?:-long)?"[^>]*>(.*?)</td>', html)
    ]


def test_verification_code_is_large_monospace_and_copy_friendly() -> None:
    purpose, subject, text = SAMPLES["verification-code"]
    html = render_html(subject, text, purpose, BASE)
    assert html is not None
    assert _code_cells(html) == ["123456"]  # contiguous: copies as one run of digits
    style = re.search(r'<td class="dm-code" align="center"[^>]*style="([^"]*)"', html)
    assert style
    assert "monospace" in style.group(1) and "letter-spacing" in style.group(1)
    assert int(re.search(r"font-size:(\d+)px", style.group(1)).group(1)) >= 28
    # It never wraps mid-code, and shrinks on a narrow screen.
    assert "white-space:nowrap" in html and "max-width:400px" in html
    # The sentence stops before the code instead of repeating it.
    assert "Enter this code to verify your DossierMD email address:</p>" in html
    assert "".join(_parsed(html).text).count("123456") == 3  # <title>, heading, box

    purpose, subject, text = SAMPLES["signin-link"]
    html = render_html(subject, text, purpose, BASE)
    assert html is not None and _code_cells(html) == ["0A1B2-C3D4E-F5G6H-J7K8M-N9P0Q"]
    # Sign-in code groups wrap only at their hyphens.
    assert html.count("white-space:nowrap") == 5


def test_button_padding_is_on_the_cell_for_outlook() -> None:
    purpose, subject, text = SAMPLES["password-reset"]
    html = render_html(subject, text, purpose, BASE)
    assert html is not None
    assert re.search(r'<td class="dm-btn"[^>]*style="[^"]*padding:14px 28px', html)
    anchor = re.search(r'<a class="dm-btn"[^>]*style="([^"]*)"', html)
    assert anchor and "padding" not in anchor.group(1) and "display:block" in anchor.group(1)


def test_hostile_names_are_escaped_everywhere() -> None:
    _, subject, text = SAMPLES["invitation"]
    html = render_html(subject, text, "invitation", BASE)
    assert html is not None
    assert "<script" not in html and "alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&quot;Eve&quot;" in html and "&#x27;Co&#x27;" in html
    # The parsed text round-trips to the original characters.
    assert HOSTILE in "".join(_parsed(html).text)


def test_oversized_text_falls_back_to_plain_only() -> None:
    assert MAX_HTML_BYTES <= 60_000
    assert render_html("s", "x " * MAX_HTML_BYTES, "ordinary", BASE) is None


def test_every_purpose_has_a_reason() -> None:
    from typing import get_args

    from app.services.email_budgets import MailPurpose
    from app.services.email_html import _WHY

    assert set(get_args(MailPurpose)) == set(_WHY)


@pytest.mark.parametrize("name", ["secops-secured", "secops-deadman"])
def test_secops_mail_states_its_own_reason_for_both_audiences(name: str) -> None:
    from app.services.email_html import _WHY

    purpose, subject, text = SAMPLES[name]
    html = render_html(subject, text, purpose, BASE)
    assert html is not None
    body = "".join(_parsed(html).text)
    # The operator digest, the dead-man mail and the patient's secured notice share one purpose,
    # so the reason must name both audiences and never fall back to the ordinary footer.
    assert _WHY["secops"] in body
    assert _WHY["ordinary"] not in body
    assert "operators" in _WHY["secops"] and "account" in _WHY["secops"]


def test_every_purpose_states_its_button_rule() -> None:
    from typing import get_args

    from app.services.email_budgets import MailPurpose
    from app.services.email_html import _BUTTON_LANDINGS

    assert set(_BUTTON_LANDINGS) == set(get_args(MailPurpose))
    assert _BUTTON_LANDINGS["secops"] == ()


def _send_via_smtp(monkeypatch, purpose: str, subject: str, text: str) -> EmailMessage:
    sent: list[EmailMessage] = []

    class Relay:
        delivery_uncertain = False

        def __init__(self, host, port, timeout):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def starttls(self, *, context):
            pass

        def login(self, *args):
            pass

        def send_message(self, message):
            sent.append(message)

    s = get_settings()
    monkeypatch.setattr(s, "web_base_url", BASE, raising=False)
    monkeypatch.setattr(email_module, "_SMTP", Relay)
    email_module.SMTPEmailSender(
        host="smtp.example.test",
        port=587,
        username="",
        password="",
        use_tls=True,
        from_addr="a@example.test",
    )._send_sync("b@example.test", subject, text, None, purpose)
    return sent[0]


@pytest.mark.parametrize("name", SAMPLES)
def test_smtp_message_is_multipart_alternative_with_unchanged_text(monkeypatch, name) -> None:
    purpose, subject, text = SAMPLES[name]
    msg = _send_via_smtp(monkeypatch, purpose, subject, text)
    assert msg["Subject"] == subject
    assert msg.get_content_type() == "multipart/alternative"
    plain, html = msg.get_payload()
    assert plain.get_content_type() == "text/plain" and html.get_content_type() == "text/html"

    baseline = EmailMessage()
    baseline.set_content(text)  # what the sender produced before HTML existed
    assert plain.get_content() == baseline.get_content()
    assert plain.get_payload(decode=True) == baseline.get_payload(decode=True)

    page = _parsed(html.get_content())
    if name not in NO_BUTTON:
        assert page.all("a")[0]["href"] == _links(text)[0]
    for code in re.findall(r"code: ([A-Z0-9-]{6,})", subject + "\n" + text):
        assert code in "".join(page.text)


def test_a_renderer_failure_still_sends_the_plain_text(monkeypatch) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("renderer bug")

    monkeypatch.setattr(email_module, "render_html", boom)
    msg = _send_via_smtp(monkeypatch, "ordinary", "s", "hello")
    assert msg.get_content_type() == "text/plain" and msg.get_content() == "hello\n"


# --- Adversarial: user-controlled strings sit in the text; only the true link may be clickable.

HOSTILE_PAYLOADS = {
    "login-link": f"Smith {BASE}/login#t=ATTACKER",
    "reset-link": f"{BASE}/reset#token=ATTACKER",
    "gift-link-own-line": f"x\n{BASE}/gift#token=ATTACKER\ny",
    "same-landing-own-line": "x\n" + BASE + "/{landing}#token=ATTACKER\ny",
    "fake-code": "Your DossierMD code: 482913 code: 123456",
    "fake-code-line": "x\nEnter this code to confirm: 482913\nSign-in code: 11111-22222-33333-44444-55555",
    "code-in-url": f"{BASE}/share#a=code:123456",
    "wrapped-link": f"({BASE}/login#t=ATTACKER).",
}
LANDING = {
    "verification": "verify-email",
    "access": "login",
    "inbox_reset": "reset",
    "invitation": "accept-invite",
    "sharing": "share",
    "ordinary": "contact/thread",
    "security": "login",
}
# One canonical text per MailPurpose.
CANONICAL = {
    "verification": "verification-code",
    "access": "signin-link",
    "inbox_reset": "password-reset",
    "invitation": "invitation",
    "sharing": "share-link",
    "security": "security-notice",
    "ordinary": "support-thread",
}


def _true_link(text: str) -> str | None:
    own = [ln.strip() for ln in text.split("\n") if ln.strip().startswith(BASE)]
    return own[0] if own else None


@pytest.mark.parametrize("payload", sorted(HOSTILE_PAYLOADS))
@pytest.mark.parametrize("purpose", sorted(CANONICAL))
def test_hostile_text_never_chooses_the_button_or_the_code(purpose: str, payload: str) -> None:
    _, subject, text = SAMPLES[CANONICAL[purpose]]
    evil = HOSTILE_PAYLOADS[payload].replace("{landing}", LANDING[purpose])
    # A name sits in the first sentence and often the subject; also try it as its own line.
    for hostile_subject, hostile_text in (
        (subject, evil + " " + text),
        (evil, text.replace("\n\n", "\n\n" + evil + "\n\n", 1)),
        (subject, text + "\n" + evil),
    ):
        html = render_html(hostile_subject, hostile_text, purpose, BASE)
        assert html is not None
        page = _parsed(html)
        hrefs = [a["href"] for a in page.all("a")]
        true = _true_link(text)
        assert not any("ATTACKER" in h for h in hrefs)
        buttons = [a for a in page.all("a") if "dm-btn" in (a.get("class") or "")]
        assert len(buttons) <= 1
        assert all(b["href"] == true for b in buttons)
        assert set(hrefs) <= {true}
        # A code box only ever shows the caller's own code.
        assert set(_code_cells(html)) <= {"123456", "0A1B2-C3D4E-F5G6H-J7K8M-N9P0Q"}
        if purpose not in ("verification", "invitation", "access"):
            assert _code_cells(html) == []


def test_share_email_with_a_code_shaped_display_name_has_no_code_box() -> None:
    subject = "Your DossierMD code: 482913"
    text = f"Your DossierMD code: 482913 shared a document.\n\n{BASE}/share#token=ok\n"
    html = render_html(subject, text, "sharing", BASE)
    assert html is not None and _code_cells(html) == []
    assert _parsed(html).all("a")[0]["href"] == f"{BASE}/share#token=ok"


def test_two_candidate_links_mean_no_button() -> None:
    text = f"Open:\n{BASE}/share#token=real\n\nNote from Eve:\n{BASE}/share#token=ATTACKER\n"
    html = render_html("s", text, "sharing", BASE)
    assert html is not None and not _parsed(html).all("a")


def test_link_must_stand_alone_with_exact_bytes() -> None:
    for line in (
        f"Claim your gift in one click: {BASE}/gift#token=t",  # gift mail: mid-sentence
        f"{BASE}/share#token=t.)",
        f"({BASE}/share#token=t)",
        f"\u201c{BASE}/share#token=t\u201d",
        f'{BASE}/share#token=t"',
    ):
        html = render_html("s", f"Intro\n\n{line}\n\nBye", "sharing", BASE)
        assert html is not None and not _parsed(html).all("a"), line
    # The exact line, even ending in a token character like "." or "~", is the button.
    for token_end in (".", "~", "_", "-"):
        link = f"{BASE}/share#token=abc{token_end}"
        html = render_html("s", f"Intro\n\n{link}\n\nBye", "sharing", BASE)
        assert html is not None and _parsed(html).all("a")[0]["href"] == link


def test_other_origins_and_non_capability_paths_get_no_button() -> None:
    for link in (
        "https://evil.example/share#token=t",
        f"{BASE}.evil.example/share#token=t",
        "https://app.example.test@evil.example/share#token=t",
        f"{BASE}/settings",
        f"{BASE}/login#token=t",  # a sign-in landing is not a share landing
    ):
        html = render_html("s", f"Intro\n\n{link}\n", "sharing", BASE)
        assert html is not None and not _parsed(html).all("a"), link


def test_code_removal_edits_only_the_matched_span() -> None:
    line = f"Enter this code to open {BASE}/verify-email#token=123456 or finish: 123456"
    html = render_html("Your DossierMD code: 123456", line, "verification", BASE)
    assert html is not None
    assert f"{BASE}/verify-email#token=123456 or finish:" in "".join(_parsed(html).text)
    assert _code_cells(html) == ["123456"]


def test_purpose_landings_match_the_capability_registry() -> None:
    from app.services.email import CAPABILITY_LANDINGS
    from app.services.email_html import _BUTTON_LANDINGS

    used = {k for keys in _BUTTON_LANDINGS.values() for k in keys}
    # Every capability has a purpose except the gift claim, whose link is mid-sentence.
    assert used | {"gift"} == set(CAPABILITY_LANDINGS)


@pytest.mark.parametrize("payload", sorted(HOSTILE_PAYLOADS))
def test_gift_note_cannot_choose_a_button(payload: str) -> None:
    purpose, subject, text = SAMPLES["gift"]
    evil = HOSTILE_PAYLOADS[payload].replace("{landing}", "contact/thread")
    for note in (evil, f"{BASE}/contact/thread#token=ATTACKER", f"{BASE}/gift#token=ATTACKER"):
        hostile = text.replace('"Enjoy!"', f'"{note}"')
        html = render_html(subject, hostile, purpose, BASE)
        assert html is not None and not _parsed(html).all("a"), note
