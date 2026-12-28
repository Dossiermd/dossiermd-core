import Foundation

// The words of the signed-in person's own journal, put into an archive on this phone before it is
// saved, and taken out again before an import. The server builds the archive but only ever holds those
// words sealed, so it can't add them and must not be sent them.
// TWIN: web `lib/archiveJournal.ts`, Android `data/ArchiveJournal.kt`; the server half is the
// `stored` members in `app/export/portable.py`. All read `tests/fixtures/archive_journal_v1.json`.

/// [unopened] is how many of the person's own entries kept their words sealed; nil when the file
/// could not be changed, because it is too large (ZIP64) or from a server that writes it another way.
func journalWordsNote(_ unopened: Int?) -> String? {
    switch unopened {
    case nil: return "The words of your journal could not be added to this file."
    case 0: return nil
    case 1: return "The words of 1 journal entry could not be opened on this device, so they are not in this file."
    case let count?: return "The words of \(count) journal entries could not be opened on this device, so they are not in this file."
    }
}

/// The journal and cycle days the server had to leave out of an archive, because their stored entry
/// is damaged: the count in its `X-Archive-Unreadable-Days` header.
func leftOutDaysNote(_ count: Int?) -> String? {
    switch count {
    case nil, 0: return nil
    case 1: return "1 damaged journal or cycle day could not be opened, so it is not in this file. The README in the file says which day."
    case let count?: return "\(count) damaged journal or cycle days could not be opened, so they are not in this file. The README in the file lists them."
    }
}

/// A downloaded archive or backup. `unreadableDays`: see `leftOutDaysNote`.
struct ArchiveDownload {
    var data: Data
    var unreadableDays: Int?
}

/// A ZIP this can't change; it is saved as it came.
private struct UnsupportedZip: Error {}

private func need(_ ok: Bool) throws {
    if !ok { throw UnsupportedZip() }
}

private let journalData = "data/journal_entries.json"
private let endLength = 22
private let zip64 = 0xffff_ffff

private func isJournalShard(_ name: String) -> Bool {
    let (prefix, suffix) = ("viewer/data/journal_entries-", ".js")
    guard name.hasPrefix(prefix), name.hasSuffix(suffix) else { return false }
    let number = name.dropFirst(prefix.count).dropLast(suffix.count)
    return !number.isEmpty && number.allSatisfy { $0.isASCII && $0.isNumber }
}

private extension Data {
    /// A little-endian number of [bytes] bytes at an offset the caller has checked.
    func number(_ at: Int, _ bytes: Int) -> Int {
        (0..<bytes).reduce(0) { $0 | Int(self[startIndex + at + $1]) << (8 * $1) }
    }

    mutating func setNumber(_ at: Int, _ value: Int) {
        for byte in 0..<4 { self[startIndex + at + byte] = UInt8((value >> (8 * byte)) & 0xff) }
    }

    func part(_ from: Int, _ to: Int) throws -> Data {
        try need(from >= 0 && from <= to && to <= count)
        return Data(self[(startIndex + from)..<(startIndex + to)])
    }
}

private struct ZipMember {
    let name: String
    /// Its place in the directory.
    let at: Int
    let offset: Int
    let size: Int
    /// Where its bytes start; set for the journal's members only.
    var start: Int?
}

private extension Data {
    func member(_ member: ZipMember) throws -> Data {
        guard let start = member.start else { throw UnsupportedZip() }
        return try part(start, start + member.size)
    }
}

/// Every member of the ZIP from its central directory, in file order.
private func readDirectory(_ zip: Data) throws -> (members: [ZipMember], directory: Data, end: Data, offset: Int) {
    let end = try zip.part(zip.count - endLength, zip.count)
    let (count, size, offset) = (end.number(10, 2), end.number(12, 4), end.number(16, 4))
    // The end record sits right behind the directory: no comment, and no ZIP64 records between them.
    try need(end.number(0, 4) == 0x0605_4b50 && offset + size + endLength == zip.count && count != 0xffff)
    let directory = try zip.part(offset, offset + size)
    var members: [ZipMember] = []
    var at = 0
    while at < size {
        try need(at + 46 <= size && directory.number(at, 4) == 0x0201_4b50)
        let nameLength = directory.number(at + 28, 2)
        let next = at + 46 + nameLength + directory.number(at + 30, 2) + directory.number(at + 32, 2)
        try need(next <= size)
        let name = String(decoding: try directory.part(at + 46, at + 46 + nameLength), as: UTF8.self)
        var member = ZipMember(name: name, at: at, offset: directory.number(at + 42, 4), size: directory.number(at + 24, 4))
        try need(member.offset < offset)
        if name == journalData || isJournalShard(name) {
            // Stored, not encrypted, its sizes in the header.
            try need(directory.number(at + 8, 2) == 0 && directory.number(at + 10, 2) == 0)
            let header = try zip.part(member.offset, member.offset + 30)
            try need(header.number(0, 4) == 0x0403_4b50)
            let start = member.offset + 30 + header.number(26, 2) + header.number(28, 2)
            try need(start + member.size <= offset)
            member.start = start
        }
        members.append(member)
        at = next
    }
    try need(members.count == count)
    return (members.sorted { $0.offset < $1.offset }, directory, end, offset)
}

private func zipCrc32(_ bytes: Data) -> Int {
    var crc: UInt32 = 0xffff_ffff
    for byte in bytes {
        crc ^= UInt32(byte)
        for _ in 0..<8 { crc = (crc >> 1) ^ (crc & 1 == 1 ? 0xedb8_8320 : 0) }
    }
    return Int(crc ^ 0xffff_ffff)
}

/// JSON in plain ASCII with no `<`, so a browser reads it the same inside a script file.
private func asciiJson(_ value: Any, pretty: Bool = false) throws -> Data {
    let options: JSONSerialization.WritingOptions = pretty ? [.sortedKeys, .prettyPrinted] : [.sortedKeys]
    let json = String(decoding: try JSONSerialization.data(withJSONObject: value, options: options), as: UTF8.self)
    var out = Data()
    for unit in json.utf16 {
        if unit < 0x7f, unit != 0x3c {
            out.append(UInt8(unit))
        } else {
            out.append(contentsOf: String(format: "\\u%04x", Int(unit)).utf8)
        }
    }
    return out
}

private typealias JournalRow = [String: Any]

private func ownSealed(_ row: JournalRow, _ userId: String) -> Bool {
    (row["text"] as? String ?? "").isEmpty && !(row["encrypted_text"] as? String ?? "").isEmpty
        && (row["author_user_id"] as? String)?.lowercased() == userId.lowercased()
}

/// Puts the person's own journal words in the archive. Other people's entries stay as they are.
/// Returns what [journalWordsNote] takes.
func addJournalWords(_ zip: inout Data, familyId: String, userId: String) throws -> Int? {
    var unopened = 0
    do {
        try rewriteJournal(&zip) { row in
            guard ownSealed(row, userId), let day = row["entry_date"] as? String,
                  let sealed = row["encrypted_text"] as? String else { return nil }
            let text = VaultCustody.decryptJournalText(
                authorUserId: userId, entryDateIso: day, encryptedTextB64: sealed, familyId: familyId, entryId: row["id"] as? String
            )
            if text == nil { unopened += 1 }
            return text
        }
        return unopened
    } catch is UnsupportedZip {
        return nil
    }
}

/// For an archive that another program zipped again: its words would reach the server.
let ARCHIVE_WORDS_STAY = "DossierMD can’t take the words of your journal out of this file before the upload, " +
    "so nothing was imported. " +
    "Import the archive exactly as you downloaded it."

/// Makes a picked file what an import sends: the plain archive without the words of sealed entries.
/// The server keeps the sealed text and must not see the words, so a protected archive is opened
/// here too, and a file this can't change is refused. An async function of no actor, so the work stays off the main thread.
func archiveForImport(_ archive: inout Data, passphrase: String) async throws {
    try openProtectedArchive(&archive, passphrase: passphrase)
    do {
        try rewriteJournal(&archive) { row in
            (row["text"] as? String ?? "").isEmpty || (row["encrypted_text"] as? String ?? "").isEmpty ? nil : ""
        }
    } catch is UnsupportedZip {
        throw RepositoryError(ARCHIVE_WORDS_STAY)
    }
}

private func parsed<T>(_ json: Data, _: T.Type) throws -> T {
    guard let value = try? JSONSerialization.jsonObject(with: json) as? T else { throw UnsupportedZip() }
    return value
}

/// Changes the `text` of each journal row that [textOf] answers for to its answer, in
/// `data/journal_entries.json` and the offline viewer's copy of it. In place: an archive can be large.
private func rewriteJournal(_ zip: inout Data, _ textOf: (JournalRow) -> String?) throws {
    var (members, directory, end, offset) = try readDirectory(zip)
    guard let data = members.first(where: { $0.name == journalData }) else { throw UnsupportedZip() }
    let rows = try parsed(zip.member(data), [JournalRow].self)
    var texts: [String: String] = [:]
    for row in rows {
        if let text = textOf(row), let id = row["id"] as? String { texts[id] = text }
    }
    if texts.isEmpty { return }
    func changed(_ list: [JournalRow]) -> [JournalRow] {
        list.map { row in
            guard let id = row["id"] as? String, let text = texts[id] else { return row }
            return row.merging(["text": text]) { _, new in new }
        }
    }

    // Everything is prepared before the first byte changes, so a ZIP this can't change stays whole.
    var changes: [(from: Int, to: Int, bytes: Data)] = []
    var shift = 0
    for (index, member) in members.enumerated() {
        try need(member.offset + shift < zip64)
        directory.setNumber(member.at + 42, member.offset + shift)
        let next = index + 1 < members.count ? members[index + 1].offset : offset
        guard let start = member.start else { continue }
        try need(start + member.size == next)
        let bytes: Data
        if member.at == data.at {
            bytes = try asciiJson(changed(rows), pretty: true)
        } else {
            // `_statement` in app/export/viewer.py: a call around the JSON, with "<!--" escaped as
            // no JSON reader accepts.
            let shard = String(decoding: try zip.member(member), as: UTF8.self)
            guard shard.hasSuffix("]);"), let from = shard.range(of: "{\"rows\":")?.lowerBound else { throw UnsupportedZip() }
            let json = shard[from...].dropLast(3).replacingOccurrences(of: "<\\!--", with: "<!--")
            var part = try parsed(Data(json.utf8), JournalRow.self)
            guard let list = part["rows"] as? [JournalRow] else { throw UnsupportedZip() }
            part["rows"] = changed(list)
            bytes = Data(shard[..<from].utf8) + (try asciiJson(part)) + Data("]);".utf8)
        }
        var header = try zip.part(member.offset, start)
        let crc = zipCrc32(bytes)
        for (at, value) in [(0, crc), (4, bytes.count), (8, bytes.count)] {
            header.setNumber(14 + at, value)
            directory.setNumber(member.at + 16 + at, value)
        }
        changes.append((member.offset, next, header + bytes))
        shift += bytes.count - member.size
    }
    try need(offset + shift < zip64)
    end.setNumber(16, offset + shift)
    changes.append((offset, zip.count, directory + end))
    for change in changes.reversed() {
        zip.replaceSubrange((zip.startIndex + change.from)..<(zip.startIndex + change.to), with: change.bytes)
    }
}
