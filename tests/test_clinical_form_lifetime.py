"""Native UI lifetime tripwires.

Twins: ClinicalFormWriteRetry.test.tsx / CreateFormWriteRetryTest(s).
These checks inspect the containment which determines native state and input lifetimes.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = ROOT / "android/app/src/main/java/com/dossiermd/ui"
IOS = ROOT / "ios/DossierMD/Screens"


def block(text, start):
    opening = text.index("{", start)
    depth = 1
    for pos in range(opening + 1, len(text)):
        depth += (text[pos] == "{") - (text[pos] == "}")
        if depth == 0:
            return text[opening + 1 : pos], text[pos + 1 :]
    raise AssertionError("Unclosed block")


@pytest.mark.parametrize(
    "name", ["CareTeamScreen", "GeneticsScreen", "InsuranceScreen", "TreatmentScreen"]
)
def test_create_memory_is_not_owned_by_the_edited_row(name):
    android = (ANDROID / f"{name}.kt").read_text()
    for call in re.findall(r"rememberCreateForm(?:Memory|Write)\([^\n]+", android):
        assert "editing" not in call, call
    swift = (IOS / f"{name}.swift").read_text()
    assert 'editing?.id ?? "create"' not in swift
    assert "existing: nil" in swift
    assert "existing: target" in swift


@pytest.mark.parametrize(
    "name",
    [
        "InsuranceDialogs",
        "CareTeamScreen",
        "GeneticsScreen",
        "TreatmentScreen",
        "LabsScreen",
        "HubsScreen",
        "AssessmentsScreen",
    ],
)
def test_locked_inputs_do_not_disable_the_scroll_container(name):
    text = (IOS / f"{name}.swift").read_text()
    for match in re.finditer(r"ScrollView\s*\{", text):
        _, tail = block(text, match.start())
        assert not re.match(r"\s*\.disabled\((submit.editsLocked|locked)\)", tail)
    if name == "AssessmentsScreen":
        start = text.index("let def = (submit.snapshot")
        content, tail = block(text, text.index("Group {", start))
        assert "questionForm(def)" in content
        assert not re.match(r"\s*\.disabled", tail), "Crisis help must stay interactive"


@pytest.mark.parametrize("name", ["LabsScreen", "AssessmentsScreen"])
def test_clinical_error_has_one_recovery_presenter(name):
    text = (IOS / f"{name}.swift").read_text()
    assert "FormActionMessage(error: error)" not in text


def test_editable_insurance_and_provider_subjects_are_payload_not_owner():
    for name in ["CareTeamScreen", "InsuranceScreen"]:
        text = (ANDROID / f"{name}.kt").read_text()
        assert "runKeyed(repo, fid, body.member_id.orEmpty()" not in text


def test_lab_create_only_escalates_session_or_membership_refusals():
    text = (ANDROID / "PersistedLabPanelDialog.kt").read_text()
    assert "create = true" in text
    assert 'serverDetail(body) == "not a member of this family"' in text
    assert "!create || membershipDenied ||" in text


def test_hidden_hub_editors_do_not_read_patient_records():
    android = (ANDROID / "HubsScreen.kt").read_text()
    swift = (IOS / "HubsScreen.swift").read_text()
    assert "visible || writes.snapshot != null" in android
    assert "if (loadOptions) readRecordsOrSaved(repo.api" in android
    assert "isPresented?.wrappedValue ?? true" in swift
    assert "submit.snapshot != nil" in swift
    assert "guard loadOptions else { return [] }" in swift


def test_owner_reset_restores_valid_defaults_and_lab_rows():
    text = (IOS / "InsuranceDialogs.swift").read_text()
    for bad in ['statusV = ""', 'category = ""', 'expenseDate = ""']:
        assert bad not in text
    text = (IOS / "LabsScreen.swift").read_text()
    # CreateSubmitStore hides an owner's attempt on a person
    # switch and erases every attempt at the session boundary; the form reseeds from the shown
    # person's own attempt, else resets to valid defaults.
    assert ".retainsCreateSubmit(owner: writeOwner, row: submitRow, onShow: { restored in" in text
    assert "if let restored { reseed(from: restored) } else { resetCreateFields() }" in text
    assert "resetCreateFields(); isPresented?.wrappedValue = false" in text


def test_document_lab_presentation_belongs_to_document():
    text = (ANDROID / "ParseDocumentScreen.kt").read_text()
    assert "var labVisible by remember(documentId)" in text
    assert not re.search(r"labVisible = true\s+labVisible = true", text)


def test_travel_recovery_identifies_the_frozen_person_and_vaccine():
    android = (ANDROID / "TravelScreen.kt").read_text()
    swift = (IOS / "TravelScreen.swift").read_text()
    assert "fromJson(frozen.bodyJson, ImmunizationCreate::class.java)" in android
    assert "pending.vaccine_code" in android and "pending.member_id" in android
    assert "from: Data(snapshot.bodyJson.utf8)" in swift
    assert "pending.vaccine_code" in swift and "pending.member_id" in swift


def test_android_crisis_help_has_actions_independent_of_submit_state():
    text = (ANDROID / "AssessmentsScreen.kt").read_text()
    content, _ = block(text, text.index("fun AssessmentFlagCallout("))
    assert "ACTION_DIAL" in content
    assert 'Text("Find a helpline near you")' in content
    assert "editsLocked" not in content and "saving" not in content


def test_insurance_native_tabs_keep_the_create_owner_above_presentation():
    android = (ANDROID / "InsuranceScreen.kt").read_text()
    screen = android[: android.index("private fun ClaimsTab")]
    assert 'val claimMemory = rememberCreateFormMemory(repo, fid, "claim")' in screen
    assert 'val expenseMemory = rememberCreateFormMemory(repo, fid, "expense")' in screen
    swift = (IOS / "InsuranceScreen.swift").read_text()
    assert "switch tab {" not in swift
    assert '.accessibilityHidden(tab != "claims")' in swift
