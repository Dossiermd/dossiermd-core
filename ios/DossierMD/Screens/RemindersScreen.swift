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

/// The dedicated Reminders page — the same agenda filtered to reminders and the appointments
/// still to come; Add asks what the reminder is for. Mirrors the web Reminders page.
struct RemindersScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onChanged: () -> Void = {}
    var unlocked: Bool = true
    var todayDate: String = isoDate()

    var body: some View {
        NotificationsOffScreen {
        EventAgenda(
            repo: repo,
            session: session,
            title: "Reminders",
            addLabel: "Add reminder",
            addDefaultType: "measurement",
            filter: { showsInReminders($0, todayDate) },
            intro: "Doses, readings and planned care",
            emptyText: "No reminders yet. Supplement reminders are set up on the Supplements page; " +
                "sleep reminders on the Sleep page.",
            overdueLabel: "Due now",
            onChanged: onChanged,
            unlocked: unlocked, todayDate: todayDate
        )
        }
    }
}
