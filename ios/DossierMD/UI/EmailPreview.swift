import Foundation

// The light RFC-822 parse behind every .eml preview.
// Twins: web `parseEmail` (web/src/lib/documents.ts) ↔ android ui/EmailPreview.kt ↔ this file.
// Linear HTML passes and JavaScript whitespace match the web algorithm; vectors are pinned in web documents.test.ts ↔
// android TwinLogicTest.kt ↔ TwinLogicTests.swift. All string work goes through NSString
// (UTF-16) on purpose: Swift `String` treats "\r\n" as ONE character, and on Linux
// `String.components(separatedBy: "\n")` does not split it — JS and Kotlin count code units.

struct ParsedEmail: Hashable {
    let headers: [String: String]
    let body: String
    var truncated: Bool = false
}

/// The most body text an .eml preview lays out, in UTF-16 code units: a multi-megabyte body
/// in one `Text` freezes the UI. A cut never splits a surrogate pair. The plain-text document preview
/// (Screens/DocumentsScreen.swift) uses the same cap and note.
/// TWIN: web `EMAIL_PREVIEW_MAX_CHARS` / `PREVIEW_SHORTENED_NOTE` (lib/documents.ts) ↔ android
/// ui/EmailPreview.kt — byte-identical.
let EMAIL_PREVIEW_MAX_CHARS = 100_000
let PREVIEW_SHORTENED_NOTE = "Preview shortened. Download the original to read all of it."

/// A plain-text (or CDA narrative) document preview under the same cap, with the note after a cut:
///one `Text` in a `ScrollView` lays out the whole string. (Web joins the note inline in
/// `DocumentPreview.tsx`.)
func cappedPreviewTextWithNote(_ text: String) -> String {
    let capped = cappedPreviewText(text)
    return capped.truncated ? capped.text + "\n\n" + PREVIEW_SHORTENED_NOTE : capped.text
}

/// `text` cut to EMAIL_PREVIEW_MAX_CHARS UTF-16 units (one fewer when that would split a surrogate
/// pair), and whether it was cut. TWIN: web lib/documents.ts `cappedPreviewText`.
func cappedPreviewText(_ text: String) -> (text: String, truncated: Bool) {
    let units = text.utf16
    guard units.count > EMAIL_PREVIEW_MAX_CHARS else { return (text, false) }
    var cut = units.index(units.startIndex, offsetBy: EMAIL_PREVIEW_MAX_CHARS)
    if UTF16.isLeadSurrogate(units[units.index(before: cut)]) { cut = units.index(before: cut) }
    return (String(decoding: Array(units[..<cut]), as: UTF16.self), true)
}

private func emailFirstMatch(
    _ pattern: String, _ s: String, _ options: NSRegularExpression.Options = []
) -> NSTextCheckingResult? {
    guard let re = try? NSRegularExpression(pattern: pattern, options: options) else { return nil }
    return re.firstMatch(in: s, range: NSRange(location: 0, length: (s as NSString).length))
}

/// JS `s.replace(/pattern/g, template)` — the templates here never contain `$` or `\`.
private func emailReplaceAll(
    _ s: String, _ pattern: String, _ template: String, _ options: NSRegularExpression.Options = []
) -> String {
    guard let re = try? NSRegularExpression(pattern: pattern, options: options) else { return s }
    return re.stringByReplacingMatches(
        in: s, range: NSRange(location: 0, length: (s as NSString).length), withTemplate: template
    )
}

// ECMAScript WhiteSpace + LineTerminator, rather than Foundation's broader Unicode set.
private let emailJsSpacePattern = "[\\u0009-\\u000D\\u0020\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000\\uFEFF]"
private let emailJsSpaces = CharacterSet(charactersIn: "\u{0009}\u{000a}\u{000b}\u{000c}\u{000d} \u{00a0}\u{1680}\u{2000}\u{2001}\u{2002}\u{2003}\u{2004}\u{2005}\u{2006}\u{2007}\u{2008}\u{2009}\u{200a}\u{2028}\u{2029}\u{202f}\u{205f}\u{3000}\u{feff}")

private func emailIsJsSpace(_ code: UInt16) -> Bool {
    switch code {
    case 9...13, 32, 160, 5760, 8192...8202, 8232, 8233, 8239, 8287, 12288, 65279: return true
    default: return false
    }
}

/// The same three linear UTF-16 HTML passes as web emailHtmlText and Android EmailPreview.kt.
private func emailHtmlText(_ body: String, checkCancellation: () throws -> Void) throws -> String {
    let units = Array(body.utf16)
    var scanned = 0
    func checkpoint() throws {
        if scanned % 1024 == 0 { try checkCancellation() }
        scanned += 1
    }
    var lastClose = units.count - 1
    while lastClose >= 0 && units[lastClose] != 62 { try checkpoint(); lastClose -= 1 }
    var hasTag = false
    for i in 0..<max(0, lastClose - 1) {
        try checkpoint()
        let letter = units[i + 1] | 32
        if units[i] == 60 && letter >= 97 && letter <= 122 { hasTag = true; break }
    }
    if !hasTag { return body }
    let opening = Array("<style".utf16)
    let closing = Array("</style>".utf16)
    func markerAt(_ at: Int, _ marker: [UInt16]) -> Bool {
        if at + marker.count > units.count { return false }
        for k in marker.indices {
            let code = units[at + k]
            if (code >= 65 && code <= 90 ? code + 32 : code) != marker[k] { return false }
        }
        return true
    }
    var pieces: [String] = []
    var styleStart = -1
    var copied = 0
    var i = 0
    while i < units.count {
        try checkpoint()
        if styleStart < 0 && markerAt(i, opening) { styleStart = i }
        else if styleStart >= 0 && markerAt(i, closing) {
            pieces.append(String(decoding: units[copied..<styleStart], as: UTF16.self))
            copied = i + 8
            styleStart = -1
            i += 7
        }
        i += 1
    }
    pieces.append(String(decoding: units[copied...], as: UTF16.self))
    let withoutStyles = pieces.joined()
    let plainUnits = Array(withoutStyles.utf16)
    var text: [String] = []
    var tagStart = -1
    copied = 0
    for j in plainUnits.indices {
        try checkpoint()
        if tagStart < 0 && plainUnits[j] == 60 && j + 1 < plainUnits.count && plainUnits[j + 1] != 62 { tagStart = j }
        else if tagStart >= 0 && plainUnits[j] == 62 {
            text.append(String(decoding: plainUnits[copied..<tagStart], as: UTF16.self))
            text.append(" ")
            copied = j + 1
            tagStart = -1
        }
    }
    text.append(String(decoding: plainUnits[copied...], as: UTF16.self))
    try checkCancellation()
    return text.joined()
}

/// Key headers (lower-cased names) + a best-effort plain-text body: a text/plain MIME part is
/// preferred, else the HTML part with its tags stripped.
func parseEmail(_ raw: String) -> ParsedEmail {
    // Existing synchronous callers keep their interface; cancelled tasks produce no preview.
    (try? parseEmailChecked(raw, checkCancellation: { try Task.checkCancellation() }))
        ?? ParsedEmail(headers: [:], body: "")
}

/// Throwing entry point used by the viewer so cancellation can never become an unsupported file.
func parseEmailChecked(_ raw: String, checkCancellation: () throws -> Void) throws -> ParsedEmail {
    try checkCancellation()
    let rawNS = raw as NSString
    let sep = emailFirstMatch("\\r?\\n\\r?\\n", raw)?.range.location
    let headerBlock = sep.map { rawNS.substring(to: $0) } ?? raw
    var body = sep.map { emailReplaceAll(rawNS.substring(from: $0), "^\\r?\\n\\r?\\n", "") } ?? ""

    // Unfold folded headers, then pick the ones worth showing (a later duplicate wins).
    let unfolded = emailReplaceAll(headerBlock, "\\r?\\n[ \\t]+", " ")
    var headers: [String: String] = [:]
    let lines = (emailReplaceAll(unfolded, "\\r\\n", "\n") as NSString).components(separatedBy: "\n")
    for line in lines {
        try checkCancellation()
        // UTF-16 regions are consumed once; cancellation can interrupt even one long line.
        let units = Array(line.utf16)
        var colon = -1
        for i in units.indices {
            if i % 1024 == 0 { try checkCancellation() }
            let code = units[i]
            if code == 58 { colon = i; break }
            if code != 45 && !(code >= 65 && code <= 90) && !(code >= 97 && code <= 122) { break }
        }
        if colon <= 0 { continue }
        var valueStart = colon + 1
        while valueStart < units.count && emailIsJsSpace(units[valueStart]) {
            if valueStart % 1024 == 0 { try checkCancellation() }
            valueStart += 1
        }
        var valid = true
        for i in valueStart..<units.count {
            if i % 1024 == 0 { try checkCancellation() }
            let code = units[i]
            if code == 10 || code == 13 || code == 8232 || code == 8233 { valid = false; break }
        }
        if valid {
            headers[String(decoding: units[..<colon], as: UTF16.self).lowercased()] =
                String(decoding: units[valueStart...], as: UTF16.self)
        }
    }

    // If multipart, surface a text/plain part (else the text/html one).
    if let contentType = headers["content-type"],
       let bm = emailFirstMatch("boundary=\"?([^\";]+)\"?", contentType, .caseInsensitive) {
        let boundary = (contentType as NSString).substring(with: bm.range(at: 1))
        let parts = (body as NSString).components(separatedBy: "--\(boundary)")
        let plain = parts.first { emailFirstMatch("content-type:\(emailJsSpacePattern)*text/plain", $0, .caseInsensitive) != nil }
        let chosen = plain
            ?? parts.first { emailFirstMatch("content-type:\(emailJsSpacePattern)*text/html", $0, .caseInsensitive) != nil }
            ?? ""
        if let partSep = emailFirstMatch("\\r?\\n\\r?\\n", chosen)?.range.location {
            body = (chosen as NSString).substring(from: partSep)
        } else {
            body = chosen
        }
    }
    body = try emailHtmlText(body, checkCancellation: checkCancellation)
    body = emailReplaceAll(body, "=\\r?\\n", "")
    body = emailReplaceAll(body, "&nbsp;", " ")
    body = emailReplaceAll(body, "\\n{3,}", "\n\n")
    try checkCancellation()
    let capped = cappedPreviewText(body.trimmingCharacters(in: emailJsSpaces))
    return ParsedEmail(headers: headers, body: capped.text, truncated: capped.truncated)
}

/// The preview text every client shows for an email document: "From/To/Date/Subject: …" lines
/// (only those present), a blank line, then the body. Web builds the same string inline in
/// components/DocumentPreview.tsx.
func emailPreviewText(_ email: ParsedEmail) -> String {
    let head = ["from", "to", "date", "subject"]
        .compactMap { name -> String? in
            guard let value = email.headers[name], !value.isEmpty else { return nil }
            return "\(name.prefix(1).uppercased())\(name.dropFirst()): \(value)"
        }
        .joined(separator: "\n")
    return [head, email.body, email.truncated ? PREVIEW_SHORTENED_NOTE : ""].filter { !$0.isEmpty }.joined(separator: "\n\n")
}

/// The same, from a document's raw bytes (UTF-8 with invalid sequences replaced — web's
/// `blob.text()`).
func emailPreviewText(bytes: Data) -> String {
    emailPreviewText(parseEmail(String(decoding: bytes, as: UTF8.self)))
}
