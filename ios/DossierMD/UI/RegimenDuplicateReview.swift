import SwiftUI

/// Opens one regimen: its kind, person and id.
typealias OpenRegimen = (_ kind: String, _ memberId: String, _ itemId: String) -> Void

/// The entries a person already has under this name, before another is added or a stopped one starts
/// again. It writes nothing itself: the caller sends the confirmation, and "Go back" leaves its form
/// as typed. `person` is the roster's name for the review's person, nil when it isn't known, which
/// holds the confirmation. `onView` is left out where there is nowhere to go (onboarding).
/// TWIN: web components/RegimenDuplicateReview.tsx ↔ Android ui/RegimenDuplicateReview.kt.
struct RegimenDuplicateReview: View {
    let review: RegimenDuplicateReviewDetail
    let person: String?
    var restart = false
    var personLoading = false
    /// Why nothing can be sent now (offline).
    var blockedReason: String? = nil
    /// The confirmation is on its way: the sheet stays until its answer.
    var busy = false
    let onConfirm: () -> Void
    let onBack: () -> Void
    var onView: OpenRegimen? = nil

    private var title: String {
        guard !restart, let first = review.candidates.first else { return DuplicateReviewCopy.restartTitle }
        return DuplicateReviewCopy.createTitle(candidateTitle(first))
    }

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 12) {
                Text(title).font(.headline).accessibilityAddTraits(.isHeader)
                Text(DuplicateReviewCopy.support)
                if let person {
                    Text(DuplicateReviewCopy.person(person)).font(.subheadline.weight(.semibold))
                } else if !personLoading {
                    Text(DuplicateReviewCopy.personUnavailable).foregroundStyle(Color.brandDestructive)
                }
                ForEach(review.candidates, id: \.id) { c in entry(c) }
                if let blockedReason { MutedText(blockedReason) }
                Button(action: onConfirm) {
                    Text(restart ? DuplicateReviewCopy.restart : DuplicateReviewCopy.add).frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(person == nil || busy || blockedReason != nil)
                Button(action: onBack) { Text(DuplicateReviewCopy.back).frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .disabled(busy)
            }
            .padding(16)
        }
        .background(Color.brandBackground)
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy)
    }

    @ViewBuilder private func entry(_ c: RegimenDuplicateCandidate) -> some View {
        let details = [candidateAmount(c), candidateCourse(c) { fmtDate($0) }].compactMap { $0 }.joined(separator: " · ")
        if let onView {
            RowItem(title: c.name, subtitle: details, trailing: {
                Button(DuplicateReviewCopy.view) { onView(c.kind, c.member_id, c.id) }
                    .font(.subheadline)
                    .disabled(busy)
                    .accessibilityLabel("\(DuplicateReviewCopy.view): \(candidateTitle(c))")
            })
        } else {
            RowItem(title: c.name, subtitle: details)
        }
    }
}

extension View {
    /// The review a keyed create stopped at, over its form: `onConfirm` gets the body to send under
    /// the same key, and "Go back" reopens the form for editing. `personOf` names a person from the
    /// roster.
    func createDuplicateReview(
        _ submit: CreateSubmit, personOf: @escaping (String) -> String?, personLoading: Bool = false,
        onConfirm: @escaping (SupplementCreate) -> Void, onBack: @escaping () -> Void, onView: OpenRegimen? = nil
    ) -> some View {
        modifier(CreateDuplicateReview(submit: submit, personOf: personOf, personLoading: personLoading,
                                       onConfirm: onConfirm, onBack: onBack, onView: onView))
    }
}

private struct CreateDuplicateReview: ViewModifier {
    let submit: CreateSubmit
    let personOf: (String) -> String?
    let personLoading: Bool
    let onConfirm: (SupplementCreate) -> Void
    let onBack: () -> Void
    let onView: OpenRegimen?
    @ObservedObject private var offline = OfflineState.shared
    // Held while its confirmation is on the wire, so a second review replaces the first in place.
    @State private var shown: RegimenDuplicateReviewDetail?

    private var sent: SupplementCreate? { try? submit.snapshot?.decoded(SupplementCreate.self) }
    private var current: RegimenDuplicateReviewDetail? {
        guard submit.phase == .FAILED, isDuplicateRefusal(submit.lastFailure), let sent else { return nil }
        return duplicateReview(submit.lastFailure, memberId: sent.member_id, kind: sent.kind)
    }

    func body(content: Content) -> some View {
        content
            .onChange(of: [submit.attempt, submit.failureRevision, submit.saving ? 1 : 0]) { _, _ in
                if !submit.saving { shown = current }
            }
            .sheet(isPresented: Binding(get: { shown != nil }, set: { open in
                guard !open, shown != nil, !submit.saving else { return }
                shown = nil
                onBack()
            })) {
                if let review = shown {
                    RegimenDuplicateReview(
                        review: review, person: personOf(review.member_id), personLoading: personLoading,
                        blockedReason: networkFormBlockReason(offline: offline.offline), busy: submit.saving,
                        onConfirm: { if let sent { onConfirm(confirmingDuplicate(sent, review)) } },
                        onBack: { shown = nil; onBack() },
                        onView: onView.map { open -> OpenRegimen in { kind, member, id in shown = nil; onBack(); open(kind, member, id) } }
                    )
                }
            }
    }
}

/// The way to the entry an already-saved attempt made, beside its message.
struct SavedRegimenLink: View {
    let submit: CreateSubmit
    let kind: String
    let onView: OpenRegimen

    var body: some View {
        if submit.phase == .PARKED, let saved = savedRegimenEntry(submit.lastFailure) {
            Button(DuplicateReviewCopy.view) { onView(kind, saved.member_id, saved.resource_id) }
        }
    }
}
