import SwiftUI

// Port of android ui/NotificationsScreen.kt — keep in lockstep (see ios/PORTING.md).

/// Notification centre — all kinds (reminders, readings-due, family-health alerts,
/// connection/link requests, support replies). Tapping a row marks it read (if unread) and
/// jumps to the relevant page: family-history alerts → Family history, link requests →
/// Connections, dose reminders → the sheet that logs the dose, sleep reminders
/// → Sleep, support replies → the ticket thread, event/reading reminders → the person (or
/// Calendar).
struct NotificationsScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onChanged: () -> Void
    let onNavigate: (String) -> Void

    @StateObject private var actions = ActionWrites()
    @ObservedObject private var suppRefresh = SupplementsRefresh.shared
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

    private func snooze(_ n: NotificationOut) {
        guard currentReady else { return }
        let fid = session.activeFamilyId
        actions.run("snooze|\(n.id)", "Could not snooze this notification. Try again.") {
            try await repo.api.snoozeNotification(fid, n.id, minutes: 60)
        } onLanded: { _ = Reminders.snoozed(repo, n) } onDone: { refresh += 1; onChanged() }
    }

    var body: some View {
        let fid = session.activeFamilyId

        NotificationsOffScreen {
        ScreenColumn("Notifications") {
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
                                // Two doses of one day are two rows (twins: web bell, Android notificationSubtitle).
                                n.scheduled_time.map { fmtTime($0) },
                                n.read ? nil : "• unread",
                            ].compactMap { $0 }.joined(separator: " · ")
                        }()
                        let open = {
                            // A dose reminder opens the sheet that logs the dose; it leaves the list
                            // once the dose is logged. Logging is a write, so read-only viewers
                            // just mark-read + navigate like any reminder.
                            if isDoseReminder(n), canEdit(session), let memberId = n.member_id {
                                PendingDose.shared.target = DueDoseTarget(familyId: fid, memberId: memberId)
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
        .retainedLoadTask(identity: readIdentity, id: "\(refresh)|\(suppRefresh.version)", into: $notesRead) { try await repo.api.notifications(fid) }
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

private extension String {
    /// Kotlin `replaceFirstChar { it.uppercase() }`.
    func replaceFirstCharUppercase() -> String {
        isEmpty ? self : prefix(1).uppercased() + dropFirst()
    }
}
