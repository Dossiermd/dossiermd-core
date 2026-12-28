"""Guard the hand-written Android DTOs against silent contract drift.

`android/app/src/main/java/com/dossiermd/data/ApiModels.kt` is hand-written (Gson-tuned) and
what actually SHIPS; `openapi.json` is the contract. A backend field rename that updated the
contract but not the hand-written DTO would deserialize to null on-device (invisible until it
breaks at runtime).

This does the ONE high-signal, false-positive-free comparison that survives the Kotlin file's
*intentional* divergences (the hand-written maps enums to `String`, omits fields it doesn't
use, and renames some classes): for every class present in BOTH, flag any field the
hand-written DTO declares that the contract class no longer has — a stale/renamed field the
client still expects. We deliberately do NOT flag the reverse (a contract field the
hand-written omits — often intentional) or type differences (enum-as-String is by design).

Every hand-written class must have a contract to compare against: a class with no schema
fails, unless it is listed in ``NOT_IN_CONTRACT`` (client-side shapes and classes the client
names differently). ``openapi.json`` is the CORE contract. The DTOs for operations an extension
adds (``EXTENSION_DTOS``) are compared with the full contract,
``<DM_EXTENSION_DIR>/openapi.json``, when that variable names the extension's tree; without it
those classes alone are skipped, by name.

The operator app's `operator/ConsoleModels.kt` is checked the same way.

TokenPair and LoginResult have no schema of their own name: ``_BRIDGE_CONTRACTS`` names the
schemas they read, and their fields are compared with those.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HAND = ROOT / "android/app/src/main/java/com/dossiermd/data/ApiModels.kt"
OPERATOR_HAND = ROOT / "android/operator/src/main/java/com/dossiermd/operator/ConsoleModels.kt"
SPEC = ROOT / "openapi.json"
_EXTENSION_DIR = os.environ.get("DM_EXTENSION_DIR", "").strip("/")
FULL_SPEC = ROOT / _EXTENSION_DIR / "openapi.json" if _EXTENSION_DIR else None

# Hand-written classes with no schema of the same name: client-side shapes (editor state,
# stream events, local receipts) and DTOs the client names differently. Add to this list only
# when the class really has no contract schema to be compared with.
NOT_IN_CONTRACT = frozenset(
    {
        "AccountPolicy",
        "AnalyteCatalogEntry",
        "AssistantChatRequest",
        "AssistantCitation",
        "AssistantMessage",
        "AssistantStreamEvent",
        "AssistantThreadCreate",
        "AssistantThreadDetail",
        "AssistantThreadMessage",
        "AssistantThreadRename",
        "AssistantThreadSummary",
        "ConditionPackCatalog",
        "ConditionPackDef",
        "CreateReceipt",
        "Created",
        # The operator app's names for rows that the contract leaves open (observability).
        "DatabaseHealth",
        "DayCount",
        "DocumentExtract",
        "DocumentLabExtract",
        "DoseScheduleDto",
        "DoseSlotDto",
        "HereditaryRiskOut",
        "HubTile",
        "LabCatalog",
        "Me",
        "MeasurementRejectionDetail",
        "MemberDto",
        "Message",
        "Ok",
        "PackCheckinField",
        "PackFeatureDef",
        "PanelCatalogEntry",
        "Passkey",
        "Policy",
        "Replayed",
        "ReportLinkCreate",
        "ReportLinkOut",
        "RoutineExerciseDto",
        "RouteTiming",
        "RoutineSetDto",
        "SseTicket",
        "TableSize",
        "Totp",
        "TravelCatalogOut",
        "TravelDestinationOut",
        "TravelMedicationOut",
        "TravelVaccineOut",
        "UnitDto",
        "Validation",
        "WorkoutExerciseDto",
        "WorkoutPlanDayDto",
        "WorkoutSetDto",
    }
)

# DTOs of operations an extension adds: their schemas are only in the full contract.
EXTENSION_DTOS = frozenset(
    {
        "BillingPriceOut",
        "BillingStatusOut",
        "FeedbackCreate",
        "HelpVoteCreate",
        "PromoChecklistItem",
        "PromoStatusOut",
        "ReferralCodeOut",
        "ReferralEntryOut",
        "ReferralInfoOut",
        "SupportMessageCreate",
        "SupportMessageOut",
        "SupportTicketCreate",
        "SupportTicketDetailOut",
        "SupportTicketOut",
    }
)

# Tolerant phone DTOs that read more than one contract schema.
_BRIDGE_CONTRACTS = {
    "TokenPair": ("NativeSessionOut",),
    # A finished sign-in is a union; Android folds its members into one tolerant LoginResult.
    "LoginResult": ("NativeSessionOut", "TwofaChallengeOut", "PasskeyFactorChallengeOut"),
}

# A property's annotations, then `val kotlinName:` — the serialized (wire) name is what must
# match the contract, so prefer @SerializedName("json_name") when present. A @Transient
# property is never serialized by Gson (e.g. a client-only flag the TypeAdapter reads), so it
# has no wire name to drift.
_FIELD = re.compile(r"((?:@[\w.]+(?:\([^()]*\))?\s*)*)\bval\s+(\w+)\s*:")
_SERIALIZED_NAME = re.compile(r'@SerializedName\(\s*"([^"]+)"\s*\)')
_TRANSIENT = re.compile(r"@(?:kotlin\.jvm\.)?Transient\b")


def _wire_names(body: str) -> set[str]:
    names: set[str] = set()
    for prefix, kotlin_name in _FIELD.findall(body):
        if _TRANSIENT.search(prefix):
            continue
        serialized = _SERIALIZED_NAME.search(prefix)
        names.add(serialized.group(1) if serialized else kotlin_name)
    return names


def _classes(path: Path) -> dict[str, set[str]]:
    text = path.read_text()
    out: dict[str, set[str]] = {}
    for m in re.finditer(r"\bdata class (\w+)\s*\(", text):
        name = m.group(1)
        # Read the constructor param list with paren-depth matching (handles nested parens in
        # default values and single-line classes, which a non-greedy regex gets wrong).
        i = m.end() - 1
        depth = 0
        body_chars: list[str] = []
        while i < len(text):
            ch = text[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            body_chars.append(ch)
            i += 1
        body = "".join(body_chars[1:])
        body = "\n".join(re.sub(r"//.*$", "", line) for line in body.splitlines())
        out[name] = _wire_names(body)
    return out


def _spec_classes(spec_path: Path) -> dict[str, set[str]]:
    schemas = json.loads(spec_path.read_text())["components"]["schemas"]
    return {name: set(s["properties"]) for name, s in schemas.items() if s.get("properties")}


def main(hand_path: Path = HAND, spec_path: Path = SPEC, full_spec: Path | None = FULL_SPEC) -> int:
    hand = _classes(hand_path)
    contract = _spec_classes(spec_path)
    if full_spec is not None:
        full = _spec_classes(full_spec)
        contract = {**{n: full[n] for n in EXTENSION_DTOS if n in full}, **contract}
        skipped: frozenset[str] = frozenset()
    else:
        skipped = EXTENSION_DTOS
    unmatched = sorted(
        set(hand) - set(contract) - set(_BRIDGE_CONTRACTS) - NOT_IN_CONTRACT - skipped
    )
    if unmatched:
        print(
            "Android DTOs with no contract schema (a schema was renamed or removed, or the "
            f"class is client-side and belongs in NOT_IN_CONTRACT): {', '.join(unmatched)}"
        )
        return 1
    missing = sorted(
        {c for contracts in _BRIDGE_CONTRACTS.values() for c in contracts} - set(contract)
    )
    if missing:
        print(
            "Android DTO bridge contract missing from openapi.json: "
            f"{', '.join(missing)}. Regenerate it with python scripts/export_openapi.py."
        )
        return 1
    shared = sorted(set(hand) & (set(contract) | set(_BRIDGE_CONTRACTS)))
    problems: list[str] = []
    for name in shared:
        allowed = contract.get(name, set())
        for bridge in _BRIDGE_CONTRACTS.get(name, ()):
            allowed = allowed | contract[bridge]
        stale = sorted(hand[name] - allowed)
        if stale:
            problems.append(f"  {name}: {stale}")
    if problems:
        print(
            "Android DTO drift — the hand-written data/ApiModels.kt declares fields the API "
            "contract no longer has (they'll deserialize to null at runtime):"
        )
        print("\n".join(problems))
        print("\nReconcile data/ApiModels.kt against openapi.json.")
        return 1
    print(
        f"Android DTOs in sync: none of the {len(shared)} shared classes declare a field the "
        "contract dropped."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main() or main(OPERATOR_HAND))
