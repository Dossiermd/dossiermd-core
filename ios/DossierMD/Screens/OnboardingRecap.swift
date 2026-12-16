import SwiftUI

// TWIN: web/src/lib/onboardingRecap.ts ↔ Android ui/OnboardingRecap.kt — change all three together.
//
// The wizard's closing recap: what was saved during THIS run (never pre-existing records), grouped
// by kind. The pure model comes first; the view that draws it (`OnboardRecap`) is at the end
// (Android keeps that composable in OnboardingScreens.kt).

/// One thing saved during the wizard. `id` is blank when the write returned none (a queued
/// offline write); `route` is the in-app route its Open button goes to.
struct RecapItem: Equatable {
    let kind: String
    let id: String
    let label: String
    let route: String
}

struct RecapGroup: Equatable {
    let kind: String
    let title: String
    let items: [RecapItem]
}

/// Display order of the groups; a kind not listed here follows, in first-saved order.
let RECAP_KIND_ORDER: [String] = [
    "member", "record", "measurement", "document",
    "medication", "lab", "relative", "invite", "device", "target",
]

let RECAP_KIND_TITLES: [String: String] = [
    "member": "People",
    "record": "Health records",
    "measurement": "Measurements",
    "document": "Documents",
    "medication": "Medications",
    "lab": "Lab results",
    "relative": "Relatives",
    "invite": "Invitations",
    "device": "Connected devices",
    "target": "Targets",
]

let RECAP_NOTHING_SAVED = "Nothing was saved this time. You can add anything later from the menu."

/// Group `items` by kind in `RECAP_KIND_ORDER`. An item with an id already seen for its kind is
/// dropped (a retried save must not list twice); a blank id is never collapsed.
func recapGroups(_ items: [RecapItem]) -> [RecapGroup] {
    var seen = Set<String>()
    let unique = items.filter { item in
        item.id.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
            || seen.insert("\(item.kind)\u{0}\(item.id)").inserted
    }
    var kinds: [String] = []
    for item in unique where !kinds.contains(item.kind) { kinds.append(item.kind) }
    let ordered = RECAP_KIND_ORDER.filter { kinds.contains($0) } + kinds.filter { !RECAP_KIND_ORDER.contains($0) }
    return ordered.map { kind in
        RecapGroup(
            kind: kind,
            title: RECAP_KIND_TITLES[kind] ?? (kind.prefix(1).uppercased() + kind.dropFirst()),
            items: unique.filter { $0.kind == kind }
        )
    }
}

/// The closing recap: what this run saved, grouped by kind, each with an Open button; or one plain
/// sentence when nothing was saved.
struct OnboardRecap: View {
    let items: [RecapItem]
    let onOpen: (String) -> Void

    var body: some View {
        let groups = recapGroups(items)
        if groups.isEmpty {
            MutedText(RECAP_NOTHING_SAVED)
        } else {
            ForEach(groups, id: \.kind) { group in
                Text(group.title).font(.subheadline).fontWeight(.semibold)
                ForEach(Array(group.items.enumerated()), id: \.offset) { _, item in
                    HStack {
                        Text(item.label).frame(maxWidth: .infinity, alignment: .leading)
                        Button("Open") { onOpen(item.route) }
                            .accessibilityLabel("Open \(item.label)")
                    }
                }
            }
        }
    }
}
