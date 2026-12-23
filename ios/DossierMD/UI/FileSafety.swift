import Foundation

// Twin: app/services/file_safety.py ↔ web/src/lib/fileSafety.ts ↔ Android ui/FileSafety.kt.
// classifyFile AND safeFileName change together. Identification never grants scan approval.
let FILE_SIGNATURE_BYTES = 65_536
let UNSUPPORTED_PREVIEW_COPY = "This file cannot be previewed. Download it to open it with a compatible app."
struct FileSafety: Equatable {
    let contentType: String
    let suffix: String
    let previewKind: String
    let disposition: String
    var scanEligible: Bool = true
}
let BINARY_SAFETY = FileSafety(contentType: "application/octet-stream", suffix: "bin", previewKind: "unsupported", disposition: "attachment")
private let fileTypes: [String: FileSafety] = [
    "png": FileSafety(contentType: "image/png", suffix: "png", previewKind: "image", disposition: "inline"),
    "jpg": FileSafety(contentType: "image/jpeg", suffix: "jpg", previewKind: "image", disposition: "inline"),
    "jpeg": FileSafety(contentType: "image/jpeg", suffix: "jpg", previewKind: "image", disposition: "inline"),
    "webp": FileSafety(contentType: "image/webp", suffix: "webp", previewKind: "image", disposition: "inline"),
    "gif": FileSafety(contentType: "image/gif", suffix: "gif", previewKind: "image", disposition: "inline"),
    "bmp": FileSafety(contentType: "image/bmp", suffix: "bmp", previewKind: "image", disposition: "inline"),
    // Named, but never inline: only Safari can draw it in a browser.
    "heic": FileSafety(contentType: "image/heic", suffix: "heic", previewKind: "unsupported", disposition: "attachment"),
    "heif": FileSafety(contentType: "image/heic", suffix: "heic", previewKind: "unsupported", disposition: "attachment"),
    "pdf": FileSafety(contentType: "application/pdf", suffix: "pdf", previewKind: "pdf", disposition: "inline"),
    "txt": FileSafety(contentType: "text/plain", suffix: "txt", previewKind: "text", disposition: "inline"),
    "csv": FileSafety(contentType: "text/csv", suffix: "txt", previewKind: "text", disposition: "inline"),
    "md": FileSafety(contentType: "text/markdown", suffix: "txt", previewKind: "text", disposition: "inline"),
    "log": FileSafety(contentType: "text/plain", suffix: "txt", previewKind: "text", disposition: "inline"),
    "json": FileSafety(contentType: "application/json", suffix: "txt", previewKind: "text", disposition: "inline"),
    "ket": FileSafety(contentType: "text/plain", suffix: "txt", previewKind: "text", disposition: "inline"),
    "docx": FileSafety(contentType: "application/vnd.openxmlformats-officedocument.wordprocessingml.document", suffix: "docx", previewKind: "docx", disposition: "attachment"),
    "rtf": FileSafety(contentType: "application/rtf", suffix: "rtf", previewKind: "rtf", disposition: "attachment"),
    "eml": FileSafety(contentType: "message/rfc822", suffix: "eml", previewKind: "email", disposition: "attachment"),
    "cda": FileSafety(contentType: "application/x-cdax", suffix: "cdax", previewKind: "cda", disposition: "attachment"),
    "cdax": FileSafety(contentType: "application/x-cdax", suffix: "cdax", previewKind: "cda", disposition: "attachment"),
    "dcm": FileSafety(contentType: "application/dicom", suffix: "dcm", previewKind: "dicom", disposition: "attachment"),
    "dicom": FileSafety(contentType: "application/dicom", suffix: "dcm", previewKind: "dicom", disposition: "attachment"),
]
func fileMetadata(filename: String, declaredType: String?) -> FileSafety {
    // Unicode scalars throughout, like the Python/TS/Kotlin twins' code points: a Character is a
    // grapheme cluster ("\r\n" is ONE Character), so Character trimming and splitting can disagree.
    var name = Array(filename.unicodeScalars)
    let trailing = ". \t\r\n\u{0b}\u{0c}".unicodeScalars
    while let last = name.last, trailing.contains(last) { name.removeLast() }
    if name.contains(where: { $0.value < 32 || $0.value == 127 || $0 == "/" || $0 == "\\" }) { return BINARY_SAFETY }
    guard let dot = name.lastIndex(of: "."),
          let spec = fileTypes[String(String.UnicodeScalarView(name[(dot + 1)...])).lowercased()] else { return BINARY_SAFETY }
    let mime = (declaredType ?? "").components(separatedBy: ";")[0].trimmingCharacters(in: CharacterSet(charactersIn: " \t")).lowercased()
    var compatible = ["", "application/octet-stream", spec.contentType]
    if spec.previewKind == "text" { compatible.append("text/plain") }
    if spec.suffix == "heic" { compatible.append("image/heif") }
    if spec.previewKind == "rtf" { compatible.append("text/rtf") }
    if spec.previewKind == "cda" { compatible.append("application/hl7-v3+xml") }
    guard compatible.contains(mime) else { return BINARY_SAFETY }
    return FileSafety(contentType: spec.previewKind == "text" ? "text/plain" : spec.contentType, suffix: spec.suffix, previewKind: spec.previewKind, disposition: spec.disposition)
}
private let fileVr = Set("AE AS AT CS DA DS DT FD FL IS LO LT OB OD OF OL OV OW PN SH SL SQ SS ST SV TM UC UI UL UN UR US UT UV".components(separatedBy: " "))
private let fileLongVr = Set("OB OD OF OL OV OW SQ UC UN UR UT".components(separatedBy: " "))
private func dicomSignature(_ b: [UInt8]) -> Bool {
    let size = min(b.count, 132)
    if size >= 132 && Array(b[128..<132]) == Array("DICM".utf8) { return true }
    guard size >= 8 else { return false }
    func number(_ start: Int, _ count: Int, _ little: Bool) -> UInt64 {
        var result: UInt64 = 0
        for i in 0..<count { result = (result << 8) | UInt64(b[little ? start + count - 1 - i : start + i]) }
        return result
    }
    for little in [true, false] {
        let group = number(0, 2, little), element = number(2, 2, little)
        guard group == 2 || group == 8 else { continue }
        let vr = String(bytes: b[4..<6], encoding: .isoLatin1) ?? ""
        if fileVr.contains(vr) {
            if fileLongVr.contains(vr) {
                if size >= 12 && b[6] == 0 && b[7] == 0 && number(8, 4, little) <= UInt64(size - 12) { return true }
            } else if number(6, 2, little) <= UInt64(size - 8) { return true }
        } else if group == 8 && [UInt64(5), 22, 24].contains(element) && number(4, 4, little) <= UInt64(size - 8) { return true }
    }
    return false
}
private func validFileUtf8(_ b: [UInt8]) -> Bool {
    guard !b.isEmpty && !b.contains(0) else { return false }
    // Validate scalar ranges while allowing only a truncated final sequence at the prefix cap.
    var i = 0
    while i < b.count {
        let c = b[i]
        if c < 0x80 { i += 1; continue }
        let length = c >= 0xc2 && c <= 0xdf ? 2 : c >= 0xe0 && c <= 0xef ? 3 : c >= 0xf0 && c <= 0xf4 ? 4 : 0
        if length == 0 { return false }
        for j in 1..<length {
            if i + j >= b.count { return b.count == FILE_SIGNATURE_BYTES }
            let v = b[i + j]
            if v < 0x80 || v > 0xbf { return false }
            if j == 1 && ((c == 0xe0 && v < 0xa0) || (c == 0xed && v > 0x9f) || (c == 0xf0 && v < 0x90) || (c == 0xf4 && v > 0x8f)) { return false }
        }
        i += length
    }
    return true
}
/// An ISO file whose `ftyp` box names an HEVC still-image brand (AVIF names none).
private func heicSignature(_ b: [UInt8]) -> Bool {
    guard b.count >= 8, Array(b[4..<8]) == Array("ftyp".utf8) else { return false }
    let box = b[0..<4].reduce(0) { ($0 << 8) | Int($1) }
    let end = min(b.count, box)
    let brands = ["heic", "heix", "heim", "heis"].map { Array($0.utf8) }
    // The major brand, then (past the 4-byte minor version) the compatible brands.
    return stride(from: 8, through: end - 4, by: 4).contains { i in
        i != 12 && brands.contains(Array(b[i..<(i + 4)]))
    }
}
private func fileSignature(_ s: FileSafety, _ b: [UInt8]) -> Bool {
    func starts(_ values: [UInt8], _ offset: Int = 0) -> Bool {
        b.count >= offset + values.count && Array(b[offset..<(offset + values.count)]) == values
    }
    if s.previewKind == "text" { return validFileUtf8(b) }
    if s.previewKind == "dicom" { return dicomSignature(b) }
    if s.previewKind == "email" {
        guard !b.contains(0) else { return false }
        let text = String(decoding: b.map { UInt16($0) }, as: UTF16.self).replacingOccurrences(of: "\r\n", with: "\n")
        guard let end = text.range(of: "\n\n") else { return false }
        var seen = false
        for line in text[..<end.lowerBound].components(separatedBy: "\n") {
            if line.hasPrefix(" ") || line.hasPrefix("\t") { if !seen { return false }; continue }
            guard let colon = line.firstIndex(of: ":"), colon != line.startIndex,
                  line[..<colon].unicodeScalars.allSatisfy({ $0.value >= 33 && $0.value <= 126 }) else { return false }
            seen = true
        }
        return seen
    }
    if s.previewKind == "cda" {
        // On BYTES, exactly like Python's `_cda`: a Character trim never strips a lone "\n",
        // because " \t\r\n" holds the single Character "\r\n" (goldens FS28/FS29).
        let space: Set<UInt8> = [0x20, 0x09, 0x0d, 0x0a]
        var prefix = ArraySlice(b)
        if prefix.starts(with: [0xef, 0xbb, 0xbf]) { prefix = prefix.dropFirst(3) }
        prefix = prefix.drop(while: { space.contains($0) })
        if prefix.starts(with: Array("<?xml ".utf8)) {
            var close: Int? = nil
            var i = prefix.startIndex
            while i + 1 < prefix.endIndex {
                if prefix[i] == 0x3f && prefix[i + 1] == 0x3e { close = i; break }
                i += 1
            }
            guard let end = close else { return false }
            prefix = prefix[(end + 2)...].drop(while: { space.contains($0) })
        }
        let text = String(decoding: prefix.map { UInt16($0) }, as: UTF16.self)
        return text.range(of: "^<(?:[A-Za-z_][A-Za-z0-9_.-]*:)?ClinicalDocument(?=[ \t\r\n/>])", options: .regularExpression) != nil
    }
    switch s.suffix {
    case "png": return starts([137, 80, 78, 71, 13, 10, 26, 10])
    case "jpg": return starts([255, 216, 255])
    case "heic": return heicSignature(b)
    case "webp": return starts(Array("RIFF".utf8)) && starts(Array("WEBP".utf8), 8)
    case "gif": return starts(Array("GIF87a".utf8)) || starts(Array("GIF89a".utf8))
    case "bmp": return starts(Array("BM".utf8))
    case "pdf": return starts(Array("%PDF-".utf8))
    case "docx": return starts([80, 75, 3, 4])
    case "rtf": return starts(Array("{\\rtf".utf8))
    default: return false
    }
}
func classifyFile(filename: String, declaredType: String?, head: Data) -> FileSafety {
    precondition(head.count <= FILE_SIGNATURE_BYTES, "file_signature_limit")
    let safety = fileMetadata(filename: filename, declaredType: declaredType)
    return fileSignature(safety, Array(head)) ? safety : BINARY_SAFETY
}
struct UnsafeFileIdError: Error {}
/// The name becomes a path component (cache, share, exporter title), so only a canonical UUID may
/// be one: anything else throws rather than reaching a file URL. TWIN: web/Android `safeFileName`.
func safeFileName(fileId: String, safety: FileSafety) throws -> String {
    guard fileId.utf8.count == 36, UUID(uuidString: fileId) != nil else { throw UnsafeFileIdError() }
    return "\(fileId.lowercased()).\(safety.suffix)"
}
enum GeneratedFileFormat: String { case zip, enc, json, csv, md, pdf }
func generatedFileSafety(_ format: GeneratedFileFormat) -> FileSafety {
    let mime: String
    switch format {
    case .zip: mime = "application/zip"
    case .enc: mime = "application/octet-stream"
    case .json: mime = "application/json"
    case .csv: mime = "text/csv"
    case .md: mime = "text/markdown"
    case .pdf: mime = "application/pdf"
    }
    return FileSafety(contentType: mime, suffix: format.rawValue, previewKind: "unsupported", disposition: "attachment", scanEligible: false)
}

// Twin: web classifyBlob and Android classifyStoredFile; preserve the server's binary refusal.
func classifyStoredFile(filename: String, declaredType: String?, head: Data) -> FileSafety {
    if declaredType?.components(separatedBy: ";")[0].trimmingCharacters(in: .whitespacesAndNewlines).lowercased() == "application/octet-stream" { return BINARY_SAFETY }
    return classifyFile(filename: filename, declaredType: declaredType, head: head)
}

// Server photo responses have no original filename; apply the same closed raster set as Android.
func hasRasterSignature(_ bytes: Data) -> Bool {
    let head = Data(bytes.prefix(FILE_SIGNATURE_BYTES))
    return ["png", "jpg", "webp", "gif", "bmp"].contains { classifyFile(filename: "photo.\($0)", declaredType: nil, head: head).previewKind == "image" }
}
