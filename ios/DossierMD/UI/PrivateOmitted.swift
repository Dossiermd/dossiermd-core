import SwiftUI

// Which reads came back without their private entries. A phone that holds no private key (after a
// 72-hour recovery) gets every list less its private entries, and the server says so in this
// response header; a page then says so too, because a list that looks whole can hide a medicine.
//
// TWIN: web `lib/privateOmitted.ts` ↔ Android `ui/PrivateOmitted.kt`: the header, the copy, the path
// rule and the reset, and for the two phones the pages, pinned by
// tests/fixtures/private_omitted_v1.json.

let PRIVATE_OMITTED_HEADER = "X-Vault-Private-Omitted"
let PRIVATE_OMITTED_MESSAGE =
    "Private entries are left out, because this device doesn't have the key for them."
/// What an empty list says then: nothing found is no proof that there is nothing.
let PRIVATE_NONE_SHOWN = "None shown. Private entries are left out."

private let LINKS = "document-links"
/// The resource of one record's linked files.
func linkedDocumentsOf(_ recordId: String) -> String { "\(LINKS)/\(recordId.lowercased())" }

/// `resource` is the last part of the path that isn't an id ("lab-panels"); `memberId` is whose
/// entries, or nil for a read of the whole family.
struct OmittedRead: Hashable {
    let resource: String
    let memberId: String?
}

/// What the read at `key` (a path with its query, and `#<hub id>` for a condition page) was for.
func omittedRead(_ key: String) -> OmittedRead? {
    let pieces = key.split(separator: "#", maxSplits: 1).map(String.init)
    let address = (pieces.first ?? "").split(separator: "?", maxSplits: 1).map(String.init)
    let parts = (address.first ?? "").split(separator: "/").map(String.init)
    guard let last = parts.last(where: { UUID(uuidString: $0) == nil }) else { return nil }
    // One record's linked files say so on that record only.
    let resource = last == LINKS
        ? parts.firstIndex(of: "records").map { linkedDocumentsOf(parts[$0 + 1]) } ?? last
        : last
    let inQuery = address.count > 1
        ? address[1].split(separator: "&").first { $0.hasPrefix("member_id=") }.map { String($0.dropFirst("member_id=".count)) }
        : nil
    let inPath = parts.firstIndex(of: "members").flatMap { $0 + 1 < parts.count ? parts[$0 + 1] : nil }
    return OmittedRead(
        resource: pieces.count > 1 ? "\(resource)/\(pieces[1])" : resource,
        memberId: (inQuery ?? inPath)?.lowercased()
    )
}

/// What a page changes while it asks the same question.
private let MOVING: Set<String> = ["start", "end", "since", "until", "q"]

/// The same question asked again, whatever its dates or search words are now: the same list, person,
/// filters and page.
func omittedReadShape(_ key: String) -> String {
    let pieces = key.split(separator: "#", maxSplits: 1).map(String.init)
    let address = (pieces.first ?? "").split(separator: "?", maxSplits: 1).map(String.init)
    let names = (address.count > 1 ? address[1] : "").split(separator: "&").map { pair -> String in
        let name = String(pair.split(separator: "=", maxSplits: 1).first ?? "")
        return MOVING.contains(name) ? name : String(pair)
    }
    return "\(address.first ?? "")?\(names.sorted().joined(separator: "&"))#\(pieces.count > 1 ? pieces[1] : "")".lowercased()
}

/// Written from the network's threads and read by views, so the set sits behind a lock and the
/// views hear of a change on the main queue.
final class PrivateOmitted: ObservableObject, @unchecked Sendable {
    static let shared = PrivateOmitted()

    private let lock = NSLock()
    private var reads: Set<String> = []
    /// The offline copies of `family` that lack private entries: dataset to resource. Each entry
    /// changes only when its copy is written again (`VaultSync.writeCopy`).
    private var saved: [String: String] = [:]
    /// The resources of `saved` when the phone came back online: rows from those copies can still
    /// be on screen, so each counts until the page's own read of that list (`readLive`) or the next
    /// page.
    private var fromCopies: Set<String> = []
    private var readLive: Set<OmittedRead> = []
    /// The family on screen.
    private var family: String?
    /// The `reads` answered before the private key arrived: their rows are still short.
    private var beforeKey: Set<String> = []
    private var keyArrivals = 0

    /// How often a private key has arrived: taken when a read is sent, for `note`.
    var arrivals: Int { lock.withLock { keyArrivals } }
    private var answers: [OmittedRead: Int] = [:]

    private func announce() { DispatchQueue.main.async { self.objectWillChange.send() } }

    /// Remember what the latest answer to this read said. A condition page's tiles are one address
    /// for every page of a person, so they are kept by `hubId`.
    func note(_ path: String, omitted: Bool, hubId: String? = nil, sentAt: Int? = nil) {
        guard let families = path.range(of: "/families/") else { return }
        let key = String(path[families.lowerBound...]) + (hubId.map { "#\($0)" } ?? "")
        let read = omittedRead(key)
        let (changed, late) = lock.withLock { () -> (Bool, Bool) in
            let before = (reads, readLive)
            let late = omitted && sentAt.map { $0 != keyArrivals } ?? false
            if let read {
                if omitted { answers[read, default: 0] += 1 }
                if fromCopies.contains(read.resource), Self.wholeList(key), let family, Self.isOf(family, key) {
                    readLive.insert(read)
                }
            }
            if omitted {
                if late { beforeKey.insert(key) } else { beforeKey.remove(key) }
                reads.insert(key)
            } else {
                // A page can ask again with other dates, and never repeat the address noted before
                // the key.
                let again = beforeKey.isEmpty ? nil : omittedReadShape(key)
                let ended = reads.filter { $0 == key || (beforeKey.contains($0) && omittedReadShape($0) == again) }
                beforeKey.subtract(ended)
                reads.subtract(ended)
            }
            return (before != (reads, readLive), late)
        }
        if changed { announce() }
        if late { Task { @MainActor in OfflineState.shared.refreshReads() } }
    }

    /// How many answers so far left something out of `resource`: a rise across a fetch means that
    /// fetch did (or one beside it, which errs towards saying so).
    func answers(_ resource: String) -> Int {
        lock.withLock { answers.reduce(0) { $1.key.resource == resource ? $0 + $1.value : $0 } }
    }

    /// The same for the reads of one person, or with nil of the whole family.
    func answers(_ resource: String, _ memberId: String?) -> Int {
        lock.withLock { answers[OmittedRead(resource: resource, memberId: memberId?.lowercased())] ?? 0 }
    }

    /// Forget everything: another login's lists.
    func clear() {
        lock.withLock {
            reads = []
            beforeKey = []
            saved = [:]
            fromCopies = []
            readLive = []
            family = nil
        }
        announce()
    }

    /// This phone now holds the family's private key. Rows already read are still short, so each
    /// note stays until its list is read again, which is asked for here.
    func keyArrived(_ familyId: String) {
        let short = lock.withLock { () -> Bool in
            keyArrivals += 1
            let short = reads.filter { Self.isOf(familyId, $0) }
            beforeKey.formUnion(short)
            return !short.isEmpty
        }
        if short { Task { @MainActor in OfflineState.shared.refreshReads() } }
    }

    /// The phone is back online, with rows from the offline copies still on screen.
    func backOnline() {
        lock.withLock {
            fromCopies = Set(saved.values)
            readLive = []
        }
        announce()
    }

    /// Another page is on screen, and it reads its own lists: rows short from before the key or
    /// from an offline copy went with the page before it.
    func pageOpened() {
        let changed = lock.withLock { () -> Bool in
            let had = !beforeKey.isEmpty || !fromCopies.isEmpty
            reads.subtract(beforeKey)
            beforeKey = []
            fromCopies = []
            return had
        }
        if changed { announce() }
    }

    /// The family on screen, and which of its offline copies lack private entries.
    func show(_ familyId: String, _ copies: [String: String]) {
        lock.withLock {
            if family != familyId { fromCopies = [] }
            family = familyId
            saved = copies
        }
        announce()
    }

    /// Whether a read of one of `resources` left private entries out. With a person, only reads of
    /// that person count: a whole-family read can't say whose entries are missing. The offline copy
    /// is read as a whole family, so offline it counts for everyone.
    @MainActor func has(_ resources: [String], _ memberId: String?) -> Bool {
        let offline = OfflineState.shared.offline
        let (reads, saved, fromCopies, family) = lock.withLock { (self.reads, self.saved, self.fromCopies, self.family) }
        let live = lock.withLock { readLive }
        if offline, saved.values.contains(where: { resources.contains($0) }) { return true }
        if !offline, fromCopies.contains(where: {
            resources.contains($0) && !live.contains(OmittedRead(resource: $0, memberId: memberId?.lowercased()))
        }) { return true }
        let person = offline ? nil : memberId?.lowercased()
        return reads.contains { key in
            guard let read = omittedRead(key), resources.contains(read.resource) else { return false }
            guard let person else { return family.map { Self.isOf($0, key) } ?? true }
            return read.memberId == person
        }
    }

    /// Whether the page of `resource` at `offset` left private entries out: it can then be short,
    /// or empty, without being the last.
    func pageLeftOut(_ familyId: String, _ resource: String, offset: Int) -> Bool {
        lock.withLock { reads }.contains { key in
            guard Self.isOf(familyId, key), omittedRead(key)?.resource == resource else { return false }
            let query = key.split(separator: "?", maxSplits: 1).dropFirst().first ?? ""
            let at = query.split(separator: "&").first { $0.hasPrefix("offset=") }.flatMap { Int($0.dropFirst("offset=".count)) }
            return (at ?? 0) == offset
        }
    }

    /// Not a count or one filtered part, which says nothing about the rows on screen.
    private static func wholeList(_ key: String) -> Bool {
        let pieces = key.split(separator: "?", maxSplits: 1)
        guard pieces.count > 1 else { return true }
        return pieces[1].split(separator: "&").allSatisfy { pair in
            let name = String(pair.split(separator: "=", maxSplits: 1).first ?? "")
            return pair != "limit=1" && (MOVING.contains(name) || ["member_id", "limit", "offset"].contains(name))
        }
    }

    private static func isOf(_ familyId: String, _ key: String) -> Bool {
        key.lowercased().hasPrefix("/families/\(familyId.lowercased())/")
    }
}

/// `resources` are the lists a page shows that can hold private entries. `family`: it shows the
/// whole family, or reads it whole and picks one person's entries out.
struct PageReads: Equatable {
    let resources: [String]
    var family = false
}

private let EVERYTHING = [
    "records", "documents", "collections", "lab-panels", "lab-results", "supplements", "supplement-intakes",
    "events", "cycle-logs", "pregnancies", "treatment-cycles", "genetic-variants", "hubs", "hereditary-risk",
]

/// By the first part of the route. TWIN: Android `PAGES_WITH_PRIVATE_ENTRIES`.
let PAGES_WITH_PRIVATE_ENTRIES: [String: PageReads] = [
    "home": PageReads(resources: ["records", "supplements", "supplement-intakes", "events", "treatment-cycles", "cycle-logs", "pregnancies"], family: true),
    "me": PageReads(resources: ["records", "supplements", "supplement-intakes", "events"]),
    "trends": PageReads(resources: ["supplements", "supplement-intakes", "treatment-cycles", "cycle-logs", "pregnancies"]),
    "records": PageReads(resources: ["records", "supplements", "lab-panels", "documents"]),
    "all-entries": PageReads(resources: ["supplements", "supplement-intakes"]),
    "people": PageReads(resources: EVERYTHING, family: true),
    "person": PageReads(resources: EVERYTHING),
    "family-tree": PageReads(resources: ["records"], family: true),
    "history": PageReads(resources: ["family-history", "hereditary-risk", "records"], family: true),
    "caregiver": PageReads(resources: ["overview"], family: true),
    "calendar": PageReads(resources: ["events"], family: true),
    "reminders": PageReads(resources: ["events", "supplements", "treatment-cycles"], family: true),
    "log": PageReads(resources: ["events"], family: true),
    "measurements": PageReads(resources: ["supplements", "supplement-intakes"]),
    "sleep": PageReads(resources: ["events"]),
    "journal": PageReads(resources: ["records"]),
    "screening": PageReads(resources: ["events", "hereditary-risk"]),
    "exercise": PageReads(resources: ["events"]),
    "assessments": PageReads(resources: ["events"]),
    "nutrition": PageReads(resources: ["supplements"]),
    "hubs": PageReads(resources: ["hubs"]),
    "condition": PageReads(resources: ["records", "hubs"], family: true),
    "treatments": PageReads(resources: ["treatment-cycles"]),
    "genetics": PageReads(resources: ["genetic-variants"]),
    "careteam": PageReads(resources: ["records"], family: true),
    "allergies": PageReads(resources: ["records"], family: true),
    "yearreview": PageReads(resources: ["events", "supplements"]),
    "cycle": PageReads(resources: ["cycle-logs", "events", "pregnancies"]),
    "intimacy": PageReads(resources: ["cycle-logs"]),
    "pregnancy": PageReads(resources: ["pregnancies"]),
    "medical-history": PageReads(resources: ["records", "events", "lab-panels", "hubs"]),
    "labs": PageReads(resources: ["lab-panels", "lab-results"]),
    "supplements": PageReads(resources: ["supplements", "supplement-intakes"]),
    "medications": PageReads(resources: ["supplements", "supplement-intakes"]),
    "documents": PageReads(resources: ["documents", "collections", "records"], family: true),
    "document": PageReads(resources: ["records"], family: true),
    "collection": PageReads(resources: ["collections", "records"], family: true),
    "extract": PageReads(resources: ["documents"], family: true),
    "search": PageReads(resources: ["search"], family: true),
    "notifications": PageReads(resources: ["notifications"], family: true),
]

/// One quiet line: this page left private entries out. Never dismissible, because a page that looks
/// whole could hide a medicine. TWIN: web `PrivateOmittedLine` ↔ Android `PrivateOmittedLine`.
struct PrivateOmittedLine: View {
    let resources: [String]
    let memberId: String?
    @ObservedObject private var omitted = PrivateOmitted.shared
    @ObservedObject private var offline = OfflineState.shared

    init(resources: [String], memberId: String?) {
        self.resources = resources
        self.memberId = memberId
    }

    var body: some View {
        if omitted.has(resources, memberId) {
            HStack(spacing: 8) {
                Image(systemName: "lock")
                    .font(.caption)
                    .accessibilityHidden(true)
                Text(PRIVATE_OMITTED_MESSAGE).font(.caption)
            }
            .foregroundStyle(.secondary)
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 6)
            .accessibilityElement(children: .combine)
            .accessibilityIdentifier("private.omitted")
        }
    }
}

/// The line for the page at `route`, mounted once in the shell.
struct PagePrivateOmittedLine: View {
    let route: String
    let activeId: String?
    let selfId: String?

    var body: some View {
        let parsed = parseRoute(route)
        if let reads = PAGES_WITH_PRIVATE_ENTRIES[parsed.base] {
            let hub = parsed.base == "hubs" ? parsed.args.first.map { $0.removingPercentEncoding ?? $0 } : nil
            let person = parsed.base == Dest.Me.route ? selfId : explicitMemberId(in: route) ?? activeId ?? selfId
            PrivateOmittedLine(
                resources: hub.map { ["hub-data/\($0)"] } ?? reads.resources,
                memberId: reads.family || hub != nil ? nil : person
            )
            .padding(.horizontal, 16)
        }
    }
}
