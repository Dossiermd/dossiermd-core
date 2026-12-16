import Foundation

// The report recipient's local shape check and the server field-error map.
// TWIN: web lib/reportRecipients.ts ↔ Android ui/ReportRecipients.kt, pinned by ONE fixture,
// tests/fixtures/report_recipients_v1.json (ReportScheduleValidationTests.swift ↔
// reportRecipients.test.ts ↔ ReportRecipientsTest.kt). The server stays the full validator and
// normaliser; this only stops an obviously malformed address before a schedule attempt (and its
// key) exists. Whitespace is the fixture's explicit code-point set (JavaScript's \s / trim set) —
// never `.whitespacesAndNewlines` — and every comparison walks unicodeScalars, because Swift's
// String compares grapheme clusters ("\r\n" is one Character).

// MARK: - pure (runs in the swift:5.10.1 harness; Foundation only)

let REPORT_RECIPIENT_ERROR = "Enter an email address, such as doctor@example.com."

/// The fixture's `whitespace` code points, byte-identical with the web and Android twins.
private let RECIPIENT_WHITESPACE: Set<UInt32> = [
    9, 10, 11, 12, 13, 32, 160, 5760,
    8192, 8193, 8194, 8195, 8196, 8197, 8198, 8199, 8200, 8201, 8202,
    8232, 8233, 8239, 8287, 12288, 65279,
]

private func isRecipientWhitespace(_ s: Unicode.Scalar) -> Bool { RECIPIENT_WHITESPACE.contains(s.value) }

/// Trim by the fixture set only (the web `String.prototype.trim`).
func trimRecipient(_ value: String) -> String {
    let scalars = Array(value.unicodeScalars)
    var start = 0
    var end = scalars.count
    while start < end, isRecipientWhitespace(scalars[start]) { start += 1 }
    while end > start, isRecipientWhitespace(scalars[end - 1]) { end -= 1 }
    var out = String.UnicodeScalarView()
    out.append(contentsOf: scalars[start..<end])
    return String(out)
}

private let LT: UInt32 = 0x3C, GT: UInt32 = 0x3E, AT: UInt32 = 0x40, DOT: UInt32 = 0x2E

/// `^[^<>]*<([^<>]+)>$`: the address inside a single display-name wrapper, else nil.
private func wrappedAddress(_ trimmed: [Unicode.Scalar]) -> [Unicode.Scalar]? {
    guard let last = trimmed.last, last.value == GT,
          let open = trimmed.firstIndex(where: { $0.value == LT }),
          trimmed.firstIndex(where: { $0.value == GT }) == trimmed.count - 1 else { return nil }
    let inner = Array(trimmed[(open + 1)..<(trimmed.count - 1)])
    return inner.isEmpty || inner.contains(where: { $0.value == LT }) ? nil : inner
}

/// `^[^\s@<>]+@[^\s@<>]+\.[^\s@<>]+$` with \s = the fixture set.
private func plausibleAddress(_ address: [Unicode.Scalar]) -> Bool {
    if address.contains(where: { isRecipientWhitespace($0) || $0.value == LT || $0.value == GT }) { return false }
    let ats = address.indices.filter { address[$0].value == AT }
    guard ats.count == 1, let at = ats.first, at > 0 else { return false }
    let domain = Array(address[(at + 1)...])
    guard domain.count >= 3 else { return false }
    // Some '.' with at least one scalar on each side (the greedy regex's backtracking).
    return (1..<(domain.count - 1)).contains { domain[$0].value == DOT }
}

/// The fixed inline error, or nil. Control characters anywhere in the RAW value refuse first; a
/// blank value refuses only when `required`. The submitted value is never rewritten here.
func reportRecipientError(_ value: String, required: Bool) -> String? {
    if value.unicodeScalars.contains(where: { $0.value <= 0x1F || $0.value == 0x7F }) { return REPORT_RECIPIENT_ERROR }
    let trimmed = Array(trimRecipient(value).unicodeScalars)
    if trimmed.isEmpty { return required ? REPORT_RECIPIENT_ERROR : nil }
    let address = wrappedAddress(trimmed) ?? trimmed
    return plausibleAddress(address) ? nil : REPORT_RECIPIENT_ERROR
}

/// Only DossierMD's JSON 422 whose LIST detail holds an item located exactly at
/// ["body","recipient_email"]. msg/input/ctx are never read, so they are never shown.
func recipientValidationError(status: Int, json: Bool, detail: Any?) -> String? {
    guard status == 422, json, let items = detail as? [Any] else { return nil }
    let located = items.contains { item in
        guard let object = item as? [String: Any], let loc = object["loc"] as? [Any], loc.count == 2,
              let first = loc[0] as? String, let second = loc[1] as? String else { return false }
        return first == "body" && second == "recipient_email"
    }
    return located ? REPORT_RECIPIENT_ERROR : nil
}

// MARK: - end pure

/// The recipient field error of a failed request (the same JSON-detail reader as
/// `reviewRefusalOfError`); a proxy/HTML 422 or any other failure is nil.
func recipientValidationError(_ error: Error) -> String? {
    guard let api = error as? ApiError, OfflinePolicy.isApiRejection(api, statusCodes: [422]),
          let data = api.body.data(using: .utf8),
          let object = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else { return nil }
    return recipientValidationError(status: api.status, json: true, detail: object["detail"])
}
