import Foundation

// Twin: web lib/fileScan.ts ↔ android ui/FileScan.kt. Change all three.
let SCAN_PENDING_LABEL = "Checking file…"
let SCAN_PENDING_HINT =
    "Every file is checked for viruses before it can be opened or shared. This usually takes a few seconds, or a minute or two if the checker was idle."
let SCAN_BLOCKED_LABEL = "Removed"
let SCAN_BLOCKED_HINT =
    "This file didn't pass the security check, so it was removed. It was never shared."
let SCAN_PENDING_ERROR = "This file is still being checked. It'll be ready in a minute or two."
let SCAN_BLOCKED_ERROR = "This file was removed because it didn't pass the security check."
let FILE_BLOCKED_NOTIFICATION =
    "A file didn't pass the security check and was removed. It was never shared."
let FILE_BLOCKED_TITLE = "File removed"
let SHARE_WAIT_ERROR = "You can share this file once it's been checked."
// A metadata-only archive import (file_available false) never received its original.
// Final — never "checking", never "removed by the check". The server answers 410 file_unavailable.
let FILE_UNAVAILABLE_LABEL = "Original not included"
let FILE_UNAVAILABLE_ERROR = "Original file was not included in the archive."

/// The row badge. `fileAvailable` false (a missing original) wins over any scan state.
func scanStatusLabel(_ status: String?, fileAvailable: Bool = true) -> String? {
    if !fileAvailable { return FILE_UNAVAILABLE_LABEL }
    switch status {
    case "pending": return SCAN_PENDING_LABEL
    case "blocked": return SCAN_BLOCKED_LABEL
    default: return nil
    }
}

/// Missing or unknown approval is unavailable; hosted policy remains server-owned. A missing
/// original (`fileAvailable` false) is never servable.
func isFileServable(_ status: String?, fileAvailable: Bool = true) -> Bool {
    guard fileAvailable, let status else { return false }
    return status == "clean" || status == "not_scanned"
}

func scanErrorMessage(_ httpStatus: Int, _ detail: String?) -> String? {
    if httpStatus == 409 && detail == "file_scan_pending" { return SCAN_PENDING_ERROR }
    if httpStatus == 410 && detail == "file_blocked" { return SCAN_BLOCKED_ERROR }
    if httpStatus == 410 && detail == "file_unavailable" { return FILE_UNAVAILABLE_ERROR }
    return nil
}

/// The scan tag's tone: removed reads as a warning, a missing original as neutral (like the
/// web secondary badge), checking as pending. Twin: Android ui/FileScan.kt scanTagTone.
func scanTagTone(_ label: String) -> Tone {
    switch label {
    case SCAN_BLOCKED_LABEL: return .CLAY
    case FILE_UNAVAILABLE_LABEL: return .MUTED
    default: return .OCHRE
    }
}

/// Refresh cadence while a pending file is on screen; nil = stop polling.
func scanPollDelayMs(_ elapsedMs: Int64) -> Int64? {
    if elapsedMs < 120_000 { return 5_000 }
    if elapsedMs < 600_000 { return 30_000 }
    return nil
}
