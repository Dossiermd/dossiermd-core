import Foundation

// Doctor-v1 report section policy. Twin of web/src/lib/report.ts ↔ backend
// app/schemas/__init__.py (REPORT_SECTIONS / SAFE_REPORT_SECTIONS) ↔ Android ui/ReportSections.kt;
// pinned by tests/fixtures/report_sections_doctor_v1.json. ONE list for the builder, the
// share-link dialog, the break-glass picker and the share-scope labels.

/// Every report section in canonical order, with its label.
let REPORT_SECTIONS: [(String, String)] = [
    ("profile", "Profile & demographics"),
    ("records", "Conditions & records"),
    ("measurements", "Measurements"),
    ("labs", "Lab / test results"),
    ("hereditary", "Hereditary risk"),
    ("supplements", "Supplements"),
    ("treatments", "Treatment cycles"),
    ("lifestyle", "Lifestyle / social history"),
    ("nutrition", "Food diary"),
    ("exercise", "Exercise"),
    ("sleep", "Sleep"),
    ("assessments", "Assessment scores"),
    ("documents", "Documents"),
    ("cycle", "Menstrual cycle"),
    ("triggers", "Trigger patterns"),
]

/// What a fresh report holds: no relatives, no sensitive domain.
let SAFE_REPORT_SECTIONS: [String] = [
    "profile", "records", "measurements", "labs", "supplements",
    "treatments", "lifestyle", "exercise", "sleep", "documents",
]

/// Off until ticked: hereditary describes relatives.
let OPTIONAL_REPORT_SECTIONS: [String] = ["hereditary"]

/// Off until ticked: food diary, every questionnaire (incl. mental-health scores), menstrual
/// cycle and trigger patterns.
let SENSITIVE_REPORT_SECTIONS: [String] = ["nutrition", "assessments", "cycle", "triggers"]

/// Every section a report must be asked for EXPLICITLY (twin of the backend's
/// `DEFAULT_OFF_REPORT_SECTIONS`).
let DEFAULT_OFF_REPORT_SECTIONS: Set<String> =
    Set(REPORT_SECTIONS.map { $0.0 }.filter { !SAFE_REPORT_SECTIONS.contains($0) })

/// Each section's availability flag(s); any one on is enough, a section with none is always
/// available. Twin of the backend's `REPORT_SECTION_FEATURES` (`app/services/report_sections.py`),
/// pinned by the shared fixture's "features" — the server 404s an explicit unavailable section.
let REPORT_SECTION_FEATURES: [String: [String]] = [
    "measurements": ["measurements"],
    "labs": ["labs"],
    "hereditary": ["family_history"],
    "supplements": ["supplements", "medications"],
    "treatments": ["treatments"],
    "nutrition": ["nutrition"],
    "exercise": ["exercise"],
    "sleep": ["sleep"],
    "assessments": ["assessments"],
    "documents": ["documents"],
    "cycle": ["cycle"],
    "triggers": ["trigger_finder"],
]

/// The sections this unit's OPERATOR flags allow (`Session.operatorFlag`), in registry order.
func availableReportSections(_ isOn: (String) -> Bool) -> [String] {
    REPORT_SECTIONS.map { $0.0 }.filter { key in
        REPORT_SECTION_FEATURES[key].map { $0.contains(where: isOn) } ?? true
    }
}

/// What actually goes on the wire: ticked AND available, in registry order. A saved template
/// holding a now-off section shows it unavailable and never sends it.
func sendableReportSections(_ selected: Set<String>, _ available: [String]) -> [String] {
    REPORT_SECTIONS.map { $0.0 }.filter { selected.contains($0) && available.contains($0) }
}

/// Status of a schedule paused for section review (twin of the backend's REVIEW_REQUIRED_STATUS);
/// such a row offers no Resume (the server refuses it).
let REVIEW_REQUIRED_STATUS = "Review this report’s sections before scheduled sending resumes."

/// The selection a picker opens with, in registry order. No preset → the safe defaults the
/// caller can offer. A preset keeps only its available safe keys: an off-default section it
/// names stays UNTICKED until the person ticks it, an unknown key is dropped, and an empty
/// preset stays empty (never converted into defaults).
func initialReportSections(_ available: [String], _ preset: [String]? = nil) -> [String] {
    REPORT_SECTIONS.map { $0.0 }.filter { key in
        available.contains(key) && SAFE_REPORT_SECTIONS.contains(key)
            && (preset.map { $0.contains(key) } ?? true)
    }
}

/// The relatives acknowledgment is asked only when the report really carries relatives' rows.
func reportNeedsHereditaryAcknowledgment(_ report: ReportOut) -> Bool {
    !report.hereditary.isEmpty
}
