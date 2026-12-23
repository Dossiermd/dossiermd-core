"""Patient copy must describe audited service decryption truthfully."""

import html
import re
import unicodedata
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
CLIENT_ROOTS = (
    "web/src",
    "shared/src",
    "android/app/src/main",
    "ios/DossierMD",
    "viewer/src",
)
FAMILY_SENTENCE = "Your medical data is encrypted with a key unique to your family."
SERVICE_EXPLANATION = (
    "DossierMD's service can decrypt data to run features you use. "
    "Access goes through an audited boundary. "
    "Keep-private items are excluded from sharing and the assistant."
)
SECURITY_EXPLANATION = (
    f"{FAMILY_SENTENCE} {SERVICE_EXPLANATION} "
    "Your recovery phrase is a last-resort way to restore access."
)

# These are clauses, never exemptions for a surrounding line, string or file.
NEGATIVE_CLAUSES = re.compile(
    r"\bnot (?:end-to-end encrypted|end to end encrypted|end-to-end encryption"
    r"|end to end encryption|e2ee|zero-knowledge|zero knowledge)\b"
)
SUBJECT = r"(?:you|your family(?: unit)?(?:'s)?(?: members)?)"
CLAUSE_GAP = r"[^.;!?{}<>]*?"
OWNERSHIP = r"(?:holds?|have|has|controls?|owns?)"
E2E = r"\b(?:end[- ]to[- ]end|e2e)\b(?!\s+(?:tests?|testing)\b)"
ENCRYPTION = r"\bencrypt\w*\b"
CLAIMS = re.compile(
    rf"{E2E}{CLAUSE_GAP}{ENCRYPTION}|{ENCRYPTION}{CLAUSE_GAP}{E2E}|\be2ee\b"
    rf"|\bonly {SUBJECT}\b{CLAUSE_GAP}\b{OWNERSHIP}\b{CLAUSE_GAP}\bkeys?\b"
    rf"|\bkeys?\s+(?:that\s+)?only\b{CLAUSE_GAP}\b{OWNERSHIP}\b"
    rf"|\bonly {SUBJECT}\b{CLAUSE_GAP}\b(?:can|(?:are|is) able to)\s+(?:decrypt|read|access)\b"
    r"|\bzero[- ]knowledge\b"
    r"|\bwe (?:can't|cannot) read your (?:medical )?(?:records?|data)\b"
)


def normalise_source(source: str) -> str:
    source = source.replace('"""', '"')
    # One JSX comment expression; its body stops at the first "*/", so code between two
    # separate block comments is never erased.
    source = re.sub(r"\{\s*/\*(?:(?!\*/).)*\*/\s*\}", "", source, flags=re.DOTALL)
    # Inline only literal template bodies; dynamic bodies keep their brace separator.
    source = re.sub(r"\$\{\s*([\"'])((?:\\.|(?!\1)[^\\])*)\1\s*\}", r"\2", source)
    # Decode the two client Unicode escape forms inside quoted literals only.
    source = re.sub(
        r"([\"'`])(?:\\.|(?!\1)[^\\])*\1",
        lambda literal: re.sub(
            r"\\u(?:([0-9a-fA-F]{4})|\{([0-9a-fA-F]{1,6})\})",
            lambda escape: chr(int(escape[1] or escape[2], 16)),
            literal[0],
        ),
        source,
        flags=re.DOTALL,
    )
    source = html.unescape(source).translate(str.maketrans({"\u2018": "'", "\u2019": "'"}))
    source = "".join(
        "-" if unicodedata.category(char) == "Pd" or char in "\u00ad\u2212" else char
        for char in source
    )
    # Kotlin/Swift/JS concatenation and adjacent JSX string expressions.
    source = re.sub(r"([\"'`])\s*(?:\+|\}\s*\{)\s*([\"'`])", "", source)
    source = re.sub(
        r"\{\s*([\"'`])((?:(?!\1).)*?)\1\s*\}",
        lambda match: match[2],
        source,
        flags=re.DOTALL,
    )
    source = re.sub(r"\\[nrt]", " ", source)
    source = re.sub(r"\bend\s*-\s*to\s*-\s*end\b", "end-to-end", source, flags=re.IGNORECASE)
    return " ".join(source.casefold().split())


def unsupported_claims(source: str) -> list[str]:
    normalised = normalise_source(source)
    # An exact job-responsibility phrase, not an encryption guarantee.
    normalised = re.sub(r"\bown the encrypted record path end to end\b", " ", normalised)
    # Help keyword arrays/listOf may contain this exact bare search term, not assertions.
    normalised = re.sub(
        r"\bkeywords\s*(?::\s*\[[^\]]*\]|=\s*listof\([^)]*\))",
        lambda keywords: re.sub(r"([\"'])zero[- ]knowledge\1", " ", keywords[0]),
        normalised,
    )
    # Scan attributes as well as text interrupted by JSX/HTML formatting tags.
    streams = (
        normalise_source(re.sub(r"<[^>]+>", "", normalised)),
        *re.findall(r"<[^>]+>", normalised),
    )
    return sorted(
        {
            match[0]
            for stream in streams
            for match in CLAIMS.finditer(NEGATIVE_CLAUSES.sub(" ", stream))
        }
    )


@pytest.mark.parametrize(
    "source",
    [
        "Your data is end-to-end encrypted",
        "End to end encryption protects your records",
        "E2EE",
        "E2E encryption",
        "Your records are E2E encrypted",
        "Your data is encrypted end-to-end",
        "Encryption protects your records E2E",
        "End-to-end protection for encrypted records",
        "END\u2011TO\u2011END\nENCRYPTED",
        "End\u2013to\u2013end encrypted",
        "End-\n to-end encrypted",
        "Only you hold the key",
        "Only you have your encryption key",
        "Only you control the keys",
        "Only your family unit holds the key",
        "Only your family has the key",
        "A key only your family holds",
        "A key that only you control",
        "Only you can decrypt your records",
        "Only you are able to decrypt your records",
        "Only you and family members you invite, including the people you choose to care for your records over many years, can decrypt your records",
        "Only your family can read encrypted records",
        'Text("End-to-" +\n "end encrypted")',
        'Text("End-to-end\\nencrypted")',
        'Text("Only your family " +\n "holds your key")',
        'Text("Only you can " +\n "decrypt")',
        '<p>Only you{" "}hold the key</p>',
        '<p>{"End-to-end "}\n{"encrypted"}</p>',
        "<p>End-to-<strong>end encrypted</strong></p>",
        '<Link title="End-to-end encrypted">Encrypted</Link>',
        '<Link aria-label={"Only you " + "hold the key"} />',
        "<p>not <strong>end-to-end encrypted</strong>; only you hold the key</p>",
        '<Link aria-label="only you hold the key">not E2EE</Link>',
        "DossierMD\u2019s records are end-to-end encrypted",
        "Only your family\u2019s members hold the key",
        "not end-to-end encrypted; only you hold the key",
        "not end-to-end encrypted; end-to-end encryption",
        "not E2EE; only you can decrypt",
        "not end to end encrypted; E2EE",
        '"not E2EE; " +\n "only your family holds the key"',
        "not end-to-end encryptedly",
        "Own the encrypted record path end to end; your data is end-to-end encrypted.",
    ],
)
def test_rejects_unsupported_claims(source: str):
    assert unsupported_claims(source)


@pytest.mark.parametrize(
    "source",
    [
        'Text("""End-to-""" + """end encrypted""")',
        'Text("""\nEnd-to-\n""" + """\nend encrypted\n""")',
        '<p>{`End-to-${"end"} encrypted`}</p>',
        "<p>{`End-to-${'end'} encrypted`}</p>",
        "<p>End-to-{/* wrap */}end encrypted</p>",
        'const card = {\n  /* header */\n  title: "Your data is end-to-end encrypted",\n  /* footer */\n};',
    ],
    ids=[
        "kotlin-raw",
        "swift-multiline",
        "template-double",
        "template-single",
        "jsx-comment",
        "block-comments-around-code",
    ],
)
def test_rejects_literal_reconstruction_bypasses(source: str):
    assert unsupported_claims(source)


@pytest.mark.parametrize(
    "source",
    [
        r'Text("End\u2011to\u2011end encrypted")',
        r"<p>{`End\u2011to\u2011end encrypted`}</p>",
        r'Text("End\u{2011}to\u{2011}end encrypted")',
        r"<p>{`End\u{2011}to\u{2011}end encrypted`}</p>",
        r'Text("\u0045nd-to-end encrypted")',
    ],
    ids=["kotlin-unicode", "js-unicode", "swift-unicode", "js-braced-unicode", "escaped-letter"],
)
def test_rejects_unicode_escape_bypasses(source: str):
    assert unsupported_claims(source)


@pytest.mark.parametrize(
    "source",
    [
        "Your medical data has zero-knowledge encryption.",
        "We can't read your record.",
        "we cannot read your data",
        "Not E2EE; your medical data has zero-knowledge encryption.",
        "Not E2EE; we can't read your record.",
        "Not E2EE; we cannot read your data",
        'title="Zero-knowledge, explained without the math"',
        'keywords: ["zero knowledge", "Your data has zero-knowledge encryption"]',
        'keywords = listOf("zero knowledge", "we cannot read your data")',
        'keywords: ["zero knowledge"], summary: "We can\'t read your record."',
        "not zero-knowledge; zero-knowledge encryption",
        "not end-to-end encryption; we cannot read your data",
    ],
)
def test_rejects_zero_knowledge_claims(source: str):
    assert unsupported_claims(source)


@pytest.mark.parametrize(
    "source",
    [
        "not end-to-end encrypted",
        "not end to end encrypted",
        "not E2EE",
        "NOT END\u2011TO\u2011END\nENCRYPTED",
        "DossierMD\u2019s service is not end-to-end encrypted.",
        'Text("not end-to-" +\n "end encrypted")',
        "<p>not <strong>end-to-end encrypted</strong></p>",
        "// end-to-end tests",
        "/* End-to-end tests use encrypted fixtures. */",
        "// Encrypted backups have end-to-end tests.",
        "fun end_to_end_tests() {}",
        'it("runs end-to-end tests", () => {})',
        "E2E tests use encryption",
        "Your medical data is encrypted with a key unique to your family.",
        "DossierMD's service can decrypt data to run features you use.",
        "Only you can open this journal in the app.",
        "Anyone in your family can read your entries. Only you can write them.",
        "The master key only wraps family keys.",
        "Tier 1 is only decrypted through an audited path.",
        'keywords: ["encryption", "zero knowledge", "security"]',
        "<p>{`End-to-${word}end encrypted`}</p>",
        "<p>{`Only you ${subject} can decrypt`}</p>",
        r'Text("not end\u2011to\u2011end encrypted")',
        r'Text("not end\u{2011}to\u{2011}end encrypted")',
        "Because our architecture is not zero-knowledge",
        "this is not end-to-end encryption",
        "not end to end encryption",
        "not zero knowledge",
        'keywords: ["encryption", "AES", "key", "envelope", "DEK", "privacy", "zero knowledge", "security"]',
        'keywords = listOf("encryption", "AES", "key", "envelope", "DEK", "privacy", "zero knowledge", "security")',
        "We cannot read them back to you.",
        'summary: "Own the encrypted record path end to end."',
    ],
)
def test_accepts_truthful_copy_and_software_terms(source: str):
    assert unsupported_claims(source) == []


def claims_under(client_roots) -> list[str]:
    """Every unsupported claim in the text files under ``client_roots``, as ``path: claim``."""
    failures = []
    for client_root in client_roots:
        directory = ROOT / client_root
        assert directory.is_dir(), f"Missing client source root: {client_root}"
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            try:
                source = path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                continue  # Image/font assets are not UTF-8 sources.
            for claim in unsupported_claims(source):
                failures.append(f"{path.relative_to(ROOT)}: {claim}")
    return failures


def test_client_sources_have_no_unsupported_encryption_claims():
    failures = claims_under(CLIENT_ROOTS)
    assert not failures, "Unsupported encryption claims:\n" + "\n".join(failures)


@pytest.mark.parametrize(
    "path",
    [
        "android/app/src/main/java/com/dossiermd/ui/Screens.kt",
        "ios/DossierMD/Screens/SecurityScreen.swift",
    ],
)
def test_native_security_cards_explain_service_access(path: str):
    source = normalise_source((ROOT / path).read_text(encoding="utf-8"))
    assert SECURITY_EXPLANATION.casefold() in source
    assert "check your recovery phrase" in source


def test_ios_server_step_has_truthful_visible_copy_and_accessible_explanation():
    source = normalise_source(
        (ROOT / "ios/DossierMD/Screens/OwnServerSheet.swift").read_text(encoding="utf-8")
    )
    assert 'text("encrypted with a key unique to your family")' in source
    assert f'.accessibilityhint("{SERVICE_EXPLANATION.casefold()}")' in source


@pytest.mark.parametrize(
    ("path", "occurrences"),
    [
        ("web/src/pages/CareTeamPage.tsx", 1),
        ("web/src/components/insurance/InsuranceDialogParts.tsx", 1),
        ("shared/src/help/content/reminders-calendar.tsx", 1),
        ("android/app/src/main/java/com/dossiermd/ui/CareTeamScreen.kt", 1),
        ("android/app/src/main/java/com/dossiermd/ui/InsuranceScreen.kt", 3),
        ("android/app/src/main/java/com/dossiermd/ui/help/HelpContent.kt", 1),
        ("ios/DossierMD/Screens/CareTeamScreen.swift", 1),
        ("ios/DossierMD/Screens/InsuranceDialogs.swift", 3),
        ("ios/DossierMD/Help/HelpContentB.swift", 1),
    ],
)
def test_additional_surfaces_use_truthful_family_key_copy(path: str, occurrences: int):
    source = normalise_source((ROOT / path).read_text(encoding="utf-8"))
    assert source.count(FAMILY_SENTENCE.casefold()) == occurrences
