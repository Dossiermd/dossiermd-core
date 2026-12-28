import SwiftUI

// Port of android ui/NotificationsScreen.kt — keep in lockstep (see ios/PORTING.md).

/// Notification centre — all kinds (reminders, readings-due, family-health alerts,
/// connection/link requests, support replies). Tapping a row marks it read (if unread) and
/// jumps to the relevant page: family-history alerts → Family history, link requests →
/// Connections, supplement reminders → a regimen-aware "mark taken" dialog, sleep reminders
/// → Sleep, support replies → the ticket thread, event/reading reminders → the person (or
/// Calendar).
struct NotificationsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onChanged: () -> Void
    let onNavigate: (String) -> Void

    @StateObject private var captures = PendingCaptures()
    @State private var takeReceipt: CaptureReceipt?
    @State private var actionError: String?
    @State private var markedCaptures: Set<String> = []
    @StateObject private var actions = ActionWrites()
    @State private var refresh = 0
    @State private var notesRead = RetainedRead<[NotificationOut]>()
    // This State is scoped to the shell lifetime and is recreated even on same-user login.
    @State private var readLifetime = UUID().uuidString
    private var readIdentity: String { "\(readLifetime)|\(session.me.id)|\(session.activeFamilyId)" }
    private var visibleRead: RetainedRead<[NotificationOut]> { notesRead.visible(for: readIdentity) }
    private var notes: LoadState<[NotificationOut]> { visibleRead.result }
    private var currentReady: Bool {
        guard case .loaded = visibleRead.current else { return false }
        return !visibleRead.loading && visibleRead.failure == nil
    }
    // A tapped supplement reminder opens a regimen-aware take dialog.
    @State private var supplementTake: NotificationOut?

    init(
        repo: DossierMDRepository,
        session: Session,
        onChanged: @escaping () -> Void,
        onNavigate: @escaping (String) -> Void
    ) {
        self.repo = repo
        self.session = session
        self.onChanged = onChanged
        self.onNavigate = onNavigate
    }

    private func markRead(_ n: NotificationOut) {
        guard currentReady else { return }
        if !n.read {
            let fid = session.activeFamilyId
            actions.run("read|\(n.id)", "Could not mark this notification read. Try again.") {
                try await repo.api.markNotificationRead(fid, n.id)
            } onDone: { refresh += 1; onChanged() }
        }
    }

    private func markAcceptedCaptures() {
        guard currentReady else { return }
        for write in captures.current(repo).writes where write.familyId == session.activeFamilyId &&
            write.notificationId != nil && write.confirmedId != nil && write.failureStatus == nil {
            guard let note = notes.value?.first(where: { $0.id == write.notificationId }),
                  markedCaptures.insert(write.idempotencyKey).inserted else { continue }
            Task { @MainActor in
                do {
                    if !note.read { try await repo.api.markNotificationRead(session.activeFamilyId, note.id) }
                    actionError = nil; refresh += 1; onChanged()
                } catch {
                    markedCaptures.remove(write.idempotencyKey)
                    actionError = "Dose saved. Could not mark this notification read. Try again."
                }
            }
        }
    }

    private func snooze(_ n: NotificationOut) {
        guard currentReady else { return }
        let fid = session.activeFamilyId
        actions.run("snooze|\(n.id)", "Could not snooze this notification. Try again.") {
            try await repo.api.snoozeNotification(fid, n.id, minutes: 60)
        } onLanded: { Reminders.snoozed(repo, n) } onDone: { refresh += 1; onChanged() }
    }

    var body: some View {
        let fid = session.activeFamilyId

        NotificationsOffScreen {
        ScreenColumn("Notifications") {
            if let text = takeReceipt?.text(captures.current(repo).writes) { MutedText(text) }
            if let actionError {
                WriteErrorText(message: actionError)
                Button("Retry marking read") { markAcceptedCaptures() }
            }
            ForEach(captures.current(repo).writes.filter { $0.familyId == fid && $0.notificationId != nil && $0.failureStatus != nil }, id: \.idempotencyKey) { write in
                let title = notes.value?.first { $0.id == write.notificationId }.map { notificationTitle($0) } ?? "Reminder dose"
                RefusedCaptureReceipt(repo: repo, write: write, title: "Dose refused: \(title)", noun: "dose")
            }
            SectionCard {
                if let failure = visibleRead.failure {
                    PollReadError(
                        message: { if case .loaded = notes { return retainedReadMessage("your notifications") }
                            return emergencySectionError("your notifications") }(),
                        checking: visibleRead.loading, failure: failure, includeReason: true, succeededAt: visibleRead.succeededAt, onRetry: { refresh += 1 })
                }
                if visibleRead.failure == nil || notes.value != nil {
                ListState(state: notes, empty: "Nothing to see here", onRetry: { refresh += 1 }) { list in
                    let sorted = list.sorted {
                        ($0.due_on ?? $0.scheduled_for ?? "") > ($1.due_on ?? $1.scheduled_for ?? "")
                    }
                    let held = heldNotice(session.me)
                    ForEach(sorted, id: \.id) { n in
                        let subtitle: String = {
                            if isSupplyAlert(n.kind) { return supplyAlertSubtitle(n) }
                            if n.kind == "security_reset_hold" {
                                // One row for every hold: worded from `/me`'s reset_hold_kind.
                                return [
                                    resetHoldNotice(held.kind, held.banner).body,
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if n.kind == "support" {
                                // Support replies carry their own explanatory line (mirrors the web
                                // bell copy) — the member/kind composition below doesn't fit them.
                                return [
                                    "An operator replied to your support ticket.",
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if n.kind == "security" {
                                // New-sign-in alert: no text is stored server-side; compose the
                                // copy here (mirrors the web bell).
                                return [
                                    "Your account was signed in from a device we haven't seen " +
                                        "before. If this was you, no action is needed — otherwise " +
                                        "change your password and review your devices.",
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if let notice = securityNoticeCopy(n.kind) {
                                // Account security notices: fixed copy, no member name.
                                return [
                                    notice.body,
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if n.kind == "share_used" || n.kind == "sharing_policy" {
                                return [
                                    n.kind == "share_used" ? SHARE_USED_NOTICE : SHARING_POLICY_NOTICE,
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if n.kind == "security_api_token" {
                                return [
                                    API_TOKEN_NOTIFICATION_DETAIL,
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            if n.kind == "file_blocked" {
                                // A file failed the malware scan: the frozen copy, composed here
                                // like the sign-in alert (twin: Android kindNotice).
                                return [
                                    FILE_BLOCKED_NOTIFICATION,
                                    fmtDate(n.due_on ?? n.scheduled_for),
                                    n.read ? nil : "• unread",
                                ].compactMap { $0 }.joined(separator: " · ")
                            }
                            return [
                                kindLabel(n.kind),
                                n.member_name,
                                fmtDate(n.due_on ?? n.scheduled_for),
                                n.read ? nil : "• unread",
                            ].compactMap { $0 }.joined(separator: " · ")
                        }()
                        let open = {
                            // Supplement reminders open a take dialog instead of navigating;
                            // they're marked read once the dose is logged. Logging is a write,
                            // so read-only viewers just mark-read + navigate like any reminder.
                            if isSupplementReminder(n) && canEdit(session) {
                                if currentReady { supplementTake = n }
                            } else {
                                markRead(n)
                                if let dest = destinationFor(n) { onNavigate(dest) }
                            }
                        }
                        if n.kind == "reminder" {
                            RowItem(
                                title: notificationTitle(n, held: held),
                                subtitle: subtitle,
                                onClick: open,
                                leading: { NotificationLeadingIcon(name: notificationIcon(n)) },
                                trailing: { Button("Snooze 1h") { snooze(n) }.disabled(!currentReady) }
                            )
                        } else {
                            RowItem(
                                title: notificationTitle(n, held: held),
                                subtitle: subtitle,
                                onClick: open,
                                leading: { NotificationLeadingIcon(name: notificationIcon(n)) }
                            )
                        }
                    }
                }
                }
            }
        }
        }
        .actionWriteErrors(actions)
        .observeCaptures(repo, captures, "\(session.me.id)|\(fid)")
        .onChange(of: captures.confirmations) { _, _ in markAcceptedCaptures() }
        .onChange(of: notes.value) { _, _ in markAcceptedCaptures() }
        .onChange(of: currentReady) { _, ready in if ready { markAcceptedCaptures() } }
        .retainedLoadTask(identity: readIdentity, id: refresh, into: $notesRead) { try await repo.api.notifications(fid) }
        .sheet(item: $supplementTake) { n in
            SupplementTakeDialog(
                repo: repo,
                familyId: fid,
                supplementId: n.supplement_id ?? "",
                memberId: n.member_id,
                notificationId: n.id,
                dueOn: n.due_on,
                reminderTime: n.scheduled_time,
                memberName: n.member_name,
                onDismiss: { supplementTake = nil },
                onLogged: { captured in
                    supplementTake = nil
                    takeReceipt = captured
                    if captured.outcome == .SYNCED { markRead(n) }
                    refresh += 1
                    onChanged()
                }
            )
        }
    }
}

/// The row's leading kind icon (decorative — the title/subtitle carry the meaning,
/// matching the Android `contentDescription = null`).
private struct NotificationLeadingIcon: View {
    let name: String

    var body: some View {
        Image(systemName: name)
            .font(.system(size: 17))
            .foregroundStyle(Color.brandPrimary)
            .frame(width: 22, height: 22)
            .accessibilityHidden(true)
    }
}

/// A supplement reminder we can act on with the take dialog. A supply alert carries a
/// `supplement_id` but no `event_type`, so it never opens the take dialog.
private func isSupplementReminder(_ n: NotificationOut) -> Bool {
    n.event_type == "supplement" && !(n.supplement_id ?? "").isEmpty
}

/// A supply alert row's subtitle. A supply alert is a standing state, never a dated event: it names
/// the person only — its `due_on` can be the evening before the morning it surfaces (web bell:
/// member name) — plus this bell's unread marker. TWIN: Android `notificationSubtitle`.
func supplyAlertSubtitle(_ n: NotificationOut) -> String {
    [n.member_name, n.read ? nil : "• unread"].compactMap { $0 }.joined(separator: " · ")
}

/// Where tapping a notification should take the user (mirrors the web bell).
@MainActor
func destinationFor(_ n: NotificationOut) -> String? {
    switch true {
    case n.kind == "family_history":
        return "history"
    case n.kind == "link_request", n.kind == "connection_request", n.kind == "connection_accepted":
        return "connections"
    case n.kind == "break_glass":
        return "connections"
    // A caregiver adherence-drop nudge opens the caregiver overview.
    case n.kind == "adherence_drop":
        return notificationActionRoute(n)
    // A supply alert opens its item, on the alert's own person — never the active one.
    case isSupplyAlert(n.kind):
        return supplyAlertItemRoute(n)
    // An operator replied — open that ticket's thread (or the list if the id is missing).
    case n.kind == "support":
        if let route = notificationActionRoute(n) { return route }
        return "support"
    // A new-sign-in alert — review the devices list on the Security screen.
    case n.kind == "inbox", n.kind == "inbox_held":
        return notificationActionRoute(n)
    case n.kind == "security", n.kind == "security_api_token", n.kind == "share_used", n.kind == "sharing_policy",
         securityNoticeCopy(n.kind) != nil:
        return notificationActionRoute(n)
    // A removed document opens its page; a removed member photo has none, so the row stays on the
    // list (nil — never the member's page or the calendar).
    case n.kind == "file_blocked":
        return notificationActionRoute(n)
    // A "log your sleep" reminder jumps to the Sleep screen.
    case n.event_type == "sleep":
        return notificationActionRoute(n)
    // A "write your journal" reminder jumps to the Journal screen.
    case n.event_type == "journal":
        return notificationActionRoute(n)
    // A "log your cycle" reminder jumps to the Cycle screen.
    case n.event_type == "cycle":
        return notificationActionRoute(n)
    // A "log a reading" reminder jumps straight to the pre-filled logging form.
    case n.event_type == "measurement" && n.event_id != nil:
        return notificationActionRoute(n)
    // A "re-take this questionnaire" reminder opens the assessments screen's take flow.
    case n.event_type == "assessment":
        return notificationActionRoute(n)
    // A "log your daily check-in" reminder opens that condition hub's check-in logger.
    case n.event_type == "checkin" && !(n.record_id ?? "").isEmpty:
        return notificationActionRoute(n)
    case n.member_id != nil:
        return "person/\(n.member_id!)"
    default:
        return "calendar"
    }
}

/// A leading icon appropriate to the notification kind (mirrors the web bell).
/// SF Symbol substitution for the Android ImageVector set.
private func notificationIcon(_ n: NotificationOut) -> String {
    switch true {
    case n.kind == "teen_handover":
        return "person.2"
    case n.kind == "family_history":
        return "heart"
    case n.kind == "link_request", n.kind == "connection_request", n.kind == "connection_accepted":
        return "person.2"
    case n.kind == "break_glass":
        return "exclamationmark.triangle"
    case n.kind == "adherence_drop", isSupplyAlert(n.kind):
        return "pills"
    case n.kind == "support":
        return "person.wave.2" // matches Dest.Support
    case n.kind == "inbox", n.kind == "inbox_held":
        return "tray" // matches Dest.Inbox
    case n.kind == "share_used", n.kind == "sharing_policy":
        return "square.and.arrow.up" // the web bell's Share2
    case n.kind == "security", n.kind == "security_api_token", n.kind == "file_blocked",
         securityNoticeCopy(n.kind) != nil:
        return "exclamationmark.shield" // the web bell's ShieldAlert
    case n.event_type == "supplement":
        return "pills"
    case n.event_type == "sleep":
        return "moon.zzz"
    case n.event_type == "cycle":
        return "drop"
    case n.event_type == "assessment":
        return "list.clipboard"
    case n.event_type == "checkin":
        return "checklist"
    default:
        return "calendar"
    }
}

/// `/me`'s waiting hold as the `security_reset_hold` row words it: its kind and the Security
/// banner's own sentence (`UI/RecoveryEscrow.swift` holdBanner). One bell row serves a password
/// reset AND a 72-hour recovery, so the row cannot word itself from its kind alone.
/// TWIN: web NotificationsBell.tsx `useHeldNotice` ↔ Android ui/NotificationsScreen.kt `heldNotice`.
struct HeldNotice: Equatable {
    let kind: String?
    let banner: String?
}

func heldNotice(_ me: Me) -> HeldNotice {
    let release = me.reset_hold_release_at
    // An older server sends no kind; a release time alone is a reset hold (as ResetHoldBanner).
    let kind = me.reset_hold_kind ?? (release != nil ? "reset" : nil)
    return HeldNotice(kind: kind, banner: holdBanner(kind, release.map { fmtDateTime($0) })?.text)
}

/// The bell row's title. A supply alert names its item from the decrypted list, never a date
/// (`supplyAlertTitle`). Internal for NotificationRoutesTests. TWIN: Android `notificationTitle`.
func notificationTitle(_ n: NotificationOut, held: HeldNotice? = nil) -> String {
    switch n.kind {
    case "security_reset_hold": return resetHoldNotice(held?.kind, held?.banner).title
    case "supply_low", "supply_out": return supplyAlertTitle(n.kind, n.title)
    case "teen_handover": return "Ready for their own login?"
    case "family_history": return "Family health update"
    case "link_request": return "Connection link request"
    case "connection_request": return "Connection request"
    case "connection_accepted": return "Connection accepted"
    case "break_glass": return "Emergency access"
    case "adherence_drop": return "Doses being missed"
    case "support": return "Support replied"
    case "security": return "New sign-in to your account"
    case "security_api_token": return API_TOKEN_NOTIFICATION_TITLE
    case "file_blocked": return FILE_BLOCKED_TITLE
    case "inbox", "inbox_held": return inboxNotificationTitle(n.kind) ?? n.kind
    case "share_used": return SHARE_USED_TITLE
    case "sharing_policy": return SHARING_POLICY_TITLE
    default: return securityNoticeCopy(n.kind)?.title ?? n.title ?? "Reminder"
    }
}

private func kindLabel(_ kind: String) -> String {
    switch kind {
    case "reminder": return "Reminder"
    case "teen_handover": return "Login access"
    case "family_history": return "Family history"
    case "link_request": return "Link request"
    case "inbox", "inbox_held": return "Inbox"
    default: return kind.replacingOccurrences(of: "_", with: " ").replaceFirstCharUppercase()
    }
}

/// Tapping a supplement reminder shows the EXACT regimen (name, brand, dose,
/// frequency, time-of-day + intake timing — via the shared SupplementsScreen
/// helpers) and lets the user log it two ways:
///   • "Taken as prescribed" → log with an empty body (records the prescribed dose).
///   • "Taken — adjust"       → reveal a dose field (prefilled) and a time field
///     (prefilled now) → log with the adjusted dose + ISO taken_at.
private struct SupplementTakeDialog: View {
    let repo: DossierMDRepository
    let familyId: String
    let supplementId: String
    let memberId: String?
    let notificationId: String
    let dueOn: String?
    let reminderTime: String?
    // Whose regimen this is — shown so a shared supplement (two people both take
    // Vitamin D) is unambiguous about who you're logging the dose for.
    var memberName: String? = nil
    let onDismiss: () -> Void
    let onLogged: (CaptureReceipt) -> Void

    // Fetch the supplement via the existing list API and find it by id (no per-id GET).
    @State private var supplements: LoadState<[SupplementOut]> = .loading
    @State private var adjust = false
    @State private var dose = ""
    @State private var time = nowClock()
    // One retained keyed attempt per reminder: busy, frozen input, error and Retry in place; the
    // dialog closes only once the write has a receipt. TWIN: Android NotificationsScreen
    // SupplementTakeDialog / web SupplementReminderDialog.
    @State private var submit = CreateSubmit()
    @State private var leaving = false

    init(
        repo: DossierMDRepository,
        familyId: String,
        supplementId: String,
        memberId: String?,
        notificationId: String,
        dueOn: String?,
        reminderTime: String?,
        memberName: String? = nil,
        onDismiss: @escaping () -> Void,
        onLogged: @escaping (CaptureReceipt) -> Void
    ) {
        self.repo = repo
        self.familyId = familyId
        self.supplementId = supplementId
        self.memberId = memberId
        self.notificationId = notificationId
        self.dueOn = dueOn
        self.reminderTime = reminderTime
        self.memberName = memberName
        self.onDismiss = onDismiss
        self.onLogged = onLogged
    }

    private var supplement: SupplementOut? {
        supplements.value?.first { $0.id == supplementId && $0.member_id == memberId }
    }

    private var locked: Bool { submit.editsLocked }
    /// "Taken as prescribed" (no dose) is the moment it was tapped: Retry sends that, not a later one.
    private var asPrescribed: Bool {
        !adjust && submit.snapshot.flatMap { try? $0.decoded(SupplementIntakeCreate.self) }?.dose == nil
    }
    private func close() {
        guard !submit.saving else { return }
        if submit.snapshot != nil { leaving = true } else { onDismiss() }
    }

    private func logTaken(_ create: SupplementIntakeCreate) {
        guard !locked else { return }
        do { send(try formWriteSnapshot(create, owner: formWriteOwner(repo, familyId, supplement?.member_id ?? "", "supplements/\(supplementId)/log"), submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Couldn't log this dose.")) }
    }

    /// The one sender for both choices and Retry (a closure, so its keyed write is this dialog's
    /// own). Offline-capable (queued + replayed on a transport failure); the reminder id rides the
    /// same attempt, so it is marked once the dose is confirmed. Closes after durable capture; a
    /// later refusal stays visible and leaves the reminder unread.
    private var send: (WriteSnapshot) -> Void { { proposal in
        guard formWriteCurrent(proposal, repo: repo), let frozen = submit.begin(snapshot: proposal) else { return }
        Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                try await CaptureIdentity.$notificationId.withValue(notificationId) {
                    try await repo.logSupplementIntake(snapshot.owner.familyId, supplementId,
                        try snapshot.decoded(SupplementIntakeCreate.self), idempotencyKey: snapshot.key)
                }
            }
            guard submit.snapshot == frozen, formWriteCurrent(frozen, repo: repo) else { return }
            submit.end(outcome: result.outcome, error: result.error)
            if let outcome = result.outcome { onLogged(CaptureReceipt(key: frozen.key, outcome: outcome)) }
        }
    } }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        FormActionMessage(error: submit.error,
                            onRetry: (asPrescribed ? submit.canReplay : submit.canRetry) ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
                            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                    if let supplement {
                            // Whose dose this is — disambiguates a supplement shared across people.
                            Text(supplement.name).font(.headline)
                            if supplement.exclude_from_processing { Text("Kept private").font(.caption) }
                            if let memberName, !memberName.isEmpty {
                                Text("For \(memberName)")
                                    .font(.subheadline)
                                    .fontWeight(.semibold)
                            }
                            // Show the exact regimen via the shared SupplementsScreen helpers.
                            let summary = supplementSummary(supplement)
                            if !summary.isEmpty { MutedText(summary) }
                            if let next = regimenNextDueLabel(supplement, supplement.doses_today, Date()) { MutedText(next) }
                            if let notes = supplement.notes, !notes.isEmpty { MutedText(notes) }

                            if adjust {
                                Spacer().frame(height: 4)
                                Field("Dose taken", text: $dose).disabled(locked)
                                TimeField("Time taken", value: time) { time = $0 }.disabled(locked)
                            } else {
                                Spacer().frame(height: 4)
                                Button("Taken — adjust") { adjust = true }.disabled(locked)
                            }
                        } else {
                            MutedText("Loading regimen…")
                        }
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(regimenVocabulary(supplement?.kind).reminder)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    if adjust {
                        Button("Back") { adjust = false }.disabled(locked)
                    } else {
                        Button("Cancel", action: close).disabled(submit.saving)
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    if adjust {
                        Button(submit.saving ? "Saving…" : "Log adjusted") {
                            let trimmed = dose.trimmingCharacters(in: .whitespacesAndNewlines)
                            let now = Date()
                            let lateDay = lateDoseDay(supplement, dueOn: dueOn, now: now)
                            logTaken(SupplementIntakeCreate(
                                taken_on: lateDay,
                                taken_at: takenAt(time, lateDay: lateDay, now: now),
                                dose: trimmed.isEmpty ? nil : trimmed,
                                reminder_time: answeredReminder(supplement, dueOn: dueOn, time: reminderTime, now: now)
                            ))
                        }
                        .fontWeight(.semibold)
                        .disabled(supplement == nil || locked)
                    } else {
                        // No dose = took the prescribed dose; the moment is captured once, here, so
                        // a Retry never re-times it. For a day that has ended, when it was taken isn't known.
                        Button(submit.saving ? "Saving…" : "Taken as prescribed") {
                            let now = Date()
                            let lateDay = lateDoseDay(supplement, dueOn: dueOn, now: now)
                            logTaken(SupplementIntakeCreate(
                                taken_on: lateDay,
                                taken_at: lateDay == nil ? ISO8601DateFormatter().string(from: now) : nil,
                                reminder_time: answeredReminder(supplement, dueOn: dueOn, time: reminderTime, now: now)))
                        }
                            .fontWeight(.semibold)
                            .disabled(supplement == nil || locked)
                    }
                }
            }
        }
        .leaveFormPrompt($leaving, onLeave: onDismiss)
        .interactiveDismissDisabled(submit.saving || submit.snapshot != nil)
        .presentationDetents([.medium, .large])
        .loadTask(id: "\(familyId)|\(supplementId)|\(memberId ?? "")", into: $supplements) {
            try await repo.api.supplements(familyId, memberId: memberId, includeInactive: true)
        }
        // Prefill the dose field from the regimen once the supplement loads.
        .onChange(of: supplement?.id, initial: true) { _, _ in
            if let supplement, dose.isEmpty { dose = regimenDose(supplement) }
        }
    }
}

/// The clock time of the reminder a dose logged now answers; nil for a notice shown ahead of its day,
/// whose dose is filed today. TWIN: web SupplementReminderDialog.tsx `answers`, Android
/// NotificationsScreen.kt `answeredReminder`.
func answeredReminder(_ item: SupplementOut?, dueOn: String?, time: String?, now: Date) -> String? {
    guard let item, let dueOn, dueOn <= scheduleDayOf(item, isoDate(now, in: displayZone()), at: now) else { return nil }
    return time
}

/// The day a dose is filed on when its reminder's day has already ended on the schedule's own clock;
/// nil while that day lasts, when the server files it by the time taken.
/// TWIN: web SupplementReminderDialog.tsx, Android NotificationsScreen.kt `lateDoseDay`.
func lateDoseDay(_ item: SupplementOut?, dueOn: String?, now: Date) -> String? {
    guard let zone = item?.schedule?.tz, !zone.isEmpty, let dueOn, dueOn < todayIn(zone, now: now) else { return nil }
    return dueOn
}

/// The instant a typed "HH:MM" names in the ACCOUNT's zone, as Android stores it: today, or `lateDay`
/// when today's is over an hour away (a time minutes ahead is just now).
func takenAt(_ time: String, lateDay: String?, now: Date) -> String {
    let today = isoDate(now, in: displayZone())
    let at = isoAtLocal(today, time)
    guard let lateDay, let instant = ISO8601DateFormatter().date(from: at), instant > now.addingTimeInterval(3600) else { return at }
    return isoAtLocal(lateDay, time)
}

/// The regimen's dose + unit as a prefill string, e.g. "5 mg" (blank when unset).
private func regimenDose(_ s: SupplementOut) -> String {
    guard let d = s.dose else {
        if let unit = s.dose_unit, !unit.isEmpty { return unit }
        return ""
    }
    let isWhole = d.isFinite && d.rounded() == d && abs(d) < 1e15
    let n = isWhole ? String(Int64(d)) : String(d)
    let unit = (s.dose_unit?.isEmpty == false) ? " \(s.dose_unit!)" : ""
    return (n + unit).trimmingCharacters(in: .whitespaces)
}

/// "HH:MM" now, in the ACCOUNT's zone.
private func nowClock() -> String {
    var cal = Calendar(identifier: .gregorian)
    cal.timeZone = displayZone()
    let c = cal.dateComponents([.hour, .minute], from: Date())
    return String(format: "%02d:%02d", c.hour ?? 0, c.minute ?? 0)
}

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
