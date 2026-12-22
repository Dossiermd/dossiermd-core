"""The "Create your account" help quotes the hosted policy's own words — on web, Android AND iOS.

The help center ships three copies of the article (``shared/src/help/content/getting-started.tsx``,
Android ``ui/help/HelpContent.kt``, iOS ``Help/HelpContent.swift``), and each quotes the three
confirmations the sign-up form shows. Those statements come from
``app/services/account_acceptance.current_account_policy()``, so a wording change there must reach
the help on every platform, or the article tells people to look for a checkbox that isn't there.
A static scan, like ``tests/test_regimen_help_copy.py``. It checks the hosted defaults: a
self-hoster's ``DM_ACCOUNT_POLICY_CONTROLLER`` changes the consent wording on their instance only.
"""

from __future__ import annotations

import json
import pathlib
import re

import pytest

from app.config import Settings, get_settings
from app.services.account_acceptance import current_account_policy

_ROOT = pathlib.Path(__file__).resolve().parents[1]

_SOURCES = {
    "web": "shared/src/help/content/getting-started.tsx",
    "android": "android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",
    "ios": "ios/DossierMD/Help/HelpContent.swift",
}


def _text(path: str) -> str:
    """Source text with JSX spacers and line wrapping folded away, so a statement wrapped
    across lines (or split by `{" "}`) still reads as one sentence."""
    raw = (_ROOT / path).read_text().replace('{" "}', " ")
    return re.sub(r"\s+", " ", raw)


@pytest.mark.parametrize("platform", sorted(_SOURCES))
def test_help_quotes_every_signup_confirmation(platform: str, monkeypatch) -> None:
    # The hosted defaults, whatever a local .env sets (a self-hoster's controller name would
    # otherwise fail this). Android's TwinLogicTest pins cross-platform parity; this pins the
    # help to the backend's wording.
    default = Settings.model_fields["account_policy_controller"].default
    monkeypatch.setattr(get_settings(), "account_policy_controller", default)
    policy = current_account_policy()
    text = _text(_SOURCES[platform])
    for statement in (
        policy.age_statement,
        policy.terms_statement,
        policy.health_consent_statement,
    ):
        assert statement in text, f"{platform} help is missing: {statement!r}"


_API_SOURCES = {
    "web": "shared/src/help/content/settings-account.tsx",
    "android": "android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt",
    "ios": "ios/DossierMD/Help/HelpContentB.swift",
}
_API_CREATION = (
    "Creating a key asks for your current password and, if two-factor authentication is on, "
    "a code from your app or a recovery code."
)
_API_SAFETY = (
    "Treat a key like a password: it grants exactly the access you chose, to your family's data, "
    "until it expires or you revoke it. Revoke a key in Settings → Advanced → Developer on the web, "
    "or Settings → Advanced → API keys on Android or iOS, and it stops working immediately. "
    "You can also check each key's recent request count there. Password change, password reset, "
    "account recovery, email change and account closure revoke every API key automatically. "
    '"Sign out everywhere" keeps API keys active; revoke them in those settings.'
)


def _api_paragraph(platform: str, heading: str) -> str:
    source = (_ROOT / _API_SOURCES[platform]).read_text().split('"using-the-api"', 1)[1]
    if platform == "web":
        section = source.split(f"<h2>{heading}</h2>", 1)[1]
        paragraph = re.search(r"<p>\s*(.*?)\s*</p>", section, re.DOTALL).group(1)
        if paragraph.startswith("{"):
            return json.loads(paragraph.strip("{} \n"))
        return re.sub(r"\s+", " ", paragraph).strip()
    section = source.split(f'Heading("{heading}")', 1)[1]
    paragraph = re.search(r"\.Para\(\s*(.*?)\s*\)\s*,", section, re.DOTALL).group(1)
    return "".join(json.loads(piece) for piece in re.findall(r'"(?:[^"\\]|\\.)*"', paragraph))


@pytest.mark.parametrize("platform", sorted(_API_SOURCES))
@pytest.mark.parametrize(
    "heading,expected", [("Creating a key", _API_CREATION), ("Staying safe", _API_SAFETY)]
)
def test_api_help_step_up_and_safety_are_identical(
    platform: str, heading: str, expected: str
) -> None:
    assert _api_paragraph(platform, heading) == expected


_API_ASSISTANTS = (
    'The same events disconnect every AI assistant as well. "Sign out everywhere" leaves '
    "AI assistants connected too."
)


# Each platform's article delimiter: JSX/Swift `slug: "…"`, Kotlin `slug = "…"`.
_SLUG = {"web": 'slug: "', "android": 'slug = "', "ios": 'slug: "'}


def _article(platform: str, slug: str) -> str:
    """One article's raw source: from its slug to the next article's slug."""
    marker = _SLUG[platform]
    source = (_ROOT / _API_SOURCES[platform]).read_text()
    return source.split(f'{marker}{slug}"', 1)[1].split(marker, 1)[0]


# The PAT sweep (`revoke_all_for_user`) also ends AI-assistant connections, so
# the API help says so, on every platform.
@pytest.mark.parametrize("platform", sorted(_API_SOURCES))
def test_api_help_says_the_sweep_disconnects_ai_assistants(platform: str) -> None:
    article = _article(platform, "using-the-api")
    assert json.dumps(_API_ASSISTANTS, ensure_ascii=False) in article


_ASSISTANT_PROVENANCE = (
    "Readings it adds are labelled Assistant, with the assistant's name. Doses and calendar "
    "entries it adds carry no such label, so they look like ones you added yourself."
)


# Only a measurement carries source=assistant plus the assistant's name;
# dose intakes show no source and calendar events carry none (app/mcp_patient/writes.py).
@pytest.mark.parametrize("platform", sorted(_API_SOURCES))
def test_ai_assistants_help_is_accurate_about_provenance(platform: str) -> None:
    if platform == "web":
        article = _text(_API_SOURCES[platform]).split('slug: "ai-assistants"', 1)[1]
        assert _ASSISTANT_PROVENANCE in article
    else:
        article = _article(platform, "ai-assistants")
        assert json.dumps(_ASSISTANT_PROVENANCE, ensure_ascii=False)[1:-1] in article
    assert "Entries it adds are labelled" not in article


# The `ai-assistants` article's prose, block by block, verbatim from
# shared/src/help/content/settings-account.tsx (the web article is the reference).
_AI_ASSISTANTS_BLOCKS = [
    "An AI assistant such as Claude or ChatGPT can read your family's health records and answer "
    "questions about them. If you allow it, it can also add readings, doses and calendar entries. "
    "Connect one from Settings → Advanced → AI assistants. If you don't see it there, it is "
    "switched off on your server.",
    "Connect Claude or ChatGPT",
    "Copy the connection address from the AI assistants page.",
    "In Claude or ChatGPT, add a custom connector and paste the address.",
    "DossierMD opens and asks you to sign in if you aren't already. Pick the family and choose "
    "Read only or Read and add entries. Read only is chosen for you.",
    "Select Allow, and you're sent back to the assistant.",
    "Connect Claude on your computer",
    "Claude on your computer connects with a token instead of signing in. On the AI assistants "
    "page, select Create a token, give it a name, and choose its access and when it expires. The "
    "token is shown once, with a ready-made command and a ready-made settings block to copy. The "
    "settings block runs the small DossierMD bridge script (dossiermd_mcp_bridge.py): save the "
    "script on your computer and put its location in the settings block. Treat a token like a "
    "password.",
    "What an assistant can see",
    "An assistant can read the people in the family you connected and their measurements, lab "
    "results, conditions and other records, medications, calendar, sleep and exercise, and the "
    "names of their documents (not what's inside them). Private items are never shared. Cycle "
    "tracking, the journal, genetics and insurance are not available to assistants in this "
    "version.",
    "Adding entries",
    "With Read and add entries, an assistant can add one reading, one dose or one calendar entry "
    "at a time. It shows you exactly what it wants to add first, and adds nothing until you "
    "confirm. It can't change or delete anything. " + _ASSISTANT_PROVENANCE + " If you can only "
    "view a family's records, an assistant you connect can only read.",
    "Where your data goes",
    "Before you allow an assistant, DossierMD shows where your data will be sent, for example "
    "claude.ai. That is the address of the service the assistant runs on: everything the "
    'assistant reads goes there. On the AI assistants page, a connection may say "Data goes to" '
    "followed by that address. Once your data is there, that service's own terms apply to it, "
    "and DossierMD can't take it back.",
    "Disconnecting",
    "Select Disconnect next to a connection on the AI assistants page and it stops working at "
    "once. If you sign in to the same assistant more than once, each sign-in is its own "
    "connection with its own access: disconnect the ones you no longer use. A token also stops "
    "when it expires. Changing or resetting your password, account recovery, changing your email "
    'address and closing your account disconnect every assistant automatically. "Sign out '
    "everywhere\" doesn't: disconnect them on the AI assistants page.",
    "Open AI assistants",
]


_AI_ASSISTANTS_TITLE = "AI assistants"
_AI_ASSISTANTS_SUMMARY = (
    "Connect Claude or ChatGPT to your family's records: what it can see, how adding entries "
    "works, and how to disconnect."
)


# The article's title and summary (what search and the category list show) are
# part of the copy twin too. JSX/Swift write `title: "…"`, Kotlin `title = "…"`.
@pytest.mark.parametrize("platform", sorted(_API_SOURCES))
def test_ai_assistants_article_title_and_summary_match(platform: str) -> None:
    article = _article(platform, "ai-assistants")
    for field, value in (("title", _AI_ASSISTANTS_TITLE), ("summary", _AI_ASSISTANTS_SUMMARY)):
        literal = re.escape(json.dumps(value, ensure_ascii=False))
        assert re.search(rf"\b{field}\s*[:=]\s*{literal}", article), f"{platform} {field} drifted"


def _web_prose(article: str) -> str:
    """The JSX article as the reader sees it: tags dropped, whitespace folded."""
    article = article.replace('{" "}', " ")
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", "", article))


# The article is a copy twin — web settings-account.tsx ↔ Android HelpContent.kt ↔
# iOS HelpContentB.swift. Each native block is ONE string literal, in the web's order.
@pytest.mark.parametrize("platform", sorted(_API_SOURCES))
def test_ai_assistants_article_is_identical_on_every_platform(platform: str) -> None:
    article = _article(platform, "ai-assistants")
    if platform == "web":
        text = _web_prose(article)
        needles = _AI_ASSISTANTS_BLOCKS
    else:
        text = article
        needles = [json.dumps(block, ensure_ascii=False) for block in _AI_ASSISTANTS_BLOCKS]
    position = 0
    for needle in needles:
        found = text.find(needle, position)
        assert found >= 0, f"{platform} ai-assistants help is missing or out of order: {needle!r}"
        position = found + len(needle)
