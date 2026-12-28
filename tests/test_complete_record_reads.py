"""Every client screen that lists records reads them all.

``GET /families/{id}/records`` answers at most 2,000 rows, newest first, unless the caller pages. A
screen that asks once can leave out the oldest without a word, so screens use the shared complete
read (web ``allRecords.ts``, Android ``FamilyRecords.kt``, iOS ``AllRecords.swift``). A narrow read
that only wants some rows is listed here with its reason.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ANDROID = "android/app/src/main/java/com/dossiermd/ui"

CLIENTS = {
    "web/src": (
        r"api\.listRecords\(",
        {
            "web/src/lib/allRecords.ts": "the complete read",
            "web/src/components/AddRecordDialog.tsx": "conditions only; the server refuses a repeat",
            "web/src/components/CaregiverCard.tsx": "falls of the last six months, newest first",
            "web/src/components/WelcomeSetup.tsx": "asks whether there is one",
            "web/src/components/record-explanations/RecordExplanationPanel.tsx": "its own pages",
            "web/src/pages/PedigreePage.tsx": "hereditary only; a full page counts as incomplete",
        },
    ),
    ANDROID: (
        r"[aA]pi\.records\(",
        {
            f"{ANDROID}/FamilyRecords.kt": "the complete read",
            f"{ANDROID}/HubShortcuts.kt": "the saved copy, offline; states no absence",
            f"{ANDROID}/PeopleScreen.kt": "a count shown as 1000+ at its limit",
            f"{ANDROID}/RecordExplanation.kt": "its own pages",
            f"{ANDROID}/TodayScreen.kt": "asks whether there is one",
        },
    ),
    "ios/DossierMD": (
        r"[aA]pi\.records\(",
        {
            "ios/DossierMD/Data/AllRecords.swift": "the complete read",
            "ios/DossierMD/Data/Offline/RecordsSnapshot.swift": "its own pages; saves the copy",
            "ios/DossierMD/UI/HubShortcuts.swift": "its own pages, or the saved copy",
            "ios/DossierMD/Screens/Onboarding.swift": "asks whether there is one",
            "ios/DossierMD/Screens/RecordExplanation.swift": "its own pages",
        },
    ),
}


@pytest.mark.parametrize("folder", CLIENTS)
def test_only_the_listed_narrow_reads_ask_for_records_once(folder: str) -> None:
    pattern, allowed = CLIENTS[folder]
    found = {
        path.relative_to(ROOT).as_posix()
        for path in (ROOT / folder).rglob("*")
        if path.suffix in {".ts", ".tsx", ".kt", ".swift"}
        and ".test." not in path.name
        and re.search(pattern, path.read_text(encoding="utf-8"))
    }
    assert found == set(allowed)
