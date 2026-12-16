import SwiftUI

// Port of android ui/RecipientEmailField.kt.

/// The ONE recipient-email input for share/report links — a free-text email field that also
/// suggests the family's saved care-team contacts (providers with an email on file). Type an
/// address to use it directly, or tap a suggestion (searchable by the doctor's name too). One
/// concept, one component — reused by the document ShareLinkDialog and the member
/// ReportLinkDialog and the report ScheduleDialog. Optional `error` (shown under the field
/// and announced with it), `onSubmit` (the keyboard's return — callers pass the SAME function their
/// button runs) and `focusRequest` (bump it to move focus here); the defaults keep every older caller
/// unchanged. TWIN: web components/RecipientEmailField.tsx + Android ui/RecipientEmailField.kt.
struct RecipientEmailField: View {
    let repo: DossierMDRepository
    let familyId: String
    let value: String
    var label: String = "Email to (optional)"
    var error: String? = nil
    var focusRequest: Int = 0
    var onSubmit: (() -> Void)? = nil
    let onChange: (String) -> Void
    @State private var providers: LoadState<[CareProviderOut]> = .loading
    @FocusState private var focused: Bool

    var body: some View {
        let withEmail = (providers.value ?? []).filter { !($0.email ?? "").isEmpty }
        let q = value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        // Once the field already equals one of the suggestions exactly, the list is just noise.
        let chosen = withEmail.contains {
            ($0.email ?? "").lowercased() == value.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        }
        // Filter on email OR name so typing a doctor's name surfaces their address.
        let suggestions = withEmail.filter {
            q.isEmpty ||
                ($0.email ?? "").lowercased().contains(q) ||
                $0.name.lowercased().contains(q)
        }

        VStack(alignment: .leading, spacing: 6) {
            Field(
                label,
                text: Binding(get: { value }, set: onChange),
                keyboard: .emailAddress
            )
            .focused($focused)
            .submitLabel(onSubmit == nil ? .return : .done)
            .onSubmit { onSubmit?() }
            if let error {
                Text(error)
                    .font(.caption)
                    .foregroundStyle(Color.brandDestructive)
                    .accessibilityIdentifier("recipient.error")
            }
            if !suggestions.isEmpty && !chosen {
                MutedText("From your care team — tap to use")
                ForEach(suggestions.prefix(6), id: \.id) { p in
                    if let em = p.email {
                        RowItem(
                            title: em,
                            subtitle: [p.name, p.specialty].compactMap { $0 }.joined(separator: " · "),
                            onClick: { onChange(em) }
                        )
                    }
                }
            }
        }
        .onChange(of: focusRequest) { _, _ in focused = true }
        .loadTask(id: familyId, into: $providers) {
            try await repo.api.careProviderHistory(familyId).items
        }
    }
}
