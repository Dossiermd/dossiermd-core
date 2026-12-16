package com.dossiermd.ui

// Twin: web lib/fileScan.ts ↔ ios UI/FileScan.swift. Change all three.
const val SCAN_PENDING_LABEL = "Checking file…"
const val SCAN_PENDING_HINT =
    "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle."
const val SCAN_BLOCKED_LABEL = "Removed"
const val SCAN_BLOCKED_HINT =
    "This file didn't pass the security check, so it was removed. It was never shared."
const val SCAN_PENDING_ERROR = "This file is still being checked. It'll be ready in a minute or two."
const val SCAN_BLOCKED_ERROR = "This file was removed because it didn't pass the security check."
const val FILE_BLOCKED_NOTIFICATION =
    "A file didn't pass the security check and was removed. It was never shared."
const val FILE_BLOCKED_TITLE = "File removed"
const val SHARE_WAIT_ERROR = "You can share this file once it's been checked."
// A metadata-only archive import (file_available false) never received its original.
// Final — never "checking", never "removed by the check". The server answers 410 file_unavailable.
const val FILE_UNAVAILABLE_LABEL = "Original not included"
const val FILE_UNAVAILABLE_ERROR = "Original file was not included in the archive."

/** The row badge. `fileAvailable` false (a missing original) wins over any scan state. */
fun scanStatusLabel(status: String?, fileAvailable: Boolean = true): String? = when {
    !fileAvailable -> FILE_UNAVAILABLE_LABEL
    status == "pending" -> SCAN_PENDING_LABEL
    status == "blocked" -> SCAN_BLOCKED_LABEL
    else -> null
}

/** Missing or unknown approval is unavailable; hosted policy remains server-owned. A missing
 *  original (`fileAvailable` false) is never servable. */
fun isFileServable(status: String?, fileAvailable: Boolean = true): Boolean =
    fileAvailable && (status == "clean" || status == "not_scanned")

fun scanErrorMessage(httpStatus: Int, detail: String?): String? = when {
    httpStatus == 409 && detail == "file_scan_pending" -> SCAN_PENDING_ERROR
    httpStatus == 410 && detail == "file_blocked" -> SCAN_BLOCKED_ERROR
    httpStatus == 410 && detail == "file_unavailable" -> FILE_UNAVAILABLE_ERROR
    else -> null
}

/** The scan tag's tone: removed reads as a warning, a missing original as neutral (like the
 *  web secondary badge), checking as pending. Twin: iOS UI/FileScan.swift scanTagTone. */
fun scanTagTone(label: String): com.dossiermd.ui.theme.Tone = when (label) {
    SCAN_BLOCKED_LABEL -> com.dossiermd.ui.theme.Tone.CLAY
    FILE_UNAVAILABLE_LABEL -> com.dossiermd.ui.theme.Tone.MUTED
    else -> com.dossiermd.ui.theme.Tone.OCHRE
}

/** Refresh cadence while a pending file is on screen; null = stop polling. */
fun scanPollDelayMs(elapsedMs: Long): Long? = when {
    elapsedMs < 120_000L -> 5_000L
    elapsedMs < 600_000L -> 30_000L
    else -> null
}
