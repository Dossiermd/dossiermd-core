import SwiftUI

// Family-history capture: a thin two-stage coordinator over the ONE person form
// (AddMemberDialog) and the ONE record form (AddRecordDialog) — no second editor.
// Twins: web `components/FamilyHistoryCapture.tsx` ↔ Android `ui/FamilyHistoryCapture.kt`.

enum FamilyHistoryCopy {
    static let addRelative = "Add a relative"
    static let saveRelative = "Save relative"
    static let conditionFailed = "Relative saved. The condition wasn't saved. Try again."
}

/// Whose family history a screen shows. Pending while a non-self candidate waits for the roster.
enum FamilyHistorySubject: Equatable {
    case pending
    case resolved(String?)
}

/// The candidate when it is in this family's roster, else the caller; `rosterIds` nil = not loaded.
/// A foreign or deleted id (or an unreadable roster) never roots a read. Twin: Android `familyHistorySubject`.
func familyHistorySubject(_ candidate: String?, selfMemberId: String?, rosterIds: [String]?) -> FamilyHistorySubject {
    if candidate == nil || candidate == selfMemberId { return .resolved(selfMemberId) }
    guard let rosterIds else { return .pending }
    return rosterIds.contains(candidate!) ? .resolved(candidate) : .resolved(selfMemberId)
}

/// A relative opened from a family history, carrying the subject so Back returns to it and the
/// global person selection is untouched (base "history" is not a member-scoped route, so MainShell
/// never adopts it). Twin: Android `familyHistoryPersonRoute`; web `/people/<relative>?historySubject=`.
func familyHistoryPersonRoute(_ relativeId: String, subjectId: String?) -> String {
    let enc: (String) -> String = { $0.addingPercentEncoding(withAllowedCharacters: .alphanumerics.union(CharacterSet(charactersIn: "-_.~"))) ?? $0 }
    return "history/person/\(enc(relativeId))" + (subjectId.map { "?subject=\(enc($0))" } ?? "")
}

/// "Back to {name}'s family history", only for a subject in this family's roster; nil otherwise.
/// Twin: Android `familyHistoryBackLabel`.
func familyHistoryBackLabel(_ subjectId: String, members: [MemberDto]?) -> String? {
    guard let subject = members?.first(where: { $0.id == subjectId }) else { return nil }
    return "Back to \(subject.display_name)'s family history"
}

/// Stage 1 saves the relative (ONE POST /members, its relationship to `subjectId` inside); stage 2
/// adds their condition with the record form, relevant to blood relatives by default. Each stage owns
/// its own keyed create, so a condition failure retries only the condition (same key, same saved
/// person) and closing never deletes the saved relative. The caller keys this view to account +
/// family + subject (`.id`), so a boundary drops it and a late completion has nothing to apply to.
struct FamilyHistoryCapture: View {
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let subjectId: String?
    let members: [MemberDto]
    let onChanged: () -> Void
    let onClose: () -> Void
    @Environment(\.currentFeatureSession) private var currentSession
    @ObservedObject private var submitStore = CreateSubmitStore.shared

    @State private var saved: MemberDto?

    var body: some View {
        if let saved {
            let conditionOwner = formWriteOwner(repo, familyId, saved.id, "records")
            AddRecordDialog(
                memberId: saved.id,
                repo: repo,
                familyId: familyId,
                session: session, currentSession: currentSession,
                // Closing keeps the saved relative: nothing is deleted.
                onDismiss: onClose,
                onSave: { create, createKey in
                    _ = try await repo.api.createRecord(familyId, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    onChanged()
                    onClose()
                },
                defaultType: "condition",
                allowedTypes: ["condition"],
                memberName: saved.display_name,
                defaultHereditary: true,
                notice: submitStore[conditionOwner, row: ""].error == nil ? nil : FamilyHistoryCopy.conditionFailed
            )
            .id("\(session.me.id)|\(familyId)|\(saved.id)|history-condition")
        } else {
            AddMemberDialog(
                members: members,
                defaultAnchorId: subjectId,
                onDismiss: onClose,
                onSave: { member, memberKey in
                    let created = try await repo.api.createMember(familyId, idempotencyKey: memberKey, bodyJson: try formWriteBody(member))
                    guard repo.tokens.formEpoch() == CaptureIdentity.ownerGeneration,
                          CaptureIdentity.familyId == familyId else { throw CancellationError() }
                    MembersRefresh.shared.bump()
                    saved = created
                    onChanged()
                },
                writeOwner: formWriteOwner(repo, familyId, "history-relative", "members", userId: session.me.id),
                tokens: repo.tokens,
                title: FamilyHistoryCopy.addRelative,
                submitLabel: FamilyHistoryCopy.saveRelative
            )
            .id("\(session.me.id)|\(familyId)|\(subjectId ?? "")|history-relative")
        }
    }
}

/// The history route: the subject is the caller's selection at entry (validated by the screen against
/// the roster). It follows the header's switcher while this page is showing. A page opened for a
/// relative may select them meanwhile, so coming back selects the subject again. Twin: Android AppRoot
/// "history".
struct FamilyHistoryEntryRoute: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenRelative: (String, String?) -> Void
    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var subject: String?
    @State private var showing = false

    private var scope: PersonSelectionScope {
        PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId)
    }

    init(repo: DossierMDRepository, session: Session, onOpenRelative: @escaping (String, String?) -> Void) {
        self.repo = repo
        self.session = session
        self.onOpenRelative = onOpenRelative
        let scope = PersonSelectionScope(userId: session.me.id, familyId: session.activeFamilyId)
        _subject = State(initialValue: MainActor.assumeIsolated {
            ActivePerson.shared.scope == scope ? ActivePerson.shared.memberId : nil
        })
    }

    var body: some View {
        // The stack keeps the identity, so a new subject's page doesn't count as leaving this one.
        ZStack {
            FamilyHistoryScreen(repo: repo, session: session, subjectMemberId: subject, onOpenRelative: onOpenRelative)
                .id("\(session.me.id)|\(session.activeFamilyId)|\(subject ?? "")")
        }
        .onAppear {
            if let subject, activePerson.scope == scope { activePerson.memberId = subject }
            showing = true
        }
        .onDisappear { showing = false }
        .onChange(of: activePerson.memberId) { _, memberId in
            if showing, let memberId, activePerson.scope == scope { subject = memberId }
        }
    }
}
