import SwiftUI

// Port of android ui/SupportScreen.kt — SupportScreen (ticket list) + SupportTicketScreen
// (thread + composer) + the support status/category twin helpers. Kotlin names verbatim
// (ios/PORTING.md). `SupportRefresh` itself lives in App/AppSignals.swift (the Android
// object → @MainActor singleton mapping); this file only observes it.

// Twin: the web support page's STATUS_META — keep labels in sync (TwinLogicTests).
func supportStatusLabel(_ status: String) -> String {
    switch status {
    case "open": return "Waiting for support"
    case "pending": return "Awaiting your reply"
    case "resolved": return "Resolved"
    case "closed": return "Closed"
    default: return status // unknown: raw status string, matching the web fallback
    }
}

// Twin: the web support page's STATUS_META — keep tones in sync (ochre marks the
// one state where the USER must act: an operator replied, waiting on them).
func supportStatusTone(_ status: String) -> Tone {
    switch status {
    case "open": return .STEEL
    case "pending": return .OCHRE
    case "resolved": return .SAGE
    default: return .MUTED // closed / unknown
    }
}

// Twin: the web support page's CATEGORIES — keep labels in sync.
private let SUPPORT_CATEGORIES: [(String, String)] = [
    ("question", "Question"),
    ("bug", "Bug report"),
    ("account", "Account & sign-in"),
    ("data", "My data"),
    ("billing", "Billing"),
    ("other", "Other"),
]

// Twin: the web support page's categoryLabel/CATEGORIES — keep labels in sync.
func supportCategoryLabel(_ category: String) -> String {
    SUPPORT_CATEGORIES.first { $0.0 == category }?.1 ?? category
}

// Tickets go to the operator console (like FeedbackDialog) — NOT into the encrypted record.
private let SUPPORT_PRIVACY_NOTE =
    "Support messages go to the app operators and are not part of your encrypted medical " +
    "record — please don't include detailed personal health information."

/// Reply/close errors: a 409 (ticket closed) carries a useful server detail — surface it;
/// everything else goes through the shared [friendlyWriteError] mapper.
private func supportWriteError(_ e: Error, _ fallback: String) -> String {
    if let api = e as? ApiError, api.status == 409, let detail = api.detail {
        return detail
    }
    return friendlyWriteError(e, fallback)
}

/**
 * Support tickets — the user's conversations with the app operators (account-level, so it is
 * NOT gated on the family role: viewers may file tickets too; only the read-only demo login
 * hides the write affordances). Mirrors the web SupportPage.
 */
struct SupportScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let onOpenTicket: (String) -> Void

    @State private var refresh = 0
    @State private var newOpen = false
    @State private var tickets: LoadState<[SupportTicketOut]> = .loading
    @ObservedObject private var supportRefresh = SupportRefresh.shared

    var body: some View {
        let canWrite = !session.me.is_demo
        LazyScreenColumn("Support") {
            MutedText(
                "Questions, bug reports, and account help — a direct line to the people who " +
                "run this service."
            )
            if canWrite {
                Button {
                    newOpen = true
                } label: {
                    Text("New ticket").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
            }
            switch tickets {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("your tickets") { refresh += 1 }
            case .loaded(let list):
                if list.isEmpty {
                    EmptyState(
                        icon: "person.wave.2",
                        title: "No tickets yet",
                        description: "Need a hand? Open a ticket and the operators will reply here."
                    )
                } else {
                    ForEach(list) { t in
                        SupportTicketRow(t: t, onClick: { onOpenTicket(t.id) })
                    }
                }
            }
        }
        .loadTask(id: "\(refresh)|\(supportRefresh.version)", into: $tickets) {
            try await repo.api.supportTickets()
        }
        .sheet(isPresented: $newOpen) {
            NewTicketDialog(
                repo: repo,
                onDismiss: { newOpen = false },
                onCreated: { id in
                    newOpen = false
                    refresh += 1
                    onOpenTicket(id)
                }
            )
        }
    }
}

private struct SupportTicketRow: View {
    let t: SupportTicketOut
    let onClick: () -> Void

    var body: some View {
        let count = t.message_count
        RowItem(
            title: t.subject,
            // Mirrors the web row's "«category» · «date»" composition.
            subtitle: supportCategoryLabel(t.category) + " · " + fmtDate(t.last_message_at) + " · " +
                (count == 1 ? "1 message" : "\(count) messages"),
            onClick: onClick,
            trailing: {
                HStack(spacing: 6) {
                    if t.unread {
                        Circle()
                            // Clay marks the unread signal — twin of the web Dot/nav badge.
                            .fill(toneColor(.CLAY))
                            .frame(width: 8, height: 8)
                            .accessibilityLabel("Unread reply")
                    }
                    Pill(text: supportStatusLabel(t.status), tone: supportStatusTone(t.status))
                }
        })
    }
}

private struct NewTicketDialog: View {
    let repo: DossierMDRepository
    let onDismiss: () -> Void
    let onCreated: (String) -> Void

    @State private var subject = ""
    @State private var category = "question"
    @State private var message = ""
    @State private var busy = false
    @State private var error: String?

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 10) {
                HStack {
                    Text("New support ticket").font(.headline)
                    Spacer(minLength: 0)
                    Button("Cancel", action: onDismiss)
                        .disabled(busy)
                }
                Field("Subject", text: $subject)
                MutedText("Category")
                ChipRow(options: SUPPORT_CATEGORIES, selected: category) { category = $0 }
                MultilineField("How can we help?", text: $message)
                MutedText(SUPPORT_PRIVACY_NOTE)
                if let error {
                    Text(error)
                        .font(.footnote)
                        .foregroundStyle(Color.brandDestructive)
                }
                Button {
                    send()
                } label: {
                    Text(busy ? "Sending…" : "Send").frame(maxWidth: .infinity)
                }
                .buttonStyle(.borderedProminent)
                .disabled(subject.trimmingCharacters(in: .whitespaces).isEmpty ||
                    message.trimmingCharacters(in: .whitespaces).isEmpty || busy)
            }
            .padding(16)
        }
        .presentationDetents([.medium, .large])
    }

    private func send() {
        busy = true
        error = nil
        Task {
            do {
                let ticket = try await repo.api.createSupportTicket(
                    SupportTicketCreate(
                        subject: subject.trimmingCharacters(in: .whitespaces),
                        category: category,
                        message: message.trimmingCharacters(in: .whitespaces)
                    )
                )
                busy = false
                onCreated(ticket.id)
            } catch {
                busy = false
                self.error = supportWriteError(error, "Couldn't send — please try again.")
            }
        }
    }
}

/// One ticket's thread + composer. Opening it clears the unread flag server-side.
struct SupportTicketScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let ticketId: String

    @State private var refresh = 0
    @State private var detailState: LoadState<SupportTicketDetailOut> = .loading
    @State private var reply = ""
    @State private var sending = false
    @State private var error: String?
    @State private var confirmClose = false
    // Opening the ticket cleared its unread flag server-side — nudge the list to refetch so
    // the dot is gone on return. Guarded: the bump re-keys our own load, so fire only once.
    @State private var bumped = false
    @ObservedObject private var supportRefresh = SupportRefresh.shared

    var body: some View {
        let canWrite = !session.me.is_demo
        let d = detailState.value
        ScreenColumn(d?.subject ?? "Support ticket", eyebrow: "Support") {
            switch detailState {
            case .loading:
                ProgressView().controlSize(.small)
            case .failed:
                SectionReadError("this ticket") { refresh += 1 }
            case .loaded(let d):
                // Twin: Android SupportTicketScreen gives metadata its own full-width row.
                VStack(alignment: .leading, spacing: 8) {
                    Pill(text: supportStatusLabel(d.status), tone: supportStatusTone(d.status))
                    MutedText("\(supportCategoryLabel(d.category)) · Opened \(fmtDate(d.created_at))")
                        .fixedSize(horizontal: false, vertical: true)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                SectionCard("Conversation") {
                    // Oldest-first; internal operator notes never render (defence-in-depth —
                    // the patient endpoint already filters them).
                    let thread = d.messages.filter { !$0.internal }.sorted { $0.created_at < $1.created_at }
                    if thread.isEmpty {
                        MutedText("No messages yet.")
                    } else {
                        ForEach(thread) { m in
                            SupportMessageBubble(m: m)
                        }
                    }
                }
                if d.status == "closed" {
                    // A failed reply's error stays visible even after the refetch swapped the
                    // composer for this notice (e.g. the ticket was closed under us — 409).
                    if let error {
                        Text(error)
                            .font(.footnote)
                            .foregroundStyle(Color.brandDestructive)
                    }
                    MutedText("This ticket is closed — open a new one if you need more help.")
                } else if canWrite {
                    SectionCard("Reply") {
                        if d.status == "pending" {
                            MutedText("Replying reopens this ticket.")
                        }
                        MultilineField("Your reply", text: $reply)
                        MutedText(SUPPORT_PRIVACY_NOTE)
                        if let error {
                            Text(error)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                        Button {
                            sendReply()
                        } label: {
                            Text(sending ? "Sending…" : "Send").frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.borderedProminent)
                        .disabled(reply.trimmingCharacters(in: .whitespaces).isEmpty || sending)
                    }
                    Button {
                        confirmClose = true
                    } label: {
                        Text("Close ticket").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
        .loadTask(id: "\(ticketId)|\(refresh)|\(supportRefresh.version)", into: $detailState) {
            try await repo.api.supportTicket(ticketId)
        }
        .onChange(of: detailState.value?.id) { _, loadedId in
            if loadedId != nil && !bumped {
                bumped = true
                SupportRefresh.shared.bump()
            }
        }
        .confirmDialog(
            "Close this ticket?",
            isPresented: $confirmClose,
            message: "You can still read it, but replying will be disabled. " +
                "Open a new ticket if you need more help.",
            confirmLabel: "Close ticket",
            isDestructive: false
        ) {
            Task {
                do {
                    _ = try await repo.api.closeSupportTicket(ticketId)
                } catch {
                    self.error = supportWriteError(error, "Couldn't close — please try again.")
                }
                refresh += 1
                SupportRefresh.shared.bump()
            }
        }
    }

    private func sendReply() {
        sending = true
        error = nil
        Task {
            do {
                _ = try await repo.api.replySupportTicket(
                    ticketId,
                    SupportMessageCreate(body: reply.trimmingCharacters(in: .whitespaces))
                )
                sending = false
                reply = ""
                refresh += 1
                SupportRefresh.shared.bump() // list status/last-activity changed
            } catch {
                sending = false
                self.error = supportWriteError(error, "Couldn't send — please try again.")
                // The ticket may have been closed under us (409) — refetch so the composer
                // swaps for the closed notice. The typed text stays in `reply`.
                refresh += 1
            }
        }
    }
}

private struct SupportMessageBubble: View {
    let m: SupportMessageOut

    var body: some View {
        let fromSupport = m.author_type == "admin"
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                // The individual operator is DELIBERATELY never named/emailed to the requester —
                // always the generic "Support team" (the backend never sends operator identity).
                Text(fromSupport ? "Support team" : "You")
                    .font(.footnote)
                    .fontWeight(.semibold)
                Spacer(minLength: 0)
                Text(fmtDateTime(m.created_at))
                    .font(.caption2)
                    .foregroundStyle(Color.brandMutedFg)
            }
            Text(m.body)
                .font(.subheadline)
        }
        .padding(10)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(fromSupport ? toneTint(.TEAL) : Color.brandMuted.opacity(0.5))
        )
    }
}
