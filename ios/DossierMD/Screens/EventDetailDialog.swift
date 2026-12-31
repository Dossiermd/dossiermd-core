import SwiftUI

// Port of the event-detail slice of android ui/Screens.kt: eventStatusLabel,
// recurrenceSummary, EventDetailDialog. The two label helpers are Kotlin file-private
// but the Swift split-files (CalendarScreen.swift's EventGroup uses them too) need
// them `internal`. Presented as a `.sheet` per PORTING.md (Compose AlertDialog with
// fields/actions → sheet with its own Close chrome).

func eventStatusLabel(_ status: String) -> String {
    switch status {
    case "scheduled": return "Scheduled"
    case "completed": return "Attended"
    case "cancelled": return "Cancelled"
    case "missed": return "Missed"
    default: return status.replaceFirstCharUppercase()
    }
}

func recurrenceSummary(_ e: EventOut) -> String? {
    guard let interval = e.recurrence_interval, let unit = e.recurrence_unit else { return nil }
    let every = interval == 1 ? "every \(unit)" : "every \(interval) \(unit)s"
    var parts = [every]
    if let until = e.recurrence_until { parts.append("until \(until)") }
    if let count = e.recurrence_count { parts.append("\(count) occurrence(s) left") }
    return parts.joined(separator: ", ")
}

@MainActor final class EventDetailDraft: ObservableObject {
    @Published var armed = false
    @Published var rescheduling = false
    @Published var newDate = ""
    @Published var cancelChoice = false
}

/// One draft per event, made when first asked for. A class, because SwiftUI can build a sheet from
/// state read before the tap: every build must get the same draft, or the next redraw closes the
/// open Reschedule form and drops the picked date.
@MainActor final class EventDetailDrafts {
    private var drafts: [String: EventDetailDraft] = [:]

    func draft(for eventId: String) -> EventDetailDraft {
        if let draft = drafts[eventId] { return draft }
        let draft = EventDetailDraft()
        drafts[eventId] = draft
        return draft
    }
    func remove(_ eventId: String) { drafts[eventId] = nil }
    func removeAll() { drafts.removeAll() }
}

/// Event detail — mirrors the web EventDetailDialog. A past, still-scheduled event
/// can be resolved (attended / cancelled / missed); events outside a supplement schedule
/// can be rescheduled (clones the same details onto a future date).
struct EventDetailDialog: View {
    @Environment(\.regimenDisplay) private var regimenDisplay
    let e: EventOut
    let today: String
    let readOnly: Bool // viewer: details only, no resolve/edit/delete
    let onResolve: (String) -> Void
    let onEdit: () -> Void
    let onDelete: () -> Void
    let onReschedule: (String) -> Void
    let onDismiss: () -> Void

    @ObservedObject private var draft: EventDetailDraft
    let write: CreateSubmit?
    let error: String?
    let busy: Bool
    let onRetry: (() -> Void)?
    let onStartNewAfterReview: (() -> Void)?
    @State private var leaving = false

    @MainActor init(
        e: EventOut,
        today: String,
        readOnly: Bool = false,
        draft: EventDetailDraft? = nil,
        write: CreateSubmit? = nil,
        error: String? = nil,
        busy: Bool = false,
        onRetry: (() -> Void)? = nil,
        onStartNewAfterReview: (() -> Void)? = nil,
        onResolve: @escaping (String) -> Void,
        onEdit: @escaping () -> Void,
        onDelete: @escaping () -> Void,
        onReschedule: @escaping (String) -> Void,
        onDismiss: @escaping () -> Void
    ) {
        self.e = e
        self.today = today
        self.readOnly = readOnly
        self.draft = draft ?? EventDetailDraft()
        self.write = write
        self.error = error
        self.busy = busy
        self.onRetry = onRetry
        self.onStartNewAfterReview = onStartNewAfterReview
        self.onResolve = onResolve
        self.onEdit = onEdit
        self.onDelete = onDelete
        self.onReschedule = onReschedule
        self.onDismiss = onDismiss
    }

    /// An attempt that may still be saved or sent. A moved event was refused with nothing saved.
    private var unresolved: Bool { write?.unconfirmed == true }

    var body: some View {
        let scheduled = e.status == "scheduled"
        let past = scheduled && e.scheduled_for < today
        let recurring = e.recurrence_interval != nil

        NavigationStack {
            ScrollView {
                ContentColumn {
                    RegimenDisplayFeedback(hasLinkedRegimen: e.supplement_id != nil)
                    VStack(alignment: .leading, spacing: 4) {
                        FormActionMessage(error: write?.error ?? error,
                            onRetry: write?.canRetry == true ? onRetry : nil,
                            retryEnabled: !busy && write?.saving != true,
                            failureRevision: write?.failureRevision ?? 0,
                            onStartNewAfterReview: write?.phase == .PARKED ? onStartNewAfterReview : nil)
                        if regimenDisplay(e).keptPrivate { Text("Kept private").font(.caption) }
                        MutedText(
                            [eventStatusLabel(e.status), e.event_type.replaceFirstCharUppercase()]
                                .joined(separator: " · ")
                        )
                        MutedText("When: \(fmtDate(e.scheduled_for))\(eventTimeLabel(e).map { " \($0)" } ?? "")")
                        if let location = e.location, !location.isEmpty {
                            MutedText("Where: \(location)")
                        }
                        if let notes = e.notes, !notes.isEmpty {
                            MutedText(notes)
                        }
                        if let repeats = recurrenceSummary(e) {
                            MutedText("Repeats: \(repeats)")
                        }
                        if e.status == "scheduled" && !e.remind {
                            MutedText("Reminder: Off")
                        } else if e.status == "scheduled" && e.reminder_days_before > 0 {
                            MutedText("Reminder: \(e.reminder_days_before) day(s) before")
                        }
                        if let completed = e.completed_on, !completed.isEmpty {
                            MutedText("Resolved: \(fmtDate(completed))")
                        }
                        if !readOnly {
                            Group {
                            if scheduled {
                                MutedText(past ? "What happened?" : "Update")
                                HStack(spacing: 8) {
                                    if past {
                                        Button("Attended") { onResolve("completed") }
                                        Button("Missed") { onResolve("missed") }
                                    } else if e.event_type == "other" && e.is_reminder {
                                        // Nothing is logged for a custom reminder, so the person says when it is done.
                                        Button("Mark done") { onResolve("completed") }
                                    }
                                    Button {
                                        if recurring { draft.cancelChoice = true } else { onResolve("cancelled") }
                                    } label: {
                                        Text("Cancel event").foregroundStyle(Color.brandDestructive)
                                    }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                                // Recurring: cancel just this occurrence, or stop the whole series.
                                if draft.cancelChoice {
                                    MutedText("Cancel just this one, or stop the whole series?")
                                    HStack(spacing: 8) {
                                        Button("This occurrence") { onResolve("cancelled") }
                                        Button(action: onDelete) {
                                            Text("Whole series").foregroundStyle(Color.brandDestructive)
                                        }
                                    }
                                    .frame(maxWidth: .infinity, alignment: .leading)
                                }
                            }
                            // Inline reschedule — book a future occurrence with the same details.
                            if canRescheduleEvent(e) && draft.rescheduling {
                                DateField("New date", value: draft.newDate) { draft.newDate = $0 }
                                HStack(spacing: 8) {
                                    Button("Reschedule") { onReschedule(draft.newDate) }
                                        .disabled(draft.newDate.isEmpty)
                                    Button("Cancel") { draft.rescheduling = false }
                                }
                                .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            HStack(spacing: 8) {
                                Button("Edit", action: onEdit)
                                if canRescheduleEvent(e) && !draft.rescheduling {
                                    Button("Reschedule") { draft.rescheduling = true }
                                }
                                Button {
                                    if draft.armed { onDelete() } else { draft.armed = true }
                                } label: {
                                    Text(draft.armed ? "Tap again to delete" : "Delete")
                                        .foregroundStyle(Color.brandDestructive)
                                }
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            }
                            .disabled(busy || write?.editsLocked == true)
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(regimenDisplay(e).title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .confirmationAction) {
                    Button("Close") {
                        if unresolved { leaving = true } else { onDismiss() }
                    }
                    .disabled(busy || write?.saving == true)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(busy || unresolved)
        .leaveFormPrompt($leaving, onLeave: onDismiss)
    }
}

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
