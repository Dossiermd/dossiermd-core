import Foundation

// Twin: Android data/offline/RecordExplanationCache.kt.
final class RecordExplanationCache {
    struct Entry: Codable { let out: ExplanationOut; let savedAt: Int64 }
    struct Envelope: Codable {
        var version = 1
        var revision: Int64? = 0
        var entriesById: [String: Entry] = [:]
        var sourceIndex: [String: [String]] = [:]

        private enum CodingKeys: String, CodingKey { case version, revision, entriesById, sourceIndex }
        func encode(to encoder: Encoder) throws {
            var container = encoder.container(keyedBy: CodingKeys.self)
            try container.encode(version, forKey: .version)
            try container.encodeIfPresent(revision, forKey: .revision)
            // Apple's optimized keyed dictionary encoding drops this outer coding path.
            // An explicit nested encoder preserves the path used to restore exact canonical JSON.
            try entriesById.encode(to: container.superEncoder(forKey: .entriesById))
            try container.encode(sourceIndex, forKey: .sourceIndex)
        }
    }
    private let vault: OfflineVault
    init(_ vault: OfflineVault) { self.vault = vault }
    private func load(_ stamp: OfflineVault.ScopeStamp) -> Envelope {
        guard let user = stamp.user, let family = stamp.family,
              let json = vault.read(user, family, VaultDatasets.RECORD_EXPLANATIONS)?.json,
              var envelope = try? ExplanationJSONCodec.decode(Envelope.self, from: Data(json.utf8)), envelope.version == 1 else { return Envelope() }
        envelope.entriesById = envelope.entriesById.filter { explanationCacheEligible($0.value.out) }
        return envelope
    }
    private func save(_ stamp: OfflineVault.ScopeStamp, _ value: Envelope) throws {
        guard let user = stamp.user, let family = stamp.family else { return }
        var envelope = value
        envelope.sourceIndex = [:]
        for (id, entry) in envelope.entriesById {
            for source in entry.out.result?.sources ?? [] {
                envelope.sourceIndex["\(source.source.kind.rawValue):\(source.source.id)", default: []].append(id)
            }
        }
        vault.write(user, family, VaultDatasets.RECORD_EXPLANATIONS, String(decoding: try ExplanationJSONCodec.encode(envelope), as: UTF8.self))
    }
    func revision(_ stamp: OfflineVault.ScopeStamp) throws -> Int64 {
        try vault.withScope(stamp) { load(stamp).revision ?? 0 }
    }
    func withRevision<T>(_ stamp: OfflineVault.ScopeStamp, _ revision: Int64, _ action: () throws -> T) throws -> T {
        try vault.withScope(stamp) {
            guard (load(stamp).revision ?? 0) == revision else { throw ExplanationFenceMoved() }
            return try action()
        }
    }
    func get(_ stamp: OfflineVault.ScopeStamp, _ id: String) throws -> Entry? {
        try vault.withScope(stamp) { load(stamp).entriesById[id] }
    }
    func primary(_ stamp: OfflineVault.ScopeStamp, _ source: SourceRef) throws -> Entry? {
        try vault.withScope(stamp) { load(stamp).entriesById.values.filter { $0.out.result?.comparison == nil && $0.out.result?.sources.first?.source == source }.max { $0.savedAt < $1.savedAt } }
    }
    func comparison(_ stamp: OfflineVault.ScopeStamp, _ source: SourceRef) throws -> Entry? {
        try vault.withScope(stamp) { load(stamp).entriesById.values.filter { $0.out.result?.comparison != nil && $0.out.result?.sources.first?.source == source }.max { $0.savedAt < $1.savedAt } }
    }
    func questions(_ stamp: OfflineVault.ScopeStamp, _ member: String) throws -> [Entry] {
        try vault.withScope(stamp) { load(stamp).entriesById.values.filter { $0.out.result?.sources.first?.member_id == member && $0.out.result?.saved_question_indices.isEmpty == false }.sorted { $0.savedAt > $1.savedAt } }
    }
    func allIds(_ stamp: OfflineVault.ScopeStamp) throws -> [String] {
        try vault.withScope(stamp) { Array(load(stamp).entriesById.keys).sorted() }
    }
    func put(_ stamp: OfflineVault.ScopeStamp, _ out: ExplanationOut) throws {
        try vault.withScope(stamp) {
            var value = load(stamp)
            if explanationCacheEligible(out) { value.entriesById[out.id] = Entry(out: out, savedAt: Int64(Date().timeIntervalSince1970 * 1000)) }
            // Only an eviction moves the revision fence. Reading a queued or failed artifact that
            // was never saved evicts nothing, and bumping on it (every 2 s poll tick while one
            // generates) cancelled a concurrent discovery that DossierMD had answered.
            else if value.entriesById.removeValue(forKey: out.id) != nil { value.revision = (value.revision ?? 0) + 1 }
            try save(stamp, value)
        }
    }
    func removeIds(_ stamp: OfflineVault.ScopeStamp, _ ids: [String]) throws {
        try vault.withScope(stamp) { var value = load(stamp); if !ids.isEmpty { value.revision = (value.revision ?? 0) + 1 }; ids.forEach { value.entriesById.removeValue(forKey: $0) }; try save(stamp, value); if !ids.isEmpty { vault.explanationAuthorizationChanged() } }
    }
    func removeSource(_ stamp: OfflineVault.ScopeStamp, _ source: SourceRef) throws {
        try vault.withScope(stamp) {
            var value = load(stamp)
            let ids = value.sourceIndex["\(source.kind.rawValue):\(source.id)"] ?? []
            value.revision = (value.revision ?? 0) + 1
            ids.forEach { value.entriesById.removeValue(forKey: $0) }
            try save(stamp, value)
            vault.explanationAuthorizationChanged()
        }
    }
    /// Everything goes, and an answer on the wire can't come back: the revision outlives the entries.
    /// An envelope that can't be written is deleted instead. TWIN: Android RecordExplanationCache.forgetAll.
    func forgetAll(_ user: String, _ family: String) {
        vault.exclusively {
            let stamp = vault.scopeStamp()
            guard stamp.user == user, stamp.family == family else { return }
            var empty = Envelope()
            empty.revision = (load(stamp).revision ?? 0) + 1
            let json = (try? ExplanationJSONCodec.encode(empty)).map { String(decoding: $0, as: UTF8.self) }
            if json.map({ vault.write(user, family, VaultDatasets.RECORD_EXPLANATIONS, $0) }) != true {
                vault.remove(user, family, VaultDatasets.RECORD_EXPLANATIONS)
            }
        }
        vault.explanationAuthorizationChanged()
    }
    func reconcile(_ stamp: OfflineVault.ScopeStamp, _ requested: [String], _ statuses: [CacheStatusOut]) throws {
        let usable = Set(statuses.filter { $0.status == .usable }.map(\.id))
        try removeIds(stamp, requested.filter { !usable.contains($0) })
    }
}
