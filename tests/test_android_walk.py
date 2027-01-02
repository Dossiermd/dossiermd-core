"""The release walk covers the app: every part runs, and every form has a step or a written reason.

android/walk/walk.py opens the finished Android app's pages from its own menus, so a new page is
walked without a change there. A form is not: this table names, for each Kotlin file that builds
forms, how many it builds and which steps save them. A new form fails the test until a step saves it.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WALK = ROOT / "android/walk/walk.py"
WORKFLOW = ROOT / ".github/workflows/android-walk.yml"
UI = ROOT / "android/app/src/main/java/com/dossiermd/ui"

FORM = re.compile(
    r"(?<!fun )\b(?:FormSheet|EditorDialog|EntryPage|FullPageForm|ModalBottomSheet)\("
)

# file: (forms it builds, the steps that save them, what is not walked and why)
FORMS: dict[str, tuple[int, str, str]] = {
    "AuthScreens.kt": (1, "", "sets the PIN lock, which would shut the walk out"),
    "DoseHistory.kt": (1, "", "shows one day's doses"),
    "DueDoseSheet.kt": (1, "", "only at the hour a dose is due; log_dose saves the same dose"),
    "QuickDoseSheet.kt": (1, "log_dose", ""),
    "SearchablePicker.kt": (1, "", "a list to choose from"),
    "TodayScreen.kt": (1, "", "hides and pins cards; no entry"),
    "UploadDialog.kt": (1, "add_document", ""),
    "design/AddSheet.kt": (1, "", "the add menu itself"),
    "design/AppWindows.kt": (1, "", "the frame the other forms use"),
    "design/EditorDialog.kt": (1, "", "the frame the other forms use"),
    "AddMeasurementDialog.kt": (
        3,
        "add_reading offline_reading",
        "its two side sheets (time taken, note) are optional",
    ),
    "AddReminderDialog.kt": (1, "add_measurement_reminder add_reminder", ""),
    "AiAssistantsScreen.kt": (1, "", "the same form as an API key, for AI assistants"),
    "ApiKeysScreen.kt": (1, "add_api_key", ""),
    "AssessmentsScreen.kt": (
        4,
        "add_assessment",
        "its reminder editor: the offer after a questionnaire saves the same reminder",
    ),
    "AuditScreen.kt": (
        2,
        "",
        "shows one log entry, and saves a file through Android's own dialog",
    ),
    "BreakGlassPanel.kt": (1, "", "needs a second person with a sign-in"),
    "CalendarMonth.kt": (1, "", "lists a day's entries; nothing to save"),
    "CareTeamScreen.kt": (1, "add_provider", ""),
    "ClaimGrantDialog.kt": (1, "", "needs a second person with a sign-in"),
    "ClaimSelfDialog.kt": (1, "", "needs a sign-in without a person"),
    "DevicesScreen.kt": (1, "", "signs a device out"),
    "DoctorSharingFlow.kt": (1, "review_doctor_report", ""),
    "Documents.kt": (3, "", "renames, acts on or links a document that exists"),
    "EnvironmentUi.kt": (2, "", "the signup step connects to the walk's server through both"),
    "EpisodeDetail.kt": (1, "", "shows one episode; nothing to save"),
    "EpisodesScreen.kt": (1, "add_episode", ""),
    "ExerciseScreen.kt": (
        4,
        "add_workout add_plan",
        "an exercise of one's own: the list already holds the walk's",
    ),
    "FamilyAccessInventory.kt": (2, "", "needs a second person with a sign-in"),
    "FamilyHistoryScreen.kt": (1, "", "shows one condition; nothing to save"),
    "FormSheet.kt": (1, "", "the frame the other forms use"),
    "GeneticsScreen.kt": (1, "add_variant", ""),
    "HubEditor.kt": (2, "", "a list of templates, and the tiles of a hub"),
    "HubPanels.kt": (2, "hub_checks", ""),
    "HubsScreen.kt": (1, "add_hub", ""),
    "ImmunizationsScreen.kt": (
        1,
        "",
        "marks a due dose given; add_vaccination saves the same record",
    ),
    "ImportSection.kt": (1, "", "needs an export file from another app"),
    "InboxScreen.kt": (1, "", "shows one message; nothing to save"),
    "InsuranceScreen.kt": (3, "add_policy add_claim add_expense", ""),
    "IntakeWizard.kt": (1, "send_intake_questionnaire", ""),
    "IntegrationsScreen.kt": (1, "", "needs an account with another company"),
    "JournalScreen.kt": (2, "add_journal", "linking a condition: a list to choose from"),
    "JournalShare.kt": (1, "", "needs a second person with a sign-in"),
    "LabsScreen.kt": (1, "add_labs", ""),
    "LifestyleSections.kt": (2, "add_social_history set_weight_goal", ""),
    "MeasurementDaySheet.kt": (1, "add_several_readings", ""),
    "MeasurementsScreen.kt": (1, "set_reference_range", ""),
    "NewbornScreen.kt": (1, "add_newborn", ""),
    "NutritionScreen.kt": (4, "add_food add_saved_meal set_food_goals add_meal_slot", ""),
    "PeopleDialogs.kt": (3, "add_person add_relative edit_person add_relationship", ""),
    "PersonScreen.kt": (
        2,
        "log_hub_dose",
        "giving a login: the same invitation as send_invite",
    ),
    "PregnancyScreen.kt": (1, "", "corrects a timer that was left running"),
    "RecordExplanation.kt": (2, "", "a list to choose from, and needs an AI service"),
    "ReportsScreen.kt": (2, "add_report_template", "emailing a template needs a mail server"),
    "ScreeningScreen.kt": (1, "schedule_screening", ""),
    "Screens.kt": (
        6,
        "add_intimacy",
        "one event; feedback, password and email need a mail server or end the session",
    ),
    "ShareLinkForm.kt": (1, "", "needs a PIN and a link opened outside the app"),
    "SharingScreen.kt": (1, "", "shows one link; nothing to save"),
    "SleepScreen.kt": (1, "add_sleep", ""),
    "SupplementsScreen.kt": (
        4,
        "add_medication add_supplement edit_medication log_earlier_dose add_dose_change",
        "",
    ),
    "SupplyPanel.kt": (1, "", "needs a medicine with its stock counted"),
    "SupportScreen.kt": (1, "", "only on a server that offers support"),
    "TimeRange.kt": (1, "", "a range of dates to look at; nothing to save"),
    "TreatmentScreen.kt": (1, "add_treatment", ""),
    "TreeScreen.kt": (1, "", "the Add a person form of add_person, opened from the tree"),
    "UsersScreen.kt": (1, "send_invite", ""),
    "WriteDialogs.kt": (2, "add_event add_calendar_event add_condition add_allergy", ""),
    "design/EntryPage.kt": (1, "", "the frame the other forms use"),
}


def _steps() -> dict[str, str]:
    """Each step of walk.py and the part it belongs to."""
    found = {}
    for node in ast.parse(WALK.read_text()).body:
        if isinstance(node, ast.FunctionDef):
            for mark in node.decorator_list:
                if isinstance(mark, ast.Call) and getattr(mark.func, "id", "") == "step":
                    (part,) = mark.args
                    assert isinstance(part, ast.Constant)
                    found[node.name] = str(part.value)
    return found


def test_the_workflow_runs_every_part() -> None:
    parts = yaml.safe_load(WORKFLOW.read_text())["jobs"]["walk"]["strategy"]["matrix"]["part"]
    assert sorted(parts) == sorted(set(_steps().values()))


def test_every_form_has_a_step_or_a_reason() -> None:
    built = {
        path.relative_to(UI).as_posix(): len(FORM.findall(path.read_text()))
        for path in UI.rglob("*.kt")
    }
    assert {name: count for name, count in built.items() if count} == {
        name: count for name, (count, _, _) in FORMS.items()
    }, "a form was added or removed: save it in android/walk/walk.py and correct this table"


def test_the_table_names_real_steps_and_explains_the_rest() -> None:
    steps = _steps()
    for name, (_, saved_by, not_walked) in FORMS.items():
        assert saved_by or not_walked, name
        assert set(saved_by.split()) <= set(steps), name
