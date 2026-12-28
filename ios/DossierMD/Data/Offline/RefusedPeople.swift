import Foundation

extension Notification.Name {
    /// Whom DossierMD refuses to show has changed.
    static let refusedPeopleChanged = Notification.Name("dossiermd.refusedPeopleChanged")
}

/// People DossierMD itself has said are gone (404) or not allowed (403). No saved copy may show them,
/// after a restart too, until DossierMD answers for them again: a lost connection is not permission.
/// A refusal is held in memory before it is written, so a full disk can't undo it.
/// TWIN: Android data/offline/RefusedPeople.kt.
final class RefusedPeople: @unchecked Sendable {
    private unowned let vault: OfflineVault
    // Guards the two below. Never held across a call into the vault.
    private let lock = NSLock()
    /// By [user, family]: each refused person's id and the status DossierMD answered with.
    private var states: [[String]: [String: Int]] = [:]
    private var refusals: Int64 = 0

    init(_ vault: OfflineVault) { self.vault = vault }

    /// Moves with every refusal. An answer asked for before the last one can't lift it.
    var epoch: Int64 { lock.withLock { refusals } }

    /// What is known without opening a file: for a screen that is drawing.
    func known(_ userId: String, _ familyId: String) -> [String: Int]? {
        lock.withLock { states[[userId, familyId]] }
    }

    /// Throws `SavedCopyUnreadableError` when the list is there and doesn't open: nobody saved may be
    /// shown then, because nothing says who was refused.
    func of(_ userId: String, _ familyId: String) throws -> [String: Int] {
        if let known = known(userId, familyId) { return known }
        let stored = vault.read(userId, familyId, VaultDatasets.REFUSED_PEOPLE)?.json
        var people: [String: Int] = [:]
        if let stored {
            guard let saved = try? JSONDecoder().decode([String: Int].self, from: Data(stored.utf8)) else { throw SavedCopyUnreadableError() }
            people = saved
        } else if vault.hasSnapshot(userId, familyId, VaultDatasets.REFUSED_PEOPLE) { throw SavedCopyUnreadableError() }
        return lock.withLock {
            // A refusal that landed while the file was being read is newer than the file.
            if let newer = states[[userId, familyId]] { return newer }
            states[[userId, familyId]] = people
            return people
        }
    }

    func refuse(_ userId: String, _ familyId: String, _ memberId: String, _ status: Int) {
        let changed = vault.exclusively { () -> Bool in
            guard let scope = vault.activeScope(), scope.user == userId, scope.family == familyId else { return false }
            lock.withLock { refusals += 1 }
            let before = try? of(userId, familyId)
            if before?[memberId] == status { return false }
            var after = before ?? [:]
            after[memberId] = status
            lock.withLock { states[[userId, familyId]] = after }
            // Saved explanations are found by record, not by person, and are only a cache.
            RecordExplanationCache(vault).forgetAll(userId, familyId)
            // What can't be remembered after a restart must have nothing left to show.
            if !save(userId, familyId, after) || before == nil { forgetCopies(userId, familyId) }
            return true
        }
        guard changed else { return }
        NotificationCenter.default.post(name: .refusedPeopleChanged, object: vault)
    }

    /// DossierMD answered for `memberIds` in a read that was sent when the epoch was `asked`.
    func answered(_ userId: String, _ familyId: String, _ memberIds: [String], asked: Int64) {
        let changed = vault.exclusively { () -> Bool in
            guard let scope = vault.activeScope(), scope.user == userId, scope.family == familyId, epoch == asked else { return false }
            let before = try? of(userId, familyId)
            if before == nil {
                // A locked phone can't open the list. That is not damage: it stands, and is read again later.
                if vault.open(userId, familyId, VaultDatasets.REFUSED_PEOPLE) == .cannotOpen(damaged: false) { return false }
                // Start again: whoever was on the list can't be told apart, so no older copy may stay.
                RecordExplanationCache(vault).forgetAll(userId, familyId)
                forgetCopies(userId, familyId)
            }
            let after = (before ?? [:]).filter { !memberIds.contains($0.key) }
            if after == before { return false }
            lock.withLock { states[[userId, familyId]] = after }
            if after.isEmpty { vault.remove(userId, familyId, VaultDatasets.REFUSED_PEOPLE) } else { _ = save(userId, familyId, after) }
            return true
        }
        if changed { NotificationCenter.default.post(name: .refusedPeopleChanged, object: vault) }
    }

    private func save(_ userId: String, _ familyId: String, _ people: [String: Int]) -> Bool {
        guard let data = try? JSONEncoder().encode(people) else { return false }
        return vault.write(userId, familyId, VaultDatasets.REFUSED_PEOPLE, String(decoding: data, as: UTF8.self))
    }

    /// Deletes every copy that holds people. The next refresh writes them again.
    private func forgetCopies(_ userId: String, _ familyId: String) {
        for name in vault.datasetFiles(withPrefix: "", userId, familyId)
        where VaultDatasets.OF_PEOPLE.contains(name) || VaultDatasets.OF_PEOPLE_PREFIXES.contains(where: name.hasPrefix) {
            vault.remove(userId, familyId, name)
        }
    }

    func forget(_ userId: String? = nil) {
        lock.withLock { states = userId == nil ? [:] : states.filter { $0.key.first != userId } }
    }
}

/// A saved answer less every row about a `refused` person, or nil when all of it is about one.
/// A person's own row is known by its `id`, every other by its `member_id`.
func withoutPeople(_ json: String, _ refused: Set<String>, _ dataset: String) throws -> String? {
    let key = dataset == VaultDatasets.MEMBERS ? "id" : "member_id"
    var leftOut = false
    func about(_ row: Any) -> Bool { ((row as? [String: Any])?[key] as? String).map(refused.contains) ?? false }
    func kept(_ value: Any) -> Any {
        if let rows = value as? [Any] {
            let others = rows.filter { !about($0) }
            if others.count < rows.count { leftOut = true }
            return others.map(kept)
        }
        if let parts = value as? [String: Any] { return parts.mapValues(kept) }
        return value
    }
    let answer = try JSONSerialization.jsonObject(with: Data(json.utf8), options: .fragmentsAllowed)
    guard !about(answer) else { return nil }
    var rest = kept(answer)
    // The records of everyone else are then not all the records of the family (`RecordsSnapshot`).
    if leftOut, dataset == VaultDatasets.RECORDS, var copy = rest as? [String: Any] {
        copy["people_left_out"] = true
        rest = copy
    }
    return String(decoding: try JSONSerialization.data(withJSONObject: rest, options: .fragmentsAllowed), as: UTF8.self)
}
