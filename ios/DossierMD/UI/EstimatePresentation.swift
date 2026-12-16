import Foundation

// Twin: android ui/EstimatePresentation.kt. Shared by the Cycle card and detail view.
enum EstimateKind { case PERIOD, DUE_DATE }

/// Signed offsets describe an estimate, never a negative countdown or a changed health record.
func estimateLabel(_ days: Int, _ kind: EstimateKind) -> String {
    let n = abs(days)
    let span = "\(n) day\(n == 1 ? "" : "s")"
    switch kind {
    case .PERIOD:
        if days < 0 { return "Period estimate \(span) ago" }
        if days == 0 { return "Period estimated today" }
        return "Next period estimated in \(span)"
    case .DUE_DATE:
        if days < 0 { return "Estimated due date \(span) ago · Review pregnancy record" }
        if days == 0 { return "Estimated due date today" }
        return "Estimated due date in \(span)"
    }
}
