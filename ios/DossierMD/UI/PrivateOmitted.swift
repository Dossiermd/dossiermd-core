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

/// `resource` is the last part of the path that isn't an id ("lab-panels"); `memberId` is whose
/// entries, or nil for a read of the whole family.
struct OmittedRead: Equatable {
    let resource: String
    let memberId: String?
}

/// What the read at `key` (a path with its query, and `#<hub id>` for a condition page) was for.
func omittedRead(_ key: String) -> OmittedRead? {
    let pieces = key.split(separator: "#", maxSplits: 1).map(String.init)
    let address = (pieces.first ?? "").split(separator: "?", maxSplits: 1).map(String.init)
    let parts = (address.first ?? "").split(separator: "/").map(String.init)
    guard let resource = parts.last(where: { UUID(uuidString: $0) == nil }) else { return nil }
    let inQuery = address.count > 1
        ? address[1].split(separator: "&").first { $0.hasPrefix("member_id=") }.map { String($0.dropFirst("member_id=".count)) }
        : nil
    let inPath = parts.firstIndex(of: "members").flatMap { $0 + 1 < parts.count ? parts[$0 + 1] : nil }
    return OmittedRead(
        resource: pieces.count > 1 ? "\(resource)/\(pieces[1])" : resource,
        memberId: (inQuery ?? inPath)?.lowercased()
    )
}

/// Written from the network's threads and read by views, so the set sits behind a lock and the
/// views hear of a change on the main queue.
final class PrivateOmitted: ObservableObject, @unchecked Sendable {
    static let shared = PrivateOmitted()

    private let lock = NSLock()
    private var reads: Set<String> = []
    private var restored: Set<String> = []

    private func update(_ change: (inout Set<String>) -> Void) {
        let changed = lock.withLock { () -> Bool in
            let before = reads
            change(&reads)
            return reads != before
        }
        if changed { DispatchQueue.main.async { self.objectWillChange.send() } }
    }

    /// Remember what the latest answer to this read said. A condition page's tiles are one address
    /// for every page of a person, so they are kept by `hubId`.
    func note(_ path: String, omitted: Bool, hubId: String? = nil) {
        guard let families = path.range(of: "/families/") else { return }
        let key = String(path[families.lowerBound...]) + (hubId.map { "#\($0)" } ?? "")
        update { reads in
            if omitted { reads.insert(key) } else { reads.remove(key) }
            return
        }
    }

    /// Forget everything, or one family's reads once this phone holds its private key.
    func clear(_ familyId: String? = nil) {
        guard let familyId else {
            lock.withLock { restored = [] }
            return update { $0 = [] }
        }
        update { $0 = $0.filter { !Self.isOf(familyId, $0) } }
    }

    /// What to keep beside the offline copy, which was read with the same keys.
    func saved(_ familyId: String) -> [String] {
        lock.withLock { reads.filter { Self.isOf(familyId, $0) }.sorted() }
    }

    /// Once for each start of the app: this phone's own reads are newer after that.
    func restore(_ familyId: String, _ saved: [String]) {
        guard lock.withLock({ restored.insert(familyId.lowercased()).inserted }) else { return }
        update { $0.formUnion(saved) }
    }

    /// Whether a read of one of `resources` left private entries out. With a person, only reads of
    /// that person count: a whole-family read can't say whose entries are missing. The offline copy
    /// is read as a whole family, so offline those count for everyone.
    @MainActor func has(_ resources: [String], _ memberId: String?) -> Bool {
        let person = OfflineState.shared.offline ? nil : memberId?.lowercased()
        return lock.withLock { reads }.contains { key in
            guard let read = omittedRead(key), resources.contains(read.resource) else { return false }
            return person == nil || read.memberId == person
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
    "history": PageReads(resources: ["family-history", "hereditary-risk"], family: true),
    "caregiver": PageReads(resources: ["overview"], family: true),
    "calendar": PageReads(resources: ["events"], family: true),
    "reminders": PageReads(resources: ["events", "supplements", "treatment-cycles"], family: true),
    "log": PageReads(resources: ["events"], family: true),
    "measurements": PageReads(resources: ["supplements", "supplement-intakes"]),
    "sleep": PageReads(resources: ["events"]),
    "journal": PageReads(resources: ["records"]),
    "screening": PageReads(resources: ["events", "hereditary-risk"]),
    "exercise": PageReads(resources: ["events"]),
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
    "medical-history": PageReads(resources: ["records", "events", "hubs"]),
    "labs": PageReads(resources: ["lab-panels", "lab-results"]),
    "supplements": PageReads(resources: ["supplements", "supplement-intakes"]),
    "medications": PageReads(resources: ["supplements", "supplement-intakes"]),
    "documents": PageReads(resources: ["documents", "collections", "records"], family: true),
    "document": PageReads(resources: ["records"], family: true),
    "collection": PageReads(resources: ["collections", "records"], family: true),
    "extract": PageReads(resources: ["documents"], family: true),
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
