import Foundation

// Twins: web lib/importPreview.ts ↔ Android ui/ImportPreview.kt.
// Presentation only: preserve server counts/units; never pair independent extrema.
private func importNumber(_ n: Double) -> String {
    if n == 0 { return "0" }
    if n.rounded() == n { return String(format: "%.0f", locale: Locale(identifier: "en_US_POSIX"), n) }
    // JS toFixed(1): round the exact binary value to tenths, a tie going away from zero. Not
    // String(format:), which on Apple platforms can round the shortest decimal form instead
    // (70.35 became "70.4"). fma gives the exact remainder of |n| × 10 above its floor.
    let a = abs(n)
    var k = (a * 10).rounded(.down)
    var r = a.fma10(minus: k)
    if r < 0 { k -= 1; r = a.fma10(minus: k) }
    if r >= 1 { k += 1; r = a.fma10(minus: k) }
    let tenths = Int64(r >= 0.5 ? k + 1 : k)
    return "\(n < 0 ? "-" : "")\(tenths / 10).\(tenths % 10)"
}

private extension Double {
    func fma10(minus k: Double) -> Double { (-k).addingProduct(self, 10) }
}

private func importRange(_ low: Double, _ high: Double) -> String {
    low == high ? importNumber(low) : "\(importNumber(low))–\(importNumber(high))"
}

private func hasSecondary(_ s: ImportSeriesSummary) -> Bool {
    guard let count = s.value2_count else { return false }
    return count > 0 && count <= s.count && s.min_value2 != nil && s.max_value2 != nil
}

private func singlePair(_ s: ImportSeriesSummary) -> Bool {
    s.metric_type == "blood_pressure" && s.count == 1 && s.value2_count == 1 &&
        hasSecondary(s) && s.min_value == s.max_value && s.min_value2 == s.max_value2
}

func importSeriesText(_ s: ImportSeriesSummary) -> String {
    let unit = s.unit.flatMap { $0.isEmpty ? nil : " \($0)" } ?? ""
    let primary = importRange(s.min_value, s.max_value) + unit
    if s.metric_type != "blood_pressure" { return primary }
    if singlePair(s) { return "\(importNumber(s.min_value))/\(importNumber(s.min_value2!))\(unit)" }
    var text = "Systolic \(primary) · Diastolic "
    if !hasSecondary(s) { return text + "unavailable" }
    text += importRange(s.min_value2!, s.max_value2!) + unit
    if s.value2_count! < s.count { text += " · \(s.value2_count!) of \(s.count) readings have both values" }
    return text
}

/// A single imported BP pair against a DELIVERED server policy, already in the preview's
/// unit. Without one the comparison is unavailable — never a local general band.
/// DEAD CODE: web removed its `importSeriesStatus` (no caller ever passed a policy, so it always returned
/// nil). This and Android ui/ImportPreview.kt `importSeriesStatus` remain, uncalled, pending a joint cleanup.
func importSeriesStatus(_ s: ImportSeriesSummary, _ policy: ResolvedRangeOut? = nil) -> String? {
    guard singlePair(s), let policy, policy.unit == s.unit else { return nil }
    // Paired only for blood pressure: `bpBandStatus` forces a pair, which would let a one-value series be "Within".
    return classifyRange(s.min_value, s.min_value2, policy, paired: s.metric_type == "blood_pressure")
}

private let importActions = [
    "not_number": "Replace this with a number and import the file again.",
    "missing_value": "Fill in the missing value and import the file again.",
    "invalid_date": "Use a date such as 2026-10-16 and import the file again.",
    "invalid_bp": "Use two numbers separated by / and import the file again.",
    "unsupported_row": "Check this row against the selected format and import the file again.",
    "unreadable_file": "Choose the matching export format and try again.",
]

func importIssueAction(_ code: String) -> String {
    importActions[code] ?? importActions["unreadable_file"]!
}

private let genericImportMessage = "We couldn't read this file. Check its format and try again."
private func genericImportIssue() -> ImportIssue {
    ImportIssue(code: "unreadable_file", message: genericImportMessage)
}
private let importToken = try! NSRegularExpression(pattern: "[A-Za-z0-9.+-]{1,80}")

private func canonicalIssue(_ i: ImportIssue) -> ImportIssue? {
    guard importActions[i.code] != nil else { return nil }
    if let row = i.row, row < 1 || row > 2147483647 { return nil }
    if let column = i.column, !["Value", "Blood pressure", "Date/time", "Metric"].contains(column) { return nil }
    if let value = i.value {
        let whole = NSRange(value.startIndex..., in: value)
        guard value.utf16.count <= 80,
              importToken.firstMatch(in: value, range: whole)?.range == whole else { return nil }
    }
    if ["invalid_date", "invalid_bp", "unreadable_file"].contains(i.code) && i.value != nil { return nil }
    if i.code == "unreadable_file" && i.row != nil { return nil }
    let reason: String
    switch i.code {
    case "not_number": reason = i.value.map { "'\($0)' isn't a number." } ?? "enter a number."
    case "missing_value": reason = "a required value is missing."
    case "invalid_date": reason = "the date could not be read."
    case "invalid_bp": reason = "enter blood pressure as two numbers, such as 128/82."
    case "unsupported_row": reason = "this row could not be read."
    default: reason = genericImportMessage
    }
    let message = (i.row.map { "Row \($0): " } ?? "") + reason
    guard i.message == message else { return nil }
    return ImportIssue(row: i.row, column: i.column, code: i.code, value: i.value, message: message)
}

private let warningTemplates = [
    "only the first {} new readings will be imported ({} more are ready for a second import)",
    "{} reading(s) are already in this person's history",
    "refused {} implausible reading(s)",
    "only the first {} readings were imported",
    "skipped {} reading(s) already imported",
    "left out {} reading(s) from a time when stored readings can't be read",
]
private let warningPatterns = warningTemplates.map { template in
    try! NSRegularExpression(pattern: template.components(separatedBy: "{}")
        .map { NSRegularExpression.escapedPattern(for: $0) }.joined(separator: "([1-9][0-9]{0,4})"))
}

private func safeWarning(_ raw: String) -> String? {
    guard raw.utf16.count <= 240 else { return nil }
    for fixed in [
        "stopped after 20000 readings (very large export)",
        "Additional input was not counted; split the file to import the rest.",
    ] { if raw == fixed { return fixed } }
    let whole = NSRange(raw.startIndex..., in: raw)
    for (index, pattern) in warningPatterns.enumerated() {
        guard let match = pattern.firstMatch(in: raw, range: whole), match.range == whole else { continue }
        var text = warningTemplates[index]
        for group in 1..<match.numberOfRanges {
            guard let range = Range(match.range(at: group), in: raw),
                  let n = Int(raw[range]), n <= 20000,
                  let slot = text.range(of: "{}") else { return nil }
            text.replaceSubrange(slot, with: String(n))
        }
        return text
    }
    return nil
}

func importPreviewWarnings(_ p: ImportPreviewOut) -> [String] {
    var warnings: [String] = []
    for raw in p.warnings + p.errors {
        if let warning = safeWarning(raw), !warnings.contains(warning) { warnings.append(warning) }
    }
    return warnings
}

func importPreviewIssues(_ p: ImportPreviewOut) -> [ImportIssue] {
    if let raw = p.issues {
        guard raw.count <= 25 else { return [genericImportIssue()] }
        let issues = raw.compactMap(canonicalIssue)
        return issues.count == raw.count ? issues : [genericImportIssue()]
    }
    return (p.warnings + p.errors).contains { !$0.isEmpty && safeWarning($0) == nil }
        ? [genericImportIssue()] : []
}
