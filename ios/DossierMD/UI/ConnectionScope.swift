import SwiftUI

enum ConnectionScopeStage { case CONNECT, LINK }

/// The frozen disclosure text for a stage; `otherFamilyName` fills every mention of the other family.
/// TWIN: web components/ConnectionScopeNotice.tsx ↔ Android ui/ConnectionScope.kt, pinned by
/// tests/fixtures/connection_scope_v1.json. It says what the server exposes: never soften or broaden it.
func connectionScopeText(_ stage: ConnectionScopeStage, _ otherFamilyName: String? = nil) -> String {
    if stage == .CONNECT {
        return "Connecting shares no health records. Neither family sees the other's people until one of them offers " +
            "to link a person: the other family then sees that person's name and birth year before it answers. " +
            "Either family can disconnect later, but what has already been seen can't be taken back."
    }
    let family = otherFamilyName ?? "their family"
    return "While your families are linked, your family tree shows everyone in \(family) — sex, birth year, " +
        "whether they've died, how they're related, and their names unless only their own family can " +
        "read them — and everyone with access to " +
        "\(family) sees everyone in yours. From families linked only through them, you see just the " +
        "close blood relatives of people in your family, and families that \(family) is linked with, " +
        "now or later, see the people in yours who are their close blood relatives. After linking, a " +
        "condition recorded for someone can be shared automatically with a linked family that holds a " +
        "blood relative of theirs. By default this covers only hereditary conditions and only a parent, " +
        "child or sibling; the recording family's sharing settings can turn it off, or extend it to more " +
        "distant relatives and to other records. Records marked private are never shared."
}

/// The one data-scope notice for connecting families, shown before the action it describes.
struct ConnectionScopeNotice: View {
    let stage: ConnectionScopeStage
    var otherFamilyName: String? = nil

    var body: some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: "info.circle")
                .foregroundStyle(Color.brandMutedFg)
                .accessibilityHidden(true)
            MutedText(connectionScopeText(stage, otherFamilyName))
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandMuted))
    }
}
