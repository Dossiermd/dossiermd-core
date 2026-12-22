import SwiftUI

/// The ONE session-scoped home of every retained create attempt:
/// switching person KEEPS an unresolved attempt — hidden while another person is shown, restored
/// with the SAME key on return — and only the session boundary (sign-out, lock, account or family
/// switch) erases it. Entries are keyed by the attempt owner's subject + endpoint (+ a row for
/// per-row writes such as one regimen's earlier dose), inside one session generation and family
/// (never the owner's userId, whose source differs between hosts); a session boundary or a change
/// of signed-in user or family ([adoptSession]) erases them all.
///
/// Hosts bind their attempt here instead of `@State`:
/// ```
/// @ObservedObject private var submitStore = CreateSubmitStore.shared
/// private var submit: CreateSubmit {
///     get { submitStore[writeOwner] } nonmutating set { submitStore[writeOwner] = newValue }
/// }
/// ```
/// attach `.retainsCreateSubmit(owner:onShow:)` — it hides the owner's attempts when the owner
/// stops being shown (a person switch, or the form leaving the screen) and reseeds the form from a
/// restored snapshot — and apply each send's answer with [settle], the shared late-answer guard.
///
/// Canonical in-flight rule (all three clients): a send still on the wire when its attempt is
/// hidden becomes UNKNOWN and its late answer is ignored; Retry resends the same key and bytes.
/// TWIN: Android `ui/CreateFormMemory.kt` CreateFormMemoryStore + `FormWriteState.hide` / web
/// `useFormWrite` parked owners.
@MainActor final class CreateSubmitStore: ObservableObject {
    static let shared = CreateSubmitStore()

    /// Keyed by session generation + family, then subject, endpoint and row ([slot]). The scope is
    /// ONLY generation + family: hosts build an owner's userId from different sources (the vault
    /// scope, which can be absent and appear mid-session, or the session's user), so a userId never
    /// selects or erases an entry. An entry of another generation or family is simply never read;
    /// entries are erased only at the session boundary ([TokenStore.sessionBoundaryChanged]) or when
    /// the signed-in user or family changes ([adoptSession]) — never on a mismatch seen by a read or
    /// a write.
    @Published private var entries: [String: CreateSubmit] = [:]
    /// user|family of the session the entries belong to ([adoptSession]).
    private var session: String?
    private var boundary: NSObjectProtocol?

    init(observeSessionBoundary: Bool = true) {
        guard observeSessionBoundary else { return }
        // Every TokenStore posts this at a session boundary (sign-out, lock, refused refresh).
        boundary = NotificationCenter.default.addObserver(forName: TokenStore.sessionBoundaryChanged, object: nil, queue: .main) { [weak self] _ in
            MainActor.assumeIsolated { self?.clearAll() }
        }
    }

    deinit { if let boundary { NotificationCenter.default.removeObserver(boundary) } }

    private static func scope(_ owner: WriteOwner) -> String {
        "\(owner.epoch.map { String($0) } ?? "-")|\(owner.familyId)\u{0}"
    }
    private static func prefix(_ owner: WriteOwner) -> String { scope(owner) + "\(owner.subjectId)\u{0}\(owner.endpoint)\u{0}" }
    static func slot(_ owner: WriteOwner, row: String = "") -> String { prefix(owner) + row }

    /// The attempt for [owner] / [row] (a fresh one when none is held). Reading never mutates, so a
    /// view can read during its update.
    subscript(owner: WriteOwner, row row: String = "") -> CreateSubmit {
        get { peek(owner, row: row) ?? CreateSubmit() }
        set { entries[Self.slot(owner, row: row)] = newValue }
    }

    /// The held attempt for [owner] / [row], if any (no fresh value).
    func peek(_ owner: WriteOwner, row: String = "") -> CreateSubmit? { entries[Self.slot(owner, row: row)] }

    /// Every held row of [owner] (its subject + endpoint), keyed by row — for a host that lists its
    /// per-row attempts (e.g. one "Mark given" per vaccine dose).
    func rows(_ owner: WriteOwner) -> [String: CreateSubmit] {
        let prefix = Self.prefix(owner)
        var out: [String: CreateSubmit] = [:]
        for (slot, entry) in entries where slot.hasPrefix(prefix) { out[String(slot.dropFirst(prefix.count))] = entry }
        return out
    }

    /// [owner] is no longer shown: in each of its rows a send still on the wire becomes UNKNOWN (its
    /// answer ignored), and an entry without a snapshot is dropped so the next showing starts afresh.
    func hide(_ owner: WriteOwner) { hide(prefix: Self.prefix(owner)) }

    /// A person switch: every attempt of [owner]'s subject (any endpoint, e.g. one per regimen) is
    /// hidden as [hide] does.
    func hideSubject(_ owner: WriteOwner) { hide(prefix: Self.scope(owner) + "\(owner.subjectId)\u{0}") }

    private func hide(prefix: String) {
        var next = entries, changed = false
        for (slot, entry) in entries where slot.hasPrefix(prefix) {
            if entry.snapshot == nil { next.removeValue(forKey: slot); changed = true; continue }
            var hidden = entry
            hidden.parkForPersonSwitch()
            if hidden.attempt != entry.attempt { next[slot] = hidden; changed = true }
        }
        // Publish only a real change: hide runs on every owner change and disappearance.
        if changed { entries = next }
    }

    /// Drops [owner] / [row]'s attempt (a form's own reset, a confirmed one-tap row).
    func clear(_ owner: WriteOwner, row: String = "") {
        guard peek(owner, row: row) != nil else { return }
        entries.removeValue(forKey: Self.slot(owner, row: row))
    }

    /// The shared late-answer guard: applies [result] to the attempt [frozen] belongs to only when it
    /// answers that attempt's live send ([attempt], read right after `begin`). True when applied.
    @discardableResult
    func settle(_ frozen: WriteSnapshot, row: String = "", attempt: Int, _ result: FormWriteResult) -> Bool {
        guard var entry = peek(frozen.owner, row: row),
              entry.settle(frozen: frozen, attempt: attempt, result: result) else { return false }
        entries[Self.slot(frozen.owner, row: row)] = entry
        return true
    }

    /// [settle] for a key-only send (`CreateSubmit.begin()`, an edit or delete): true only when
    /// [failure] answers the live send of [owner] / [row]'s attempt; a hidden one is ignored.
    @discardableResult
    func settle(_ owner: WriteOwner, row: String = "", attempt: Int, error failure: String?) -> Bool {
        guard var entry = peek(owner, row: row), entry.settle(attempt: attempt, error: failure) else { return false }
        entries[Self.slot(owner, row: row)] = entry
        return true
    }

    /// The ONE place a signed-in user or family change erases every held attempt (MainViewModel's
    /// session adoption calls it for every signed-in session). An iOS family switch does not move the
    /// session generation, so without this a family's attempts would outlive the switch.
    /// TWIN: Android rememberCreateFormWrite/CreateFormMemory keyed by family; web useFormWrite
    /// sameSessionScope.
    func adoptSession(userId: String, familyId: String) {
        let next = "\(userId)|\(familyId)"
        if let session, session != next { entries = [:] }
        session = next
    }

    /// The session boundary: nothing hidden survives it.
    func clearAll() {
        entries = [:]
        session = nil
    }
}

/// Hides a host's attempts when [owner] stops being shown and reseeds the form when an owner is
/// shown. [onShow] runs at every owner change with the newly shown owner's retained snapshot
/// (reseed from it) or nil (start afresh). [onAppearRestored] runs when the form appears and a
/// retained attempt is already held for [owner] — a form recreated on return — to reseed only.
struct RetainedCreateSubmit: ViewModifier {
    let owner: WriteOwner
    let row: String
    let onShow: (WriteSnapshot?) -> Void
    let onAppearRestored: ((WriteSnapshot) -> Void)?
    func body(content: Content) -> some View {
        content
            .onChange(of: owner) { old, new in
                // Another person: everything of the person left behind is hidden (any endpoint).
                if old.subjectId != new.subjectId { CreateSubmitStore.shared.hideSubject(old) }
                else { CreateSubmitStore.shared.hide(old) }
                onShow(CreateSubmitStore.shared.peek(new, row: row)?.snapshot)
            }
            .onAppear {
                if let onAppearRestored, let snapshot = CreateSubmitStore.shared.peek(owner, row: row)?.snapshot {
                    onAppearRestored(snapshot)
                }
            }
            .onDisappear { CreateSubmitStore.shared.hide(owner) }
    }
}

extension View {
    /// See [RetainedCreateSubmit]: one per owner whose attempts a host binds in [CreateSubmitStore].
    /// Always label `onShow:`: in Swift 5 mode an unlabelled trailing closure binds to the LAST
    /// function parameter, [onAppearRestored], which never runs on an owner change.
    func retainsCreateSubmit(owner: WriteOwner, row: String = "",
                             onShow: @escaping (WriteSnapshot?) -> Void = { _ in },
                             onAppearRestored: ((WriteSnapshot) -> Void)? = nil) -> some View {
        modifier(RetainedCreateSubmit(owner: owner, row: row, onShow: onShow, onAppearRestored: onAppearRestored))
    }
}
