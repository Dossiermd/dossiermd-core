package com.dossiermd.ui

import com.dossiermd.data.ReportOut

// Doctor-v1 report section policy. Twin of web/src/lib/report.ts ↔ backend
// app/schemas/__init__.py (REPORT_SECTIONS / SAFE_REPORT_SECTIONS) ↔ iOS UI/ReportSections.swift;
// pinned by tests/fixtures/report_sections_doctor_v1.json. ONE list for the builder, the
// share-link dialog, the break-glass picker and the share-scope labels.

/** Every report section in canonical order, with its label. */
val REPORT_SECTIONS =
    listOf(
        "profile" to "Profile & demographics",
        "records" to "Conditions & records",
        "measurements" to "Measurements",
        "labs" to "Lab / test results",
        "hereditary" to "Hereditary risk",
        "supplements" to "Supplements",
        "treatments" to "Treatment cycles",
        "lifestyle" to "Lifestyle / social history",
        "nutrition" to "Food diary",
        "exercise" to "Exercise",
        "sleep" to "Sleep",
        "assessments" to "Assessment scores",
        "documents" to "Documents",
        "cycle" to "Menstrual cycle",
        "triggers" to "Trigger patterns",
    )

/** What a fresh report holds: no relatives, no sensitive domain. */
val SAFE_REPORT_SECTIONS =
    listOf(
        "profile", "records", "measurements", "labs", "supplements",
        "treatments", "lifestyle", "exercise", "sleep", "documents",
    )

/** Off until ticked: hereditary describes relatives. */
val OPTIONAL_REPORT_SECTIONS = listOf("hereditary")

/** Off until ticked: food diary, every questionnaire (incl. mental-health scores), menstrual
 *  cycle and trigger patterns. */
val SENSITIVE_REPORT_SECTIONS = listOf("nutrition", "assessments", "cycle", "triggers")

/** Every section a report must be asked for EXPLICITLY (twin of the backend's
 *  `DEFAULT_OFF_REPORT_SECTIONS`). */
val DEFAULT_OFF_REPORT_SECTIONS: Set<String> =
    REPORT_SECTIONS.map { it.first }.filterNot { it in SAFE_REPORT_SECTIONS }.toSet()

/** Each section's availability flag(s); any one on is enough, a section with none is always
 *  available. Twin of the backend's `REPORT_SECTION_FEATURES` (`app/services/report_sections.py`),
 *  pinned by the shared fixture's "features" — the server 404s an explicit unavailable section. */
val REPORT_SECTION_FEATURES: Map<String, List<String>> =
    mapOf(
        "measurements" to listOf("measurements"),
        "labs" to listOf("labs"),
        "hereditary" to listOf("family_history"),
        "supplements" to listOf("supplements", "medications"),
        "treatments" to listOf("treatments"),
        "nutrition" to listOf("nutrition"),
        "exercise" to listOf("exercise"),
        "sleep" to listOf("sleep"),
        "assessments" to listOf("assessments"),
        "documents" to listOf("documents"),
        "cycle" to listOf("cycle"),
        "triggers" to listOf("trigger_finder"),
    )

/** The sections this unit's OPERATOR flags allow (`Session.operatorFlag`), in registry order. */
fun availableReportSections(isOn: (String) -> Boolean): List<String> =
    REPORT_SECTIONS.map { it.first }.filter { key ->
        REPORT_SECTION_FEATURES[key]?.any(isOn) ?: true
    }

/** What actually goes on the wire: ticked AND available, in registry order. A saved template
 *  holding a now-off section shows it unavailable and never sends it. */
fun sendableReportSections(selected: Collection<String>, available: List<String>): List<String> =
    REPORT_SECTIONS.map { it.first }.filter { it in selected && it in available }

/** The reviewed report definition's selection policy (backend `DOCTOR_SELECTION_POLICY`): only
 *  such a template may be scheduled or resumed by hand. */
const val DOCTOR_SELECTION_POLICY = "doctor-v1"

/** Status of a schedule paused for section review (twin of the backend's REVIEW_REQUIRED_STATUS);
 *  such a row offers no Resume (the server refuses it). */
const val REVIEW_REQUIRED_STATUS = "Review this report’s sections before scheduled sending resumes."

/**
 * The selection a picker opens with, in registry order. No preset → the safe defaults the
 * caller can offer. A preset keeps only its available safe keys: an off-default section it
 * names stays UNTICKED until the person ticks it, an unknown key is dropped, and an empty
 * preset stays empty (never converted into defaults).
 */
fun initialReportSections(available: List<String>, preset: List<String>? = null): List<String> =
    REPORT_SECTIONS.map { it.first }.filter { key ->
        key in available && key in SAFE_REPORT_SECTIONS && (preset == null || key in preset)
    }

/** The relatives acknowledgment is asked only when the report really carries relatives' rows. */
fun reportNeedsHereditaryAcknowledgment(report: ReportOut): Boolean = report.hereditary.isNotEmpty()

/** A report with no row in any selected section (twin of web `reportIsEmpty`): the review says
 *  "No data in these sections" and asks no relatives acknowledgment. */
fun reportIsEmpty(report: ReportOut): Boolean =
    listOf(
        report.records, report.measurements, report.measurement_summaries, report.labs,
        report.immunizations, report.hereditary, report.supplements, report.treatments,
        report.nutrition, report.exercise, report.assessments, report.documents, report.triggers,
    ).all { it.isEmpty() } &&
        listOf(report.profile, report.lifestyle, report.sleep, report.cycle).all { it == null }
