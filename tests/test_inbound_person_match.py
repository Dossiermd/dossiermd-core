# tests/test_inbound_person_match.py
"""Email in: whose letter is this? (deterministic person suggestion)."""

from __future__ import annotations

import datetime
import uuid
from collections.abc import Sequence

import pytest

from app.services.inbound_mail import person_match
from app.services.inbound_mail.person_match import normalize, score_member, suggest_person
from app.services.inbound_mail.types import MemberRef, Suggestion

OWNER = uuid.uuid4()
MAYA = MemberRef(uuid.uuid4(), "Maya Smith", datetime.date(1988, 4, 3), OWNER)
LEO = MemberRef(uuid.uuid4(), "Leo Smith", datetime.date(2019, 3, 4), None)
IVY = MemberRef(uuid.uuid4(), "Ivy Smith", None, None)
FAMILY = [MAYA, LEO, IVY]


def _suggest(text: str, members: Sequence[MemberRef] = FAMILY) -> Suggestion:
    return suggest_person([text], members, OWNER)


def test_default_is_the_owner_with_no_reason() -> None:
    assert _suggest("Your results are ready.") == Suggestion(MAYA.id, None)


def test_labelled_full_name_suggests_the_child() -> None:
    assert _suggest("Patient: Leo Smith\nResults attached.") == Suggestion(
        LEO.id, "Name matches Leo"
    )


def test_reversed_full_name_counts() -> None:
    assert _suggest("PATIENT: SMITH, LEO").member_id == LEO.id


def test_date_of_birth_alone_suggests() -> None:
    assert _suggest("DOB 04/03/2019") == Suggestion(LEO.id, "Date of birth matches Leo")
    assert _suggest("Born March 4, 2019").member_id == LEO.id


def test_name_and_date_of_birth() -> None:
    assert _suggest("Patient: Leo Smith, DOB 2019-03-04") == Suggestion(
        LEO.id, "Name and date of birth match Leo"
    )


def test_an_unlabelled_greeting_is_not_enough() -> None:
    assert _suggest("Dear Leo Smith, please find attached.") == Suggestion(MAYA.id, None)


def test_owner_named_as_strongly_keeps_the_owner() -> None:
    text = "Patient: Leo Smith\nPatient: Maya Smith"
    assert _suggest(text) == Suggestion(MAYA.id, None)


def test_surname_and_initial_scores_one_plus_label() -> None:
    text = normalize("Patient: Smith, L.")
    assert score_member(text, LEO) == (2, True, False)
    assert _suggest("Patient: Smith, L.") == Suggestion(MAYA.id, None)


def test_single_token_name_needs_a_label() -> None:
    """A name that is also a word is not a match on its own."""
    al = MemberRef(uuid.uuid4(), "Al", None, None)
    members = [MAYA, al]
    assert _suggest("Dear Al, your results are attached.", members) == Suggestion(MAYA.id, None)
    assert _suggest("Patient name: Al", members) == Suggestion(al.id, "Name matches Al")


def test_month_name_is_not_a_person() -> None:
    """A letter dated '12 May 2026' must not be filed to a person called May."""
    may = MemberRef(uuid.uuid4(), "May", None, None)
    members = [MAYA, may]
    assert _suggest("Letter dated 12 May 2026", members) == Suggestion(MAYA.id, None)
    assert _suggest("Date of birth: 12 May 2016", members) == Suggestion(MAYA.id, None)
    assert _suggest("Name: May\nClinic letter", members).member_id == may.id


def test_accents_and_case_are_ignored_and_the_reason_keeps_the_stored_name() -> None:
    chloe = MemberRef(uuid.uuid4(), "Chloé Dubois", None, None)
    assert _suggest("PATIENT: CHLOE DUBOIS", [MAYA, chloe]) == Suggestion(
        chloe.id, "Name matches Chloé"
    )


def test_a_tie_between_two_others_keeps_the_owner() -> None:
    assert _suggest("Patient: Leo Smith\nPatient: Ivy Smith") == Suggestion(MAYA.id, None)


def test_no_owner_person_means_no_default() -> None:
    assert suggest_person(["nothing here"], [LEO, IVY], OWNER) == Suggestion(None, None)
    assert suggest_person(["Patient: Leo Smith"], [LEO, IVY], OWNER).member_id == LEO.id


def test_texts_are_joined() -> None:
    assert (
        suggest_person(["Covering note", "Patient: Leo Smith"], FAMILY, OWNER).member_id == LEO.id
    )


def test_normalize() -> None:
    assert normalize("  Chloé\tDUBOIS \n ") == "chloe dubois"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("No identifying information", (0, False, False)),
        ("Leo Smith", (2, True, False)),
        ("Smith, Leo", (2, True, False)),
        ("Patient: Leo Smith", (3, True, False)),
        ("L. Smith", (1, True, False)),
        ("Patient: L Smith", (2, True, False)),
        ("Smith, L.", (1, True, False)),
        ("Smith", (0, False, False)),
        ("DOB: 2019-03-04", (3, False, True)),
        ("Leo Smith, born 2019-03-04", (5, True, True)),
        ("Patient: Leo Smith, DOB: 2019-03-04", (6, True, True)),
        ("Patient: Leo Smith. Patient: Leo Smith.", (3, True, False)),
    ],
)
def test_score_evidence_is_counted_once(text: str, expected: tuple[int, bool, bool]) -> None:
    assert score_member(normalize(text), LEO) == expected


@pytest.mark.parametrize("label", ["patient", "name", "re:", "dob", "date of birth"])
def test_each_contract_label_adds_name_evidence(label: str) -> None:
    assert _suggest(f"{label} Leo Smith") == Suggestion(LEO.id, "Name matches Leo")


@pytest.mark.parametrize("distance", [40, 41])
def test_label_window_has_an_inclusive_boundary(distance: int) -> None:
    text = "patient" + ":" * distance + "Leo Smith"
    expected = (
        Suggestion(LEO.id, "Name matches Leo") if distance == 40 else Suggestion(MAYA.id, None)
    )
    assert _suggest(text) == expected


@pytest.mark.parametrize(
    "text", ["Leo Smith: patient", "outpatient Leo Smith", "username Leo Smith"]
)
def test_a_label_must_precede_the_name_and_be_a_whole_word(text: str) -> None:
    assert _suggest(text) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize(
    "date_text",
    [
        "04/03/2019",
        "4/3/2019",
        "03/04/2019",
        "3/4/2019",
        "2019-03-04",
        "04.03.2019",
        "04-03-2019",
        "4 March 2019",
        "04 March 2019",
        "4 Mar 2019",
        "04 Mar 2019",
        "March 4, 2019",
        "Mar 4, 2019",
        "4-Mar-2019",
    ],
)
def test_common_date_of_birth_formats(date_text: str) -> None:
    assert _suggest(f"Born {date_text}") == Suggestion(LEO.id, "Date of birth matches Leo")


@pytest.mark.parametrize("date_text", ["12019-03-04", "2019-03-041", "14/03/2019", "04/03/20190"])
def test_date_of_birth_does_not_match_inside_another_date_or_number(date_text: str) -> None:
    assert _suggest(f"DOB: {date_text}") == Suggestion(MAYA.id, None)


def test_one_point_lead_over_owner_is_not_enough() -> None:
    assert _suggest("Dear Maya Smith. Patient: Leo Smith") == Suggestion(MAYA.id, None)


def test_two_point_lead_over_owner_is_enough() -> None:
    assert _suggest("Patient: Maya Smith. Leo Smith born 2019-03-04") == Suggestion(
        LEO.id, "Name and date of birth match Leo"
    )


def test_ambiguous_numeric_birth_dates_keep_the_owner() -> None:
    other = MemberRef(uuid.uuid4(), "Sam Jones", datetime.date(2019, 4, 3), None)
    assert _suggest("DOB: 04/03/2019", [MAYA, LEO, other]) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize("members", [FAMILY, [IVY, LEO, MAYA]])
def test_stronger_evidence_wins_independently_of_candidate_order(
    members: Sequence[MemberRef],
) -> None:
    assert _suggest(
        "Patient: Leo Smith. Patient: Ivy Smith. DOB: 2019-03-04", members
    ) == Suggestion(LEO.id, "Name and date of birth match Leo")


def test_empty_inputs_and_no_members_have_no_invented_default() -> None:
    assert suggest_person([], FAMILY, OWNER) == Suggestion(MAYA.id, None)
    assert suggest_person([""], [], OWNER) == Suggestion(None, None)


@pytest.mark.parametrize("text", ["Patient: Leona Smith", "Patient: Leo Smithson"])
def test_full_names_are_whole_tokens(text: str) -> None:
    assert _suggest(text) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize(
    "text",
    [
        "Date of birth: 12 \u200bMay\u200b 2026",
        "Date of birth: 12-May-2026",
        "Date of birth: 12/May/2026",
        "Date of birth: May.12.2026",
        "Date of birth: 12\u2013May\u20132026",
        "Date of birth: 12\u2011May\u20112026",
        "Date of birth: 12\uff0fMay\uff0f2026",
    ],
)
def test_month_names_inside_date_expressions_do_not_identify_a_person(text: str) -> None:
    may = MemberRef(uuid.uuid4(), "May", None, None)
    assert _suggest(text, [MAYA, may]) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize("format_char", ["\u200b", "\u200c", "\u200d", "\u2060", "\ufeff"])
def test_normalize_strips_invisible_unicode_format_characters(format_char: str) -> None:
    assert normalize(f"12 {format_char}May{format_char} 2026") == "12 may 2026"


@pytest.mark.parametrize(
    ("display_name", "text"),
    [
        ("Al", "Patient: Al-Salem"),
        ("Al", "Patient: Al'Salem"),
        ("Al", "Patient: Salem-Al"),
        ("Al", "Patient: Salem'Al"),
        ("Leo Smith", "Patient: Leo Smith-Jones"),
        ("Leo Smith", "Patient: Leo Smith'Jones"),
        ("Leo Smith", "Patient: Smith, Leo-James"),
        ("Leo Smith", "Patient: L. Smith-Jones"),
        ("Leo Smith", "Patient: Smith, L-Jones"),
    ],
)
def test_compound_names_do_not_count_as_a_shorter_name(display_name: str, text: str) -> None:
    member = MemberRef(uuid.uuid4(), display_name, None, None)
    assert score_member(normalize(text), member) == (0, False, False)
    assert _suggest(text, [MAYA, member]) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize("display_name", ["Al-Salem", "Leo O'Neil", "Leo Smith-Jones"])
def test_complete_compound_names_still_match(display_name: str) -> None:
    member = MemberRef(uuid.uuid4(), display_name, None, None)
    assert score_member(normalize(f"Patient: {display_name}"), member) == (3, True, False)
    assert _suggest(f"Patient: {display_name}", [MAYA, member]) == Suggestion(
        member.id, f"Name matches {display_name.split()[0]}"
    )


def test_labelled_initial_adds_a_bonus_to_an_unlabelled_full_name() -> None:
    text = "Patient: L. Smith." + "." * 60 + " Leo Smith"
    assert score_member(normalize(text), LEO) == (3, True, False)
    assert _suggest(text) == Suggestion(LEO.id, "Name matches Leo")


def test_repeated_names_only_scan_bounded_label_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    """Count the real regex's inspected characters rather than relying on wall-clock speed."""
    original = person_match._LABEL
    scanned = 0

    class CountingLabelPattern:
        def finditer(self, text: str, pos: int = 0, endpos: int | None = None):
            nonlocal scanned
            stop = len(text) if endpos is None else endpos
            assert stop - pos <= 64
            scanned += stop - pos
            return original.finditer(text, pos, stop)

    monkeypatch.setattr(person_match, "_LABEL", CountingLabelPattern())
    al = MemberRef(uuid.uuid4(), "Al", None, None)
    text = "al " * 12_000
    assert _suggest(text, [MAYA, al]) == Suggestion(MAYA.id, None)
    assert 0 < scanned <= 64 * 12_000


@pytest.mark.parametrize(
    "separator",
    [
        "\u058a",  # Armenian hyphen (Pd outside the explicitly named dash range)
        "\u05be",  # Hebrew punctuation maqaf (Pd)
        "\u2010",
        "\u2011",
        "\u2012",
        "\u2013",
        "\u2014",
        "\u2015",
        "\u2212",
        "\u2e3a",  # Two-em dash (Pd)
        "\ufe58",
        "\ufe63",
        "\uff0d",
        "\uff0f",
        "\uff0e",
        "\uff0c",
    ],
)
def test_unicode_date_separators_do_not_identify_a_month_named_person(separator: str) -> None:
    may = MemberRef(uuid.uuid4(), "May", None, None)
    text = f"Date of birth: 12{separator}May{separator}2026"
    assert score_member(normalize(text), may) == (0, False, False)
    assert _suggest(text, [MAYA, may]) == Suggestion(MAYA.id, None)


@pytest.mark.parametrize("separator", ["\u2011", "\u2013", "\u2212", "\uff0d"])
def test_unicode_hyphens_keep_compound_name_boundaries(separator: str) -> None:
    assert _suggest(f"Patient: Leo Smith{separator}Jones") == Suggestion(MAYA.id, None)


@pytest.mark.parametrize("separator", ["\u2013", "\u2212", "\uff0d"])
def test_unicode_date_separators_are_normalized_before_dob_matching(separator: str) -> None:
    assert _suggest(f"DOB: 2019{separator}03{separator}04") == Suggestion(
        LEO.id, "Date of birth matches Leo"
    )
