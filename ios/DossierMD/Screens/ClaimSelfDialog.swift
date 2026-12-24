import SwiftUI

// TWIN: Android ui/ClaimSelfDialog.kt ↔ web components/ClaimSelfDialog.tsx.
struct ClaimSelfDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let memberId: String
    let onDismiss: () -> Void
    let onClaimed: () -> Void
    @State private var member: MemberDto?
    @State private var loading = true
    @State private var error: String?
    @UntilLock private var code = ""
    @State private var busy = false
    @State private var success: String?
    @State private var active = true

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 12) {
                        MutedText("An archive suggestion is not permission to claim a person. Ask another family owner or admin for a claim code for your login. Linking removes your empty starter profile.")
                        if loading { ProgressView() }
                        else if member?.user_id != nil { MutedText("That person is already linked to another login.") }
                        else if member != nil { Field("Claim code", text: $code).disabled(busy || success != nil) }
                        if member != nil && member?.user_id == nil && code.isEmpty { MutedText("Enter the claim code a family owner or admin gave you.") }
                        if let error { ErrorText(error) }
                        if let success { Text(success) }
                        Button(busy ? "Linking…" : "Link my login") {
                            guard !busy, member != nil, member?.user_id == nil, !code.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
                            let token = code.trimmingCharacters(in: .whitespacesAndNewlines)
                            busy = true
                            error = nil
                            Task {
                                defer { code = ""; busy = false }
                                do {
                                    let claimed = try await boundedFormWrite { try await repo.api.claimSelf(familyId, memberId, ClaimSelfRequest(grant_token: token)) }
                                    guard active else { return }
                                    success = "Your login is now linked to \(claimed.display_name)."
                                    onClaimed()
                                } catch { if active { self.error = claimPermissionError(error) } }
                            }
                        }.disabled(busy || loading || member == nil || member?.user_id != nil || code.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty || success != nil)
                    }.padding(16)
                }
            }
            .navigationTitle("Link your login").navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Close", action: onDismiss).disabled(busy) } }
        }
        .interactiveDismissDisabled(busy)
        .task(id: "\(familyId)|\(memberId)") {
            active = true; code = ""; member = nil; loading = true; error = nil
            do { member = try await repo.api.member(familyId, memberId) }
            catch { self.error = (error as? ApiError)?.status == 404 ? "This person is no longer available." : "Couldn't check this person. Try again before linking your login." }
            loading = false
        }
        .onDisappear { active = false; code = "" }
        .presentationDetents([.medium, .large])
    }
}
