import Foundation

/// The highest emergency-approval `seq` this device has sealed or accepted, per signed-in user and
/// grant. Not secret: it only lets the automatic pass refuse an older approval a
/// server replays after a newer one was seen here. Ordinary UserDefaults, cleared at every session
/// end with the other local state (`LocalPHI.clearAll`). TWIN: Android `data/EmergencyApprovalSeqs.kt`
/// / web remembered approval seq.
///
/// Beside it, the highest emergency key epoch this device made keys for or accepted a snapshot
/// prepare at, per user and grant: a snapshot prepare at a lower epoch is refused, so a server that
/// kept an older epoch's wrapped key (one a contact may already hold) cannot have fresh data sealed
/// under it. Same store, same clearing. TWIN: Android `EmergencyApprovalSeqs` epoch.
enum EmergencyApprovalSeqs {
    static let prefix = "emergency_approval_seq|"
    private static let lock = NSLock()

    private static func key(_ userId: String, _ grantId: String) -> String {
        "\(prefix)\(userId.lowercased())|\(grantId.lowercased())"
    }

    /// The remembered seq, 0 when none.
    static func remembered(userId: String, grantId: String) -> Int {
        UserDefaults.standard.integer(forKey: key(userId, grantId))
    }

    /// Remember `seq` when it is higher than what is remembered; never lowers it.
    static func remember(userId: String, grantId: String, seq: Int) {
        lock.lock(); defer { lock.unlock() }
        let k = key(userId, grantId)
        if seq > UserDefaults.standard.integer(forKey: k) { UserDefaults.standard.set(seq, forKey: k) }
    }

    private static func epochKey(_ userId: String, _ grantId: String) -> String {
        "\(prefix)epoch|\(userId.lowercased())|\(grantId.lowercased())"
    }

    /// The remembered key epoch, 0 when none (a device with no memory accepts any).
    static func rememberedEpoch(userId: String, grantId: String) -> Int {
        UserDefaults.standard.integer(forKey: epochKey(userId, grantId))
    }

    /// Remember `epoch` when it is higher than what is remembered; never lowers it.
    static func rememberEpoch(userId: String, grantId: String, epoch: Int) {
        lock.lock(); defer { lock.unlock() }
        let k = epochKey(userId, grantId)
        if epoch > UserDefaults.standard.integer(forKey: k) { UserDefaults.standard.set(epoch, forKey: k) }
    }

    static func clear() {
        lock.lock(); defer { lock.unlock() }
        let defaults = UserDefaults.standard
        for k in defaults.dictionaryRepresentation().keys where k.hasPrefix(prefix) { defaults.removeObject(forKey: k) }
    }
}
