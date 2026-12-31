import SwiftUI

/// The reminders that are events, with the type each one opens the event form on.
enum ReminderKind: String {
    case appointment, measurement, sleep
    case custom = "other"

    var eventType: String { rawValue }
}

/// "Add reminder": what is it for? A medication's or supplement's reminders live in its own
/// schedule, so that choice opens its editor and never makes an event. One sheet shows every step.
/// TWIN: web/src/components/AddReminderDialog.tsx ↔ Android ui/AddReminderDialog.kt.
struct AddReminderDialog: View {
    private enum Step { case choose, items(kind: String), add(kind: String), edit(SupplementOut) }

    let repo: DossierMDRepository
    let session: Session
    let members: [MemberDto]
    let defaultMemberId: String?
    let onEvent: (_ memberId: String, _ kind: ReminderKind) -> Void
    let onRegimenSaved: () -> Void
    let onDismiss: () -> Void

    /// Nil until the person picks one, so a list that loads late still gets the default.
    @State private var picked: String?
    @State private var step = Step.choose
    @State private var items: LoadState<[SupplementOut]> = .loading
    @State private var retry = 0

    private var memberId: String {
        picked ?? members.first { $0.id == defaultMemberId }?.id ?? members.first?.id ?? ""
    }

    private var person: MemberDto? { members.first { $0.id == memberId } }

    var body: some View {
        switch step {
        case .edit(let item):
            RegimenEditor(repo: repo, familyId: session.activeFamilyId, supplement: item,
                          onDismiss: onDismiss, onSaved: onRegimenSaved,
                          personOf: { id in members.first { $0.id == id }?.display_name },
                          person: members.first { $0.id == item.member_id })
        case .add(let kind):
            AddSupplementDialog(repo: repo, familyId: session.activeFamilyId, memberId: memberId,
                                kind: kind, onDismiss: onDismiss, onSaved: onRegimenSaved,
                                personName: person?.display_name, person: person)
        case .items(let kind):
            itemList(kind)
        case .choose:
            chooser
        }
    }

    private var chooser: some View {
        DialogSheet(title: "Add a reminder", valid: nil, onDismiss: onDismiss, onSave: {}) {
            MutedText("Person")
            ChipRow(options: personOptions(members), selected: memberId) { picked = $0 }
            DeceasedNotice(person: person, advice: DECEASED_NO_REMINDERS)
            MutedText("What is it for?")
            Group {
                if session.flag("medications") {
                    choice("Medication", "Set when each dose is due") { step = .items(kind: "medication") }
                }
                if session.flag("supplements") {
                    choice("Supplement", "Set when to take it") { step = .items(kind: "supplement") }
                }
                choice("Appointment", "A visit, test or vaccination") { onEvent(memberId, .appointment) }
                choice("Measurement", "Log a reading, such as weight") { onEvent(memberId, .measurement) }
                if session.flag("sleep") {
                    choice("Sleep", "Log how you slept") { onEvent(memberId, .sleep) }
                }
                choice("Custom", "Anything else, in your own words") { onEvent(memberId, .custom) }
            }
            .disabled(memberId.isEmpty)
        }
    }

    private func itemList(_ kind: String) -> some View {
        let fid = session.activeFamilyId, person = memberId
        let name = members.first { $0.id == person }?.display_name
        return DialogSheet(title: "Which \(kind)?", valid: nil, onDismiss: onDismiss, onSave: {}) {
            MutedText("Reminders follow the \(kind)’s own schedule." + (name.map { " These are \($0)’s." } ?? ""))
            ListState(state: items, empty: "No \(kind)s yet.", failed: "Couldn’t load \(kind)s.",
                      onRetry: { retry += 1 }) { rows in
                ForEach(rows) { item in
                    choice(item.name, describeSchedule(scheduleOf(item, today()), { fmtTime($0) })) { step = .edit(item) }
                }
            }
            choice("Add \(kind)", nil) { step = .add(kind: kind) }
            Button("Back") { step = .choose }.frame(minHeight: 44)
        }
        .loadTask(id: "\(fid)|\(person)|\(kind)|\(retry)", into: $items) {
            try await repo.api.supplements(fid, memberId: person, includeInactive: true, kind: kind).filter(\.active)
        }
    }

    private func choice(_ label: String, _ hint: String?, action: @escaping () -> Void) -> some View {
        Button(action: action) {
            VStack(alignment: .leading, spacing: 2) {
                Text(label)
                if let hint { MutedText(hint) }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
        }
        .buttonStyle(.bordered)
    }
}
