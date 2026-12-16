import SwiftUI

// Port of the Reminders slice of android ui/Screens.kt (REMINDER_EVENT_TYPES +
// RemindersScreen). The shared EventAgenda it renders lives in CalendarScreen.swift.

/// Event types that are recurring "log something" nudges — the Reminders page
/// collects exactly these (measurement readings, supplement doses, sleep logs),
/// as opposed to one-off appointments/tests on the Calendar. Kept in one place so
/// the filter (and the history timeline, which excludes these) never silently drops
/// or mislabels a reminder kind (it used to show only measurements, hiding supplement
/// reminders — and reminders leaked into the history timeline as "appointments").
/// Mirrors the web `REMINDER_EVENT_TYPES` / backend `SELF_LOG_REMINDER_TYPES`.
let REMINDER_EVENT_TYPES: Set<String> = [
    "measurement", "supplement", "sleep", "cycle", "assessment", "checkin", "journal",
]

/// The dedicated Reminders page — the same agenda filtered to recurring "log
/// something" reminders (measurements, supplements, sleep), with the add button
/// pre-set to a measurement reminder. Mirrors the web Reminders page.
struct RemindersScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onChanged: () -> Void = {}
    var onOpenCalendar: ((String) -> Void)? = nil
    var onOpenRegimen: ((String) -> Void)? = nil
    var unlocked: Bool = true
    var todayDate: String = isoDate()
    @ObservedObject private var activePerson = ActivePerson.shared

    var body: some View {
        VStack(alignment: .leading) {
            if canEdit(session), let person = activePerson.memberId ?? session.selfMemberId {
                if let onOpenCalendar { Button { onOpenCalendar(person) } label: {
                    Label("Go to calendar to add an event", systemImage: "arrow.right")
                }.frame(minHeight: 44) }
                if session.flag("medications"), let onOpenRegimen { Button { onOpenRegimen(person) } label: {
                    Label("Go to medications to add an item", systemImage: "arrow.right")
                }.frame(minHeight: 44) }
            }
        EventAgenda(
            repo: repo,
            session: session,
            title: "Reminders",
            addLabel: "Add reminder",
            addDefaultType: "measurement",
            filter: { REMINDER_EVENT_TYPES.contains($0.event_type) },
            intro: "Recurring nudges to log something — measurements, supplements, and sleep. " +
                "They appear here, on your calendar, and as notifications when due.",
            emptyText: "No reminders yet. Supplement reminders are set up on the Supplements page; " +
                "sleep reminders on the Sleep page.",
            overdueLabel: "Due now",
            onChanged: onChanged,
            unlocked: unlocked, todayDate: todayDate
        )
        }
    }
}
