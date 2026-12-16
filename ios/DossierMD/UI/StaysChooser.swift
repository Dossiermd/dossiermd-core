import SwiftUI

// TWIN: web/src/lib/erasure.ts STAYS_OPTIONS ↔ Android ui/StaysChooser.kt.
// Keep the values, labels and order byte-identical (ios/PORTING.md).
let STAYS_OPTIONS: [(String, String)] = [
    ("everything", "Everything stays with the family"),
    ("placeholder", "Only my name stays"),
    ("placeholder_hereditary", "My name and hereditary conditions stay"),
    ("nothing", "Nothing stays — remove me completely"),
]

// TWIN: web/src/components/RetentionChooser.tsx ↔ Android ui/StaysChooser.kt RETENTION_OPTIONS.
struct RetentionOption {
    let value: String
    let label: String
    let hint: String
}
let RETENTION_OPTIONS = [
    RetentionOption(value: "full_copy", label: "Full copy", hint: "This family keeps everything recorded here, as well as a copy moving with them."),
    RetentionOption(value: "placeholder", label: "Basic profile only", hint: "This family keeps their name, photo and relationships; their medical data moves with them."),
    RetentionOption(value: "placeholder_hereditary", label: "Basic profile + hereditary conditions", hint: "Same as above, but conditions flagged hereditary stay so family history keeps working."),
]

struct StaysChooser: View {
    let selected: String
    let onSelect: (String) -> Void
    var options: [(String, String)] = STAYS_OPTIONS
    var hints: [String: String] = [:]
    var enabled = true

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("What stays in this family?")
            ForEach(options, id: \.0) { value, label in
                ChoiceRow(label: label, hint: hints[value], selected: selected == value, enabled: enabled) { onSelect(value) }
            }
        }
    }
}

// Twins: Android ui/StaysChooser.kt; web components/RetentionChooser.tsx.
func newOwnerLabel(_ displayName: String, _ pendingRole: String?) -> String {
    guard let pendingRole, pendingRoleNote(pendingRole) != nil else { return displayName }
    return "\(displayName) (invited as \(roleLabel(pendingRole)), not confirmed yet)"
}

/// Shared successor picker for leave and account closure — twin of Android NewOwnerPicker.
struct NewOwnerPicker: View {
    let candidates: [OwnerCandidate]
    let selected: String?
    var enabled = true
    let onSelect: (String) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("New owner")
            MutedText("Choose someone to own the family after you leave.")
            if candidates.contains(where: { pendingRoleNote($0.pending_role) != nil }) {
                MutedText("Choosing someone whose role is still waiting makes them an owner.")
            }
            ForEach(candidates, id: \.user_id) { candidate in
                ChoiceRow(label: newOwnerLabel(candidate.display_name, candidate.pending_role), selected: selected == candidate.user_id, enabled: enabled) {
                    onSelect(candidate.user_id)
                }
            }
        }
    }
}

private struct ChoiceRow: View {
    let label: String
    var hint: String? = nil
    let selected: Bool
    let enabled: Bool
    let onSelect: () -> Void

    var body: some View {
        Button(action: onSelect) {
            HStack(alignment: .top, spacing: 10) {
                Image(systemName: selected ? "largecircle.fill.circle" : "circle")
                    .foregroundStyle(Color.brandPrimary)
                    .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 4) {
                    Text(label).foregroundStyle(Color.primary)
                    if let hint { MutedText(hint) }
                }
                Spacer(minLength: 0)
            }
            .padding(.vertical, 8)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
        .disabled(!enabled)
        .accessibilityLabel(label)
        .accessibilityAddTraits(selected ? .isSelected : [])
    }
}
