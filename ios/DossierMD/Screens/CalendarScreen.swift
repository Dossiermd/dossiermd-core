import SwiftUI

// Port of the Calendar/agenda slice of android ui/Screens.kt: CalendarScreen + the shared
// EventAgenda + EventGroup. RemindersScreen (the same agenda filtered to recurring "log
// something" reminders, + REMINDER_EVENT_TYPES) lives in RemindersScreen.swift; the
// canonical EventDetailDialog + eventStatusLabel/recurrenceSummary in EventDetailDialog.swift.
// The Kotlin file-level `private` helpers span those split Swift files, so EventAgenda is
// `internal` here (EventGroup stays private — only the agenda uses it).

// --- Calendar (read-only) -------------------------------------------------

/// "Tokyo time" when the event's clock time is in a zone other than the account's; the time itself
/// is never converted. TWIN: web/src/lib/eventActions.ts ↔ Android ui/CalendarScreen.kt.
func eventZoneNote(_ event: EventOut, context: FormatContext = DateFormatPrefs.context) -> String? {
    guard let time = event.scheduled_time, !time.isEmpty else { return nil }
    return proposalZoneNote(event.timezone, context.timezone)
}

/// An event's clock time with its zone note, nil when it has none.
/// TWIN: web/src/lib/eventActions.ts ↔ Android ui/CalendarScreen.kt.
func eventTimeLabel(_ event: EventOut, context: FormatContext = DateFormatPrefs.context) -> String? {
    guard let time = event.scheduled_time, !time.isEmpty else { return nil }
    return [fmtTime(time, context: context), eventZoneNote(event, context: context)]
        .compactMap { $0 }.joined(separator: " · ")
}

/// The zone to send with an event: the one it has, else the account's for a time just entered. A
/// stored time without a zone stays without one, unless the person adopts the account's: the
/// editor's own zone would be a guess.
/// TWIN: web/src/lib/eventActions.ts ↔ Android ui/CalendarScreen.kt.
func eventTimezone(_ time: String?, existing: EventOut? = nil, adopt: Bool = false) -> String? {
    if let stored = existing?.timezone { return stored }
    guard let time = time?.trimmingCharacters(in: .whitespacesAndNewlines), !time.isEmpty,
          adopt || time != existing?.scheduled_time else { return nil }
    return displayZone().identifier
}

// TWIN: web/src/lib/eventActions.ts ↔ Android ui/CalendarScreen.kt.
func rescheduledEventCreate(_ event: EventOut, _ date: String) -> EventCreate {
    // Leave recurrence on the original: copying it would start a second series.
    return EventCreate(
        member_id: event.member_id,
        event_type: event.event_type,
        is_reminder: event.is_reminder ? true : nil,
        remind: event.remind ? nil : false,
        scheduled_for: date,
        scheduled_time: event.scheduled_time,
        timezone: event.timezone,
        title: event.title,
        notes: event.notes,
        location: event.location,
        reminder_days_before: event.reminder_days_before,
        metric_type: event.metric_type,
        custom_metric: event.custom_metric,
        questionnaire_key: event.questionnaire_key,
        screening_key: event.screening_key,
        record_id: event.record_id
    )
}

// TWIN: web/src/lib/eventActions.ts ↔ Android ui/CalendarScreen.kt.
func canRescheduleEvent(_ event: EventOut) -> Bool {
    event.event_type != "supplement" && event.supplement_id == nil
        && event.document_id == nil && event.treatment_cycle_id == nil
        && !event.exclude_from_processing
}

func effectiveCalendarAddMemberId(memberFilter: String, selfMemberId: String?) -> String? {
    memberFilter.isEmpty ? selfMemberId : memberFilter
}

/// Consume an exact-event deep link only once, and only after that event is available. Keeping
/// the pending id outside the loaded-events state prevents a refresh from reopening a dismissed
/// detail sheet.
func consumeInitialCalendarEventId(
    _ pendingId: inout String?,
    availableEventIds: [String]
) -> String? {
    guard let id = pendingId, availableEventIds.contains(id) else { return nil }
    pendingId = nil
    return id
}

/// The Idempotency-Key a resolve from an event's detail sheet carries (`event_resolve`; twin
/// of Android CalendarScreen's per-event `resolveKey`). One per sheet, whichever status is tapped:
/// a retry after a lost answer then replays the first resolve instead of resolving again.
struct ResolveKey: Equatable {
    let eventId: String
    let key: String
}

/// [held] when it was minted for this event, else a fresh key.
func resolveKeyFor(_ eventId: String, held: ResolveKey?) -> ResolveKey {
    if let held, held.eventId == eventId { return held }
    return ResolveKey(eventId: eventId, key: UUID().uuidString)
}

/// The key a status tap resolves with, or nil while ANY resolve from this agenda is still on the
/// wire ([inFlight]) — twin of Android CalendarScreen's screen-wide `mutating` gate. A check on this
/// sheet's own key let a close-and-reopen of the same stale row mint a fresh key while the first
/// resolve was unanswered; on a living reminder the first had already rolled to the next day, so
/// the second logged a dose for that day too.
func beginResolve(_ eventId: String, held: ResolveKey?, inFlight: String?) -> ResolveKey? {
    guard inFlight == nil else { return nil }
    return resolveKeyFor(eventId, held: held)
}

/// The read of a month older than the default event read: the last window that loaded stays while
/// the next one loads. Twin: Android CalendarScreen's `MonthRead`.
struct MonthEvents: Sendable {
    let window: CalendarGridWindow
    let events: [EventOut]
}

private let monthLoadingText = "Loading this month…"
private let monthFailedText = "Couldn't load this month. Try again."

struct MonthRead {
    let events: [EventOut]?
    let loading: Bool
    let failed: Bool
    let onRetry: () -> Void
}

struct CalendarScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenReminders: () -> Void
    let onChanged: () -> Void
    let preselectMemberId: String?
    let initialEventId: String?
    let onInitialEventResolved: (EventOut) -> Void
    let unlocked: Bool

    // "" = everyone; otherwise show only one person's events (agenda + Today + month grid).
    @State private var memberFilter: String
    private let gridToday: LocalDate
    @State private var gridMonth: YearMonth

    init(
        repo: DossierMDRepository,
        session: Session,
        preselectMemberId: String? = nil,
        initialEventId: String? = nil,
        onInitialEventResolved: @escaping (EventOut) -> Void = { _ in },
        onOpenReminders: @escaping () -> Void,
        onChanged: @escaping () -> Void = {},
        unlocked: Bool = true,
        today: LocalDate = LocalDate.now()
    ) {
        self.unlocked = unlocked
        gridToday = today
        _gridMonth = State(initialValue: YearMonth.from(today))
        self.repo = repo
        self.session = session
        self.preselectMemberId = preselectMemberId
        self.initialEventId = initialEventId
        self.onInitialEventResolved = onInitialEventResolved
        self.onOpenReminders = onOpenReminders
        self.onChanged = onChanged
        _memberFilter = State(initialValue: preselectMemberId ?? "")
    }

    var body: some View {
        EventAgenda(
            repo: repo,
            session: session,
            title: "Calendar",
            addLabel: "Add event",
            addDefaultType: "appointment",
            addDefaultMemberId: effectiveCalendarAddMemberId(
                memberFilter: memberFilter,
                selfMemberId: session.defaultPersonId
            ),
            initialEventId: initialEventId,
            onInitialEventResolved: onInitialEventResolved,
            gridWindow: calendarGridWindow(gridMonth, gridToday),
            filter: { memberFilter.isEmpty || $0.member_id == memberFilter },
            headerAction: {
                Button(action: onOpenReminders) {
                    Text("Measurement reminders").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            },
            // Today's agenda first, then the month grid — both over the same loaded events and
            // sharing the agenda's event detail dialog (tap an event → openDetail).
            topContent: { allEvents, members, hidePast, openDetail, monthRead in
                let nameById = Dictionary(
                    members.map { ($0.id, $0.display_name) },
                    uniquingKeysWith: { _, b in b }
                )
                // A per-person filter (the agenda uses `filter`; Today + the grid filter here too).
                if members.count > 1 {
                    SectionCard("Show") {
                        ChipRow(
                            options: [("", "Everyone")] + personOptions(members),
                            selected: memberFilter,
                            onSelect: { memberFilter = $0 }
                        )
                    }
                }
                let shows: (EventOut) -> Bool = { memberFilter.isEmpty || $0.member_id == memberFilter }
                let todays = allEvents
                    .filter(shows)
                    .filter { !occurrencesInRange($0, gridToday, gridToday).isEmpty }
                    .sorted(by: eventTimeOrder)
                SectionCard("Today") {
                    if todays.isEmpty {
                        MutedText("Nothing scheduled today.")
                    } else {
                        ForEach(todays, id: \.id) { e in
                            let sub = [eventTimeLabel(e), nameById[e.member_id]]
                                .compactMap { $0 }
                                .joined(separator: " · ")
                            RegimenEventRow(
                                event: e,
                                subtitle: sub.isEmpty ? "All day" : sub,
                                onClick: { openDetail(e) }
                            )
                        }
                    }
                }
                SectionCard {
                    if let monthRead, monthRead.loading {
                        MutedText(monthLoadingText)
                    } else if let monthRead, monthRead.failed {
                        Text(monthFailedText).foregroundStyle(Color.brandDestructive)
                        Button("Retry month", action: monthRead.onRetry)
                    }
                    MonthGrid(
                        events: (monthRead?.events ?? allEvents).filter(shows),
                        members: members,
                        hidePast: hidePast,
                        today: gridToday,
                        month: $gridMonth,
                        readMessage: monthRead?.loading == true ? monthLoadingText
                            : monthRead?.failed == true ? monthFailedText : nil,
                        onEventClick: openDetail
                    )
                }
            },
            onChanged: onChanged, unlocked: unlocked
        )
        .onChange(of: preselectMemberId) { _, memberId in
            memberFilter = memberId ?? ""
        }
    }
}

/// Shared events agenda: lists overdue/upcoming/past events (optionally filtered),
/// with add/edit/resolve/delete via the canonical event dialogs. Powers both the
/// Calendar and Reminders pages so their rows and logic never diverge.
/// (Kotlin `private fun EventAgenda` in Screens.kt — internal here because the two
/// screens it powers live in separate Swift files.)
struct EventAgenda<HeaderAction: View, TopContent: View>: View {
    let repo: DossierMDRepository
    let session: Session
    let title: String
    let addLabel: String
    let addDefaultType: String
    let addDefaultMemberId: String?
    let initialEventId: String?
    let onInitialEventResolved: (EventOut) -> Void
    // Set while the month grid shows a month the default event read does not reach.
    let gridWindow: CalendarGridWindow?
    let filter: (EventOut) -> Bool
    let intro: String?
    let emptyText: String
    let overdueLabel: String
    let headerAction: (() -> HeaderAction)?
    // Optional content above the agenda, given the loaded events/members/hide-past flag
    // and a callback to open the shared detail dialog — so the month grid reuses the
    // agenda's own event-mutation wiring rather than duplicating it.
    let topContent: (([EventOut], [MemberDto], Bool, @escaping (EventOut) -> Void, MonthRead?) -> TopContent)?
    // Called after any event mutation so the caller can refresh app-global views — the
    // notifications bell (event changes add / cascade-delete / advance reminders) doesn't
    // live on this screen, so a local refresh alone leaves it stale until foreground/SSE.
    let onChanged: () -> Void

    @ObservedObject private var offlineState = OfflineState.shared
    @State private var refresh = 0
    @State private var detail: EventOut?
    // The open detail sheet's resolve: its Idempotency-Key, minted at the
    // sheet's first resolve and dropped when the sheet closes; the key on the wire; and its failure.
    // A resolve used to close the sheet behind `try?`, so after a lost answer the only retry was a
    // fresh keyless one — which, on a living reminder the first attempt had already rolled forward,
    // logged a second dose dated the NEXT day. The sheet now stays open and a retry replays.
    @State private var resolveKey: ResolveKey?
    @State private var resolvingKey: String?
    @State private var resolveError: String?
    // A reschedule is a different create from the resolve, so it carries its own key: one per event,
    // kept by a failure for the retry and dropped once the clone lands. It shares the resolve's
    // wire gate (`resolvingKey`) and line (`resolveError`): one write from the sheet at a time, and
    // its failure said under the sheet the same way.
    @State private var actionWrites: [String: CreateSubmit] = [:]
    @State private var detailDrafts = EventDetailDrafts()
    @State private var capturedEvents: [String: EventOut] = [:]
    /// Under the detail sheet (EventDetailDialog has no busy or error slot): the resolve on the wire,
    /// else its failure. "Saving…" is also why a tap does nothing until that resolve settles.
    private var resolveLine: (text: String, color: Color)? {
        if canEdit(session) && offlineState.offline { return (text: "Connect to update, delete or reschedule this event.", color: Color.brandMutedFg) }
        if resolvingKey != nil { return (text: "Saving…", color: Color.brandMutedFg) }
        if let resolveError { return (text: resolveError, color: Color.brandDestructive) }
        return nil
    }
    @State private var pendingInitialEventId: String?
    @State private var editEvent: EventOut?
    @State private var addOpen = false
    @State private var addOpenRevision = 0
    // Reminders: Add first asks what the reminder is for; its answer opens the event form once
    // the chooser's sheet has gone.
    @State private var chooserOpen = false
    @State private var quickAdd: (memberId: String, kind: ReminderKind)?
    @State private var chosen = false
    private var addOwner: WriteOwner {
        formWriteOwner(repo, session.activeFamilyId, addDefaultMemberId ?? "new-event", "events", userId: session.me.id)
    }
    @State private var events: LoadState<[EventOut]> = .loading
    @State private var monthEvents = RetainedRead<MonthEvents?>()
    @State private var monthRetry = 0
    @State private var members: LoadState<[MemberDto]> = .loading
    @State private var usage: LoadState<UsageOut> = .loading
    private let today: String // ISO; sorts as string
    private let unlocked: Bool
    // Due now / Upcoming by the reminder's own instant rather than its day.
    private let dueBuckets: Bool
    private let onNavigate: (String) -> Void
    // Reminders: the last events read, shown while they are read again.
    @State private var lastEvents: [EventOut]?
    @State private var showAgenda = false

    init(
        repo: DossierMDRepository,
        session: Session,
        title: String,
        addLabel: String,
        addDefaultType: String,
        addDefaultMemberId: String?,
        initialEventId: String? = nil,
        onInitialEventResolved: @escaping (EventOut) -> Void = { _ in },
        gridWindow: CalendarGridWindow? = nil,
        filter: @escaping (EventOut) -> Bool,
        intro: String? = nil,
        emptyText: String = "Nothing scheduled.",
        overdueLabel: String = "Overdue",
        @ViewBuilder headerAction: @escaping () -> HeaderAction,
        @ViewBuilder topContent: @escaping ([EventOut], [MemberDto], Bool, @escaping (EventOut) -> Void, MonthRead?) -> TopContent,
        onChanged: @escaping () -> Void = {},
        unlocked: Bool = true, todayDate: String = LocalDate.now().description
    ) {
        self.repo = repo
        self.session = session
        self.title = title
        self.addLabel = addLabel
        self.addDefaultType = addDefaultType
        self.addDefaultMemberId = addDefaultMemberId
        self.initialEventId = initialEventId
        self.onInitialEventResolved = onInitialEventResolved
        _pendingInitialEventId = State(initialValue: initialEventId)
        self.gridWindow = gridWindow
        self.filter = filter
        self.intro = intro
        self.emptyText = emptyText
        self.overdueLabel = overdueLabel
        self.headerAction = headerAction
        self.topContent = topContent
        self.onChanged = onChanged
        self.today = todayDate
        self.unlocked = unlocked
        self.dueBuckets = false
        self.onNavigate = { _ in }
    }

    // Reload this screen's events AND notify the caller (bell).
    private func bump() {
        refresh += 1
        onChanged()
    }

    private func monthRead(_ identity: String) -> MonthRead? {
        guard let gridWindow else { return nil }
        let read = monthEvents.visible(for: identity)
        let loaded = read.result.value.flatMap { $0 }
        // A month not read yet must not look empty; a reload of the one on screen says nothing.
        let pending = loaded?.window != gridWindow
        let failed = pending && !read.loading && read.failure != nil
        return MonthRead(events: loaded?.events, loading: pending && !failed, failed: failed) { monthRetry += 1 }
    }

    private func openDetail(_ event: EventOut) {
        detail = actionWrites[event.id]?.snapshot != nil ? capturedEvents[event.id] ?? event : event
    }

    private func openInitialEvent() {
        guard detail == nil, let loadedEvents = events.value else { return }
        var pendingId = pendingInitialEventId
        guard let eventId = consumeInitialCalendarEventId(
            &pendingId,
            availableEventIds: loadedEvents.map(\.id)
        ),
              let event = loadedEvents.first(where: { $0.id == eventId })
        else { return }
        pendingInitialEventId = pendingId
        onInitialEventResolved(event)
        openDetail(event)
    }

    private func dispatchAction(_ proposal: WriteSnapshot) {
        let target = proposal.owner.subjectId
        var write = actionWrites[target] ?? CreateSubmit()
        let started = write.begin(snapshot: proposal)
        actionWrites[target] = write
        if let detail, detail.id == target { capturedEvents[target] = detail }
        guard let frozen = started else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                if snapshot.owner.endpoint.hasSuffix("/resolve") {
                    _ = try await repo.api.resolveEvent(snapshot.owner.familyId, snapshot.owner.subjectId,
                        idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                } else {
                    _ = try await repo.api.createEvent(snapshot.owner.familyId, idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                }
                return .SYNCED
            }
            guard actionWrites[target]?.snapshot == frozen, session.activeFamilyId == frozen.owner.familyId,
                  formWriteCurrent(frozen, repo: repo) else { return }
            actionWrites[target]?.end(outcome: result.outcome, error: result.error)
            if result.outcome != nil && result.error == nil {
                actionWrites[target] = nil
                detailDrafts.remove(target)
                capturedEvents[target] = nil
                if detail?.id == target { detail = nil }
                bump()
            }
        }
    }

    var body: some View {
        RegimenDisplayOwner(repo: repo, session: session, unlocked: unlocked) { _ in agenda }
    }
    @ViewBuilder private func groups(_ list: [EventOut], hidePast: Bool, now: Date) -> some View {
        let scheduled = list.filter { $0.status == "scheduled" }
            .sorted(by: dueBuckets ? reminderDueOrder : eventChronologicalOrder)
        // On Reminders the server's due instant decides: a 20:00 reminder is upcoming at 09:00.
        let isDue: (EventOut) -> Bool = { dueBuckets ? isReminderDue($0, now) : $0.scheduled_for < today }
        // Hide past reminder occurrences (measurement/supplement/sleep) when the
        // unit's setting is on — mirrors the web CalendarWidget filter.
        let overdue = scheduled.filter(isDue)
            .filter { !(hidePast && $0.scheduled_for < today && reminderLapses($0)) }
        let upcoming = scheduled.filter { !isDue($0) }
        let past = list
            .filter { $0.status != "scheduled" }
            .sorted { eventChronologicalOrder($1, $0) }
        VStack(alignment: .leading, spacing: 12) {
            let shown = dueBuckets && !showAgenda ? overdue : overdue + upcoming + past
            RegimenDisplayFeedback(hasLinkedRegimen: shown.contains { $0.supplement_id != nil })
            EventGroup(title: overdueLabel, events: overdue) { openDetail($0) }
            if dueBuckets {
                DisclosureGroup("Upcoming and past reminders", isExpanded: $showAgenda) {
                    VStack(alignment: .leading, spacing: 12) {
                        if upcoming.isEmpty && past.isEmpty { MutedText(emptyText) }
                        EventGroup(title: "Upcoming", events: upcoming) { openDetail($0) }
                        EventGroup(title: "Past", events: past) { openDetail($0) }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                .frame(minHeight: 44)
            } else {
                EventGroup(title: "Upcoming", events: upcoming) { openDetail($0) }
                EventGroup(title: "Past", events: past) { openDetail($0) }
            }
        }
    }

    /// The Reminders page: every reminder with its switch, and what is due or coming.
    @ViewBuilder private func reminders(hidePast: Bool) -> some View {
        let known = events.value ?? (events.isLoading ? lastEvents : nil)
        if let known {
            // Event times are whole minutes, so a reminder moves to Due now on its own.
            TimelineView(.everyMinute) { timeline in
                groups(known.filter(filter), hidePast: hidePast, now: timeline.date)
            }
        } else if events.isLoading {
            ProgressView().controlSize(.small)
        } else {
            PollReadError(message: LIST_READ_ERROR, checking: false, retryLabel: "Try again") { refresh += 1 }
        }
        ReminderSchedules(repo: repo, session: session, events: known, members: members.value ?? [],
                          todayIso: today, unlocked: unlocked, onOpen: openDetail, onNavigate: onNavigate, onChanged: bump)
    }
    @ViewBuilder private var agenda: some View {
        let fid = session.activeFamilyId
        let monthIdentity = "\(session.me.id)|\(fid)"
        let editable = canEdit(session) // read-only viewers get no write affordances
        // Default on (matches the server default) — keeps the agenda forward-looking by
        // dropping past occurrences of recurring "do this" reminders.
        let hidePast = usage.value?.hide_past_reminders ?? true

        ScreenColumn(title) {
            if let intro { MutedText(intro) }
            if editable {
                Button {
                    // An unresolved save reopens as it was left; it can't change its kind.
                    if dueBuckets && CreateSubmitStore.shared.peek(addOwner)?.snapshot == nil {
                        chooserOpen = true
                    } else {
                        addOpen = true
                    }
                } label: {
                    Text(addLabel).frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
            if let headerAction { headerAction() }
            // Month grid (when supplied) sits above the agenda, sharing the same loaded
            // events/members and the agenda's detail dialog (tap an event → `detail`).
            if let topContent, let ev = events.value, let mem = members.value {
                topContent(ev.filter { !isReminderOff($0) }, mem, hidePast, { openDetail($0) }, monthRead(monthIdentity))
            }
            if dueBuckets {
                reminders(hidePast: hidePast)
            } else {
                ListState(state: events, empty: emptyText, onRetry: { refresh += 1 }) { all in
                    let list = all.filter { filter($0) && !isReminderOff($0) }
                    if list.isEmpty {
                        MutedText(emptyText)
                    } else {
                        // Event times are whole minutes, so a reminder moves to Due now on its own.
                        TimelineView(.everyMinute) { timeline in
                            groups(list, hidePast: hidePast, now: timeline.date)
                        }
                    }
                }
            }
        }
        // With the reminders that are off, so one can be opened by its id. Only Reminders lists them.
        .loadTask(id: "\(fid)|\(refresh)", into: $events) { try await repo.api.events(fid, includeOff: true) }
        .onChange(of: events.value) { _, read in if let read { lastEvents = read } }
        .retainedLoadTask(
            identity: monthIdentity,
            id: "\(gridWindow?.start.description ?? "")|\(refresh)|\(monthRetry)", into: $monthEvents
        ) { [repo, gridWindow] in
            guard let gridWindow else { return nil }
            // Never from the saved copy, which holds only the default read: it would show an old
            // month as empty.
            return MonthEvents(window: gridWindow, events: try await repo.rawApi.events(
                fid, start: gridWindow.start.description, end: gridWindow.end.description))
        }
        .loadTask(id: fid, into: $members) { try await repo.api.members(fid) }
        .loadTask(id: fid, into: $usage) { try await repo.api.usage(fid) }
        .onChange(of: events.value?.map(\.id) ?? [], initial: true) { _, _ in openInitialEvent() }
        .onChange(of: initialEventId) { _, eventId in
            pendingInitialEventId = eventId
            if detail?.id != eventId { detail = nil }
            openInitialEvent()
        }
        .sheet(item: $detail, onDismiss: {
            resolveKey = nil
            resolveError = nil
        }) { e in
            EventDetailDialog(
                e: e,
                today: today,
                readOnly: !editable,
                draft: detailDrafts.draft(for: e.id),
                write: actionWrites[e.id],
                error: resolveLine?.text,
                busy: resolvingKey != nil,
                onRetry: { if let snapshot = actionWrites[e.id]?.snapshot { dispatchAction(snapshot) } },
                onStartNewAfterReview: {
                    // The sheet holds the event as it was opened; close it and read the list again.
                    actionWrites[e.id]?.startNewAfterReview()
                    capturedEvents[e.id] = nil
                    detail = nil
                    refresh += 1
                },
                onResolve: { status in
                    guard !offlineState.offline else { return }
                    do {
                        let write = actionWrites[e.id] ?? CreateSubmit()
                        let owner = formWriteOwner(repo, fid, e.id, "events/\(e.id)/resolve", userId: session.me.id)
                        dispatchAction(try formWriteSnapshot(EventResolve(status: status, scheduled_for: e.scheduled_for), owner: owner, submit: write))
                    } catch { resolveError = formWriteFailureMessage(error, "Could not prepare this update.") }
                },
                onEdit: {
                    // The sheet (and its resolve key) stays until a resolve on the wire settles.
                    guard resolvingKey == nil else { return }
                    // Swap sheets: dismiss the detail first, then present the editor
                    // (SwiftUI can't present while another sheet is dismissing).
                    detail = nil
                    Task { @MainActor in
                        try? await Task.sleep(nanoseconds: 350_000_000)
                        editEvent = e
                    }
                },
                onDelete: {
                    guard !offlineState.offline else { return }
                    guard resolvingKey == nil else { return }
                    let key = UUID().uuidString
                    resolvingKey = key
                    resolveError = nil
                    Task { @MainActor in
                        let failure = await runFormWrite(key: key, failure: "Could not delete this event. Try again.") { _ in
                            try await repo.api.deleteEvent(fid, e.id)
                        }
                        if let failure {
                            if detail?.id == e.id { resolveError = failure }
                        } else {
                            if detail?.id == e.id { detail = nil }
                            bump()
                        }
                        if resolvingKey == key { resolvingKey = nil }
                    }
                },
                onReschedule: { date in
                    guard !offlineState.offline else { return }
                    guard resolvingKey == nil else { return }
                    do {
                        let write = actionWrites[e.id] ?? CreateSubmit()
                        let owner = formWriteOwner(repo, fid, e.id, "events", userId: session.me.id)
                        dispatchAction(try formWriteSnapshot(rescheduledEventCreate(e, date), owner: owner, submit: write))
                    } catch { resolveError = formWriteFailureMessage(error, "Could not prepare this event.") }
                },
                onDismiss: { if resolvingKey == nil { detail = nil } }
            )
        }
        .onChange(of: fid) { _, _ in
            detail = nil; lastEvents = nil; actionWrites.removeAll(); detailDrafts.removeAll(); capturedEvents.removeAll()
        }
        .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
            detail = nil; lastEvents = nil; actionWrites.removeAll(); detailDrafts.removeAll(); capturedEvents.removeAll()
        }
        .background {
            AddEventDialog(
                members: members.value ?? [],
                defaultMemberId: quickAdd?.memberId ?? addDefaultMemberId,
                onDismiss: { addOpen = false },
                // Keyed: the sheet stays open as typed on a failure, and the retry replays its key.
                onSave: { create, createKey in
                    _ = try await repo.api.createEvent(fid, idempotencyKey: createKey, bodyJson: try formWriteBody(create))
                    try formWriteCheckCurrent(repo)
                    addOpen = false
                    bump()
                },
                defaultType: quickAdd?.kind.eventType ?? addDefaultType,
                customReminder: quickAdd?.kind == .custom,
                offerScreenings: session.operatorFlag("screening"),
                writeOwner: addOwner,
                isPresented: $addOpen,
                onAcknowledged: { addOpenRevision += 1 }, tokens: repo.tokens)
            .id("\(session.me.id)|\(fid)|addOpen|\(addOpenRevision)")
        }
        .sheet(isPresented: $chooserOpen, onDismiss: {
            guard chosen else { return }
            chosen = false
            addOpen = true
        }) {
            let people = (members.value ?? []).filter { $0.linked_unit_name == nil }
            AddReminderDialog(
                repo: repo,
                session: session,
                members: people,
                defaultMemberId: people.first { $0.id == ActivePerson.shared.memberId }?.id ?? addDefaultMemberId,
                onEvent: { person, kind in
                    quickAdd = (person, kind)
                    addOpenRevision += 1 // a fresh form for this choice
                    chosen = true
                    chooserOpen = false
                },
                onRegimenSaved: {
                    chooserOpen = false
                    SupplementsRefresh.shared.bump()
                    bump()
                },
                onDismiss: { chooserOpen = false }
            )
        }
        .sheet(item: $editEvent) { e in
            AddEventDialog(
                members: members.value ?? [],
                defaultMemberId: e.member_id,
                onDismiss: { editEvent = nil },
                // A PATCH: no create key. A failure keeps the sheet open with the reason.
                onSave: { upd, _ in
                    _ = try await repo.api.updateEvent(fid, e.id, upd, clear: EventUpdateBody.formClears)
                    editEvent = nil
                    bump()
                },
                existing: e, offerScreenings: session.operatorFlag("screening"), tokens: repo.tokens)
        }
    }
}

extension EventAgenda where HeaderAction == EmptyView, TopContent == EmptyView {
    /// Agenda-only variant (no header action, no month grid) — the RemindersScreen shape.
    init(
        repo: DossierMDRepository,
        session: Session,
        title: String,
        addLabel: String,
        addDefaultType: String,
        filter: @escaping (EventOut) -> Bool,
        intro: String? = nil,
        emptyText: String = "Nothing scheduled.",
        overdueLabel: String = "Overdue",
        onChanged: @escaping () -> Void = {},
        unlocked: Bool = true, todayDate: String = LocalDate.now().description,
        onNavigate: @escaping (String) -> Void = { _ in }
    ) {
        self.repo = repo
        self.session = session
        self.title = title
        self.addLabel = addLabel
        self.addDefaultType = addDefaultType
        self.addDefaultMemberId = session.defaultPersonId
        self.initialEventId = nil
        self.onInitialEventResolved = { _ in }
        self._pendingInitialEventId = State(initialValue: nil)
        self.gridWindow = nil
        self.filter = filter
        self.intro = intro
        self.emptyText = emptyText
        self.overdueLabel = overdueLabel
        self.headerAction = nil
        self.topContent = nil
        self.onChanged = onChanged
        self.today = todayDate
        self.unlocked = unlocked
        self.dueBuckets = true
        self.onNavigate = onNavigate
    }
}

private struct EventGroup: View {
    let title: String
    let events: [EventOut]
    let onOpen: (EventOut) -> Void
    @Environment(\.remindersBlocked) private var remindersBlocked

    var body: some View {
        if !events.isEmpty {
            SectionCard(title) {
                ForEach(events, id: \.id) { e in
                    RegimenEventRow(
                        event: e,
                        subtitle: [
                            remindersBlocked && e.status == "scheduled" ? REMINDER_BLOCKED : eventStatusLabel(e.status),
                            e.event_type.replaceFirstCharUppercase(),
                            fmtDate(e.scheduled_for) + (eventTimeLabel(e).map { " \($0)" } ?? ""),
                            reminderTimeNote(e, isoDate(in: displayZone())),
                        ].compactMap { $0 }.joined(separator: " · "),
                        onClick: { onOpen(e) }
                    )
                }
            }
        }
    }
}

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
