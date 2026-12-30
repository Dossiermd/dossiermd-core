import SwiftUI

// Port of android ui/AssistantScreen.kt — "Ask your records": a chat grounded ONLY in the
// user's own records/documents via local RAG. Conversations are persisted server-side
// (encrypted) so history syncs across devices, can be scoped to one family member, and cite
// their sources. Streams the answer token-by-token off `repo.assistantStream`. Kotlin names
// verbatim (ios/PORTING.md). Mirrors the web AssistantPage.

struct ChatTurn: Hashable {
    let role: String // "user" | "assistant"
    var content: String
    var citations: [AssistantCitation] = []
    var failed = false
}

/// Shown whenever no model writes the answers: a normal way to run, so never worded as a fault.
/// TWIN, like the three below: web `lib/assistantDisclosure.ts` ↔ Android `ui/AssistantScreen.kt`,
/// same names. Pinned by AssistantDisclosureTests.
let NO_AI_MODEL_NOTE = "Answers quote your records directly. No AI model is used."

/// The one line that says who writes the answers, or nil while that isn't known.
func answerSourceNote(_ status: AssistantStatus?) -> String? {
    guard let status else { return nil }
    if showsAiDisclosure(status) { return AI_ANSWER_DISCLOSURE }
    return status.configured && !status.reachable ? nil : NO_AI_MODEL_NOTE
}

/// Each one is answered well with and without a model (server app/rag/excerpts.py). An empty
/// conversation offers the first four.
let ASSISTANT_QUESTIONS = [
    "Summarise my recent lab results",
    "What medications am I taking?",
    "What allergies are on record?",
    "Which vaccinations are on record?",
    "Which results were outside their reference range?",
    "What conditions are on record?",
    "What are my latest measurements?",
    "Which supplements am I taking?",
    "How have I been sleeping?",
]

/// The next questions offered after an answer: the first three not asked yet.
func followUpQuestions(_ asked: [String]) -> [String] {
    Array(ASSISTANT_QUESTIONS.filter { !asked.contains($0) }.prefix(3))
}

/// The sources to list under an answer: not the ones it already shows as a heading. A document
/// stays, because its chip opens the file.
func sourcesToList(_ content: String, _ citations: [AssistantCitation]) -> [AssistantCitation] {
    citations.filter { $0.kind == "document" || !content.contains("**\($0.source)**") }
}

struct AssistantScreen: View {
    let repo: DossierMDRepository
    let session: Session
    var onOpenDocument: (String) -> Void = { _ in }
    var initialMemberId: String? = nil
    var initialAsk: String? = nil

    var body: some View {
        AssistantContent(repo: repo, session: session, onOpenDocument: onOpenDocument,
                         initialMemberId: initialMemberId, initialAsk: initialAsk)
            .id("\(ObjectIdentifier(repo)):\(session.me.id):\(session.activeFamilyId):\(session.role)")
    }
}

private final class AssistantOwnerLease {
    var active = true
}

private struct AssistantContent: View {
    let repo: DossierMDRepository
    let session: Session
    var onOpenDocument: (String) -> Void
    var initialMemberId: String?
    var initialAsk: String?

    @State private var turns: [ChatTurn] = []
    @State private var threads: [AssistantThreadSummary] = []
    @State private var members: [MemberDto] = []
    @State private var threadId: String? = nil
    @State private var scopeMember: String? = nil
    @State private var input = ""
    @State private var sending = false
    @State private var showHistory = false
    // Bumped on every streamed token / phase change so the scroll pins to the bottom (the
    // Compose `listState.animateScrollToItem` equivalent, which SwiftUI can't observe on
    // in-place mutation of the last bubble's text alone).
    @State private var streamTick = 0
    @State private var prefilled = false
    @State private var generation = 0
    @State private var ownerLease = AssistantOwnerLease()
    @State private var unavailable = false
    @State private var unavailableIds: Set<String> = []
    @State private var detailLoading = false
    // Which answer mode is live, for the AI disclosure. A failed read shows no line.
    @State private var aiStatus: AssistantStatus? = nil
    private var owner: String { "\(session.me.id):\(fid)" }

    private func current(_ requestedOwner: String, _ requestedGeneration: Int, _ requestedThread: String?) -> Bool {
        ownerLease.active && !Task.isCancelled &&
            assistantRequestIsCurrent(requestedOwner, owner, requestedGeneration, generation, requestedThread, threadId)
    }

    private var fid: String { session.activeFamilyId }
    // Viewers browse threads read-only; asking writes a thread.
    private var editable: Bool { canEdit(session) }

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            header
            MutedText(ASSISTANT_DISCLAIMER)
            if let note = answerSourceNote(aiStatus) {
                Text(note)
                    .font(.footnote)
                    .foregroundStyle(.primary)
                    .fixedSize(horizontal: false, vertical: true)
            }

            if showHistory {
                HistoryPanel(
                    threads: threads,
                    activeId: threadId,
                    onOpen: openThread,
                    onDelete: editable ? { id in
                        let requestedOwner = owner, requestedGeneration = generation, selected = threadId
                        Task { @MainActor in
                            do {
                                try await repo.api.deleteAssistantThread(fid, id)
                                guard current(requestedOwner, requestedGeneration, selected) else { return }
                                if id == threadId { newChat() }
                                await loadThreads()
                            } catch {
                                guard current(requestedOwner, requestedGeneration, selected) else { return }
                                if assistantConversationUnavailable(error) { clearUnavailable(id) }
                            }
                        }
                    } : nil
                )
            }

            if unavailable { MutedText(ASSISTANT_UNAVAILABLE_MESSAGE) }
            conversation

            if editable {
                composer
            } else {
                MutedText("\(VIEW_ONLY_MESSAGE) — you can read past conversations but not ask new questions.")
                    .padding(.top, 8)
            }
        }
        .padding(16)
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(Color.brandBackground)
        .task {
            ownerLease.active = true
            let requestedOwner = owner, requestedGeneration = generation, selected = threadId
            await loadThreads()
            guard current(requestedOwner, requestedGeneration, selected) else { return }
            do {
                let status = try await repo.api.assistantStatus(fid)
                guard current(requestedOwner, requestedGeneration, selected) else { return }
                aiStatus = status
            } catch { /* Optional: no disclosure line without a status. */ }
            guard current(requestedOwner, requestedGeneration, selected) else { return }
            do {
                let loaded = try await repo.api.members(fid)
                guard current(requestedOwner, requestedGeneration, selected) else { return }
                members = loaded
            } catch { /* Member scope is optional. */ }
        }
        .onDisappear {
            ownerLease.active = false
            generation += 1
        }
        // Deep-link prefill (from a person page): scope a fresh chat to a member + pre-fill the
        // question for the user to review and send (consumed once). TWIN: web/Android only
        // prefill here — the user taps Send — so we do NOT auto-send.
        .onAppear {
            guard !prefilled else { return }
            prefilled = true
            if let initialMemberId { scopeMember = initialMemberId }
            if let initialAsk { input = initialAsk }
        }
    }

    // MARK: header

    private var header: some View {
        HStack(alignment: .center) {
            Text("Assistant")
                .font(.system(.title2, design: .serif))
                .fontWeight(.bold)
            Spacer(minLength: 0)
            HStack(spacing: 4) {
                if !threads.isEmpty {
                    Button("History") { showHistory.toggle() }
                }
                Button("New") { newChat() }
                if !turns.isEmpty {
                    ShareButton(item: assistantShareText(turns, generative: showsAiDisclosure(aiStatus))) {
                        Text("Share")
                    }
                }
            }
            .font(.subheadline)
        }
    }

    // MARK: conversation

    private var conversation: some View {
        ScrollViewReader { proxy in
            ScrollView {
                LazyVStack(alignment: .leading, spacing: 10) {
                    if turns.isEmpty {
                        VStack(alignment: .leading, spacing: 8) {
                            // Member scope for a new conversation.
                            if threadId == nil && members.count > 1 {
                                MemberScopePicker(members: members, selectedId: scopeMember) { scopeMember = $0 }
                            }
                            if editable {
                                MutedText("Try asking:")
                                ForEach(Array(ASSISTANT_QUESTIONS.prefix(4)), id: \.self) { s in
                                    Button { send(s) } label: {
                                        Text(s).frame(maxWidth: .infinity)
                                    }
                                    .buttonStyle(.bordered)
                                }
                            }
                        }
                    }
                    // Skip the empty placeholder bubble; the indicator below covers the
                    // pre-first-token gap.
                    ForEach(Array(turns.enumerated()), id: \.offset) { _, turn in
                        if !(turn.role == "assistant" && turn.content.isEmpty && turn.citations.isEmpty) {
                            ChatBubble(turn: turn, onOpenDocument: onOpenDocument)
                        }
                    }
                    if awaitingFirstToken {
                        HStack(spacing: 8) {
                            ProgressView().controlSize(.small)
                            MutedText("Searching your records…")
                        }
                    }
                    // Contextual follow-ups after the latest answer.
                    if editable, !sending, let last = turns.last, last.role == "assistant", !last.content.isEmpty {
                        VStack(alignment: .leading, spacing: 6) {
                            ForEach(followUpQuestions(turns.filter { $0.role == "user" }.map(\.content)), id: \.self) { s in
                                Button { send(s) } label: {
                                    Text(s).font(.subheadline).frame(maxWidth: .infinity)
                                }
                                .buttonStyle(.bordered)
                            }
                        }
                    }
                    Color.clear.frame(height: 1).id("bottom")
                }
                .padding(.vertical, 12)
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onChange(of: turns.count) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
            .onChange(of: streamTick) { _, _ in proxy.scrollTo("bottom", anchor: .bottom) }
        }
    }

    private var awaitingFirstToken: Bool {
        sending && (turns.last.map { $0.role == "assistant" && $0.content.isEmpty } ?? false)
    }

    // MARK: composer

    private var composer: some View {
        HStack(alignment: .bottom, spacing: 8) {
            TextField("Ask about your records…", text: $input, axis: .vertical)
                .lineLimit(1...4)
                .padding(.horizontal, 12)
                .padding(.vertical, 10)
                .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                .overlay(RoundedRectangle(cornerRadius: 12).stroke(Color.brandBorder, lineWidth: 1))
            Button { send(input) } label: {
                Text("Send")
            }
            .buttonStyle(.brandProminent)
            .disabled(input.trimmingCharacters(in: .whitespaces).isEmpty || sending || detailLoading)
        }
        .padding(.top, 8)
    }

    // MARK: actions

    @MainActor
    private func loadThreads() async {
        let requestedOwner = owner, requestedGeneration = generation, selected = threadId
        do {
            let list = try await repo.api.assistantThreads(fid)
            guard current(requestedOwner, requestedGeneration, selected) else { return }
            threads = list.filter { !unavailableIds.contains($0.id) }
            if let selected {
                // This request starts after done; its omission is authoritative even for a new thread.
                if !threads.contains(where: { $0.id == selected }) { clearUnavailable(selected) }
            }
        } catch {
            guard current(requestedOwner, requestedGeneration, selected) else { return }
            if assistantConversationUnavailable(error) {
                clearUnavailable(threadId)
                threads = []
            }
        }
    }

    private func newChat() {
        generation += 1
        threadId = nil
        scopeMember = nil
        turns = []
        input = ""
        showHistory = false
        sending = false
        detailLoading = false
        unavailable = false
    }

    private func clearUnavailable(_ id: String?) {
        if let id {
            unavailableIds.insert(id)
            threads.removeAll { $0.id == id }
        }
        if id == threadId { newChat() }
        unavailable = true
    }

    private func openThread(_ id: String) {
        showHistory = false
        if id == threadId { return }
        generation += 1
        threadId = id
        turns = []
        sending = false
        unavailable = false
        detailLoading = true
        let requestedOwner = owner, requestedGeneration = generation
        Task { @MainActor in
            defer {
                if current(requestedOwner, requestedGeneration, id) { detailLoading = false }
            }
            do {
                let detail = try await repo.api.assistantThread(fid, id)
                guard current(requestedOwner, requestedGeneration, id) else { return }
                turns = detail.messages.map { ChatTurn(role: $0.role, content: $0.content, citations: $0.citations) }
                streamTick += 1
            } catch {
                guard current(requestedOwner, requestedGeneration, id) else { return }
                if assistantConversationUnavailable(error) { clearUnavailable(id) }
            }
        }
    }

    private func send(_ q: String) {
        let question = q.trimmingCharacters(in: .whitespaces)
        if question.isEmpty || sending || detailLoading || !editable { return }
        let history = turns.enumerated().filter { index, turn in
            !turn.failed && !(turn.role == "user" && turns.indices.contains(index + 1) && turns[index + 1].failed)
        }.map { AssistantMessage(role: $0.element.role, content: $0.element.content) }
        let selected = threadId, requestedOwner = owner, requestedGeneration = generation
        let request = AssistantChatRequest(question: question, history: history, thread_id: selected,
                                           member_id: selected == nil ? scopeMember : nil)
        turns.append(ChatTurn(role: "user", content: question))
        turns.append(ChatTurn(role: "assistant", content: ""))
        let idx = turns.count - 1
        input = ""
        sending = true
        unavailable = false
        Task { @MainActor in
            var doneThread: String? = nil
            var citations: [AssistantCitation] = []
            var doneSeen = false
            do {
                for try await event in repo.assistantStream(fid, request) {
                    guard current(requestedOwner, requestedGeneration, selected) else { return }
                    switch event.type {
                    case "token":
                        if turns.indices.contains(idx) { turns[idx].content += event.text ?? "" }
                        streamTick += 1
                    case "done":
                        doneSeen = true
                        doneThread = event.thread_id
                        citations = event.citations ?? []
                    case "error":
                        throw AssistantStreamError(message: event.message ?? "stream error", code: event.code)
                    default:
                        break
                    }
                }
                guard current(requestedOwner, requestedGeneration, selected) else { return }
                guard doneSeen, let doneThread, !doneThread.isEmpty else {
                    throw AssistantStreamError(message: "stream ended without a result", code: nil)
                }
                if selected == nil {
                    threadId = doneThread
                }
                if turns.indices.contains(idx) { turns[idx].citations = citations }
                sending = false
                streamTick += 1
                await loadThreads()
            } catch {
                guard current(requestedOwner, requestedGeneration, selected) else { return }
                if assistantConversationUnavailable(error) {
                    clearUnavailable(selected)
                    return
                }
                if turns.indices.contains(idx) {
                    turns[idx].content = "Something went wrong answering that. Please try again."
                    turns[idx].failed = true
                }
                sending = false
                streamTick += 1
            }
        }
    }
}

// TWIN: Android AssistantScreen.kt / web api.ts. Never classify errors by their message text.
let ASSISTANT_UNAVAILABLE_MESSAGE = "This conversation is no longer available. Start a new conversation."

/// Shown under the screen title and carried in the shared text. TWIN: Android `ASSISTANT_DISCLAIMER`.
let ASSISTANT_DISCLAIMER =
    "Answers come only from your records and cite their sources. Not medical advice."

/// The plain text the Share action sends: every turn, each answer's sources, then the
/// disclaimer, so a shared answer never reads as an unsourced claim. TWIN: Android
/// `assistantShareText`.
func assistantShareText(_ turns: [ChatTurn], generative: Bool = false) -> String {
    let body = turns.map { turn in
        (turn.role == "user" ? "You: " : "Assistant: ") + turn.content
            + sourcesToList(turn.content, turn.citations).map { "\nSource: \($0.source)" }.joined()
    }.joined(separator: "\n\n")
    let disclosure = generative ? "\n\(AI_ANSWER_DISCLOSURE)" : ""
    return "DossierMD assistant conversation\n\n\(body)\n\n\(ASSISTANT_DISCLAIMER)\(disclosure)"
}

/// The plain-words disclosure that a generative provider's answers are machine-written.
/// TWIN, byte-identical: web `lib/assistantDisclosure.ts` ↔ Android `ui/AssistantScreen.kt`
/// (`AI_ANSWER_DISCLOSURE` / `showsAiDisclosure`), pinned by AssistantPage.test.tsx ↔
/// AssistantDisclosureTest.kt.
let AI_ANSWER_DISCLOSURE =
    "Answers are written by an AI model and can be wrong. Check anything important against your records or with a clinician."

/// Only while a generative provider answers: never in extractive (excerpt-only) mode, never while
/// the AI service is unreachable (answers then fall back to excerpts), not before the status read.
func showsAiDisclosure(_ status: AssistantStatus?) -> Bool {
    guard let status else { return false }
    return status.reachable && !status.chat_provider.isEmpty && status.chat_provider != "extractive"
}
struct AssistantStreamError: Error {
    let message: String
    let code: String?
}

func assistantConversationUnavailable(_ error: Error) -> Bool {
    if let stream = error as? AssistantStreamError { return stream.code == "conversation_unavailable" }
    guard let api = error as? ApiError else { return false }
    if api.status == 404 { return true }
    guard case .http(let status, let body, _, _, _) = api.httpError, status == 409,
          let data = body.data(using: .utf8),
          let json = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
          let detail = json["detail"] as? [String: Any] else { return false }
    return detail["code"] as? String == "conversation_history_unavailable"
}

func assistantRequestIsCurrent(_ requestedOwner: String, _ owner: String, _ requestedGeneration: Int,
                               _ generation: Int, _ selected: String?, _ currentThread: String?) -> Bool {
    requestedOwner == owner && requestedGeneration == generation && selected == currentThread
}

// MARK: - History panel

private struct HistoryPanel: View {
    let threads: [AssistantThreadSummary]
    let activeId: String?
    let onOpen: (String) -> Void
    let onDelete: ((String) -> Void)?

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            ForEach(threads) { t in
                HStack(spacing: 8) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(t.title.isEmpty ? "New conversation" : t.title)
                            .font(.subheadline)
                            .fontWeight(.medium)
                            .lineLimit(1)
                        let sub = [t.member_name, "\(t.message_count) messages"]
                            .compactMap { $0 }
                            .joined(separator: " · ")
                        MutedText(sub)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .contentShape(Rectangle())
                    .onTapGesture { onOpen(t.id) }
                    if let onDelete {
                        Button {
                            onDelete(t.id)
                        } label: {
                            Image(systemName: "trash")
                                .font(.system(size: 15))
                        }
                        .buttonStyle(.plain)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityLabel("Delete conversation")
                    }
                }
                .padding(10)
                .background(
                    RoundedRectangle(cornerRadius: 12)
                        .fill(t.id == activeId ? Color.brandAccent.opacity(0.4) : Color.brandMuted)
                )
            }
        }
        .padding(.top, 8)
    }
}

// MARK: - Member scope picker

private struct MemberScopePicker: View {
    let members: [MemberDto]
    let selectedId: String?
    let onSelect: (String?) -> Void

    var body: some View {
        let label = members.first { $0.id == selectedId }?.display_name ?? "Everyone in the family"
        Menu {
            Button("Everyone in the family") { onSelect(nil) }
            ForEach(members) { m in
                Button(m.display_name) { onSelect(m.id) }
            }
        } label: {
            HStack(spacing: 4) {
                Text("Ask about: \(label)").font(.subheadline)
                Image(systemName: "chevron.down").font(.caption2)
            }
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .overlay(RoundedRectangle(cornerRadius: 8).stroke(Color.brandBorder, lineWidth: 1))
        }
        .accessibilityLabel("Ask about \(label)")
    }
}

// MARK: - Chat bubble

private struct ChatBubble: View {
    let turn: ChatTurn
    var onOpenDocument: (String) -> Void = { _ in }

    var body: some View {
        let isUser = turn.role == "user"
        VStack(alignment: isUser ? .trailing : .leading, spacing: 4) {
            // Assistant answers are markdown; render light formatting. User text stays plain.
            Text(isUser ? AttributedString(turn.content) : assistantMarkdown(turn.content))
                .font(.subheadline)
                .foregroundStyle(isUser ? Color.brandPrimaryFg : Color.brandForeground)
                .padding(12)
                .background(
                    RoundedRectangle(cornerRadius: 14)
                        .fill(isUser ? Color.brandPrimary : Color.brandMuted)
                )
                .frame(maxWidth: 320, alignment: isUser ? .trailing : .leading)
            // Source chips: a document opens straight in the standard viewer; other kinds are labels.
            ForEach(Array(sourcesToList(turn.content, turn.citations).enumerated()), id: \.offset) { _, c in
                if c.kind == "document" {
                    Button {
                        onOpenDocument(c.source_id)
                    } label: {
                        HStack(spacing: 4) {
                            Image(systemName: "doc.text").font(.system(size: 13)).accessibilityHidden(true)
                            Text(c.source).font(.footnote)
                        }
                        .padding(.horizontal, 10)
                        .padding(.vertical, 5)
                        .overlay(Capsule().stroke(Color.brandBorder, lineWidth: 1))
                    }
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandForeground)
                    .accessibilityLabel("Open source document \(c.source)")
                } else {
                    MutedText("• \(c.source)")
                }
            }
        }
        .frame(maxWidth: .infinity, alignment: isUser ? .trailing : .leading)
    }
}

// Minimal markdown -> styled text for chat answers: bold (**), headings (#), and dash/star
// bullets. Destinations stay literal and inert. ↔ Android AssistantScreen.kt assistantMarkdown
// ↔ web/src/components/Markdown.tsx (web also suppresses hidden destinations and images).
func assistantMarkdown(_ src: String) -> AttributedString {
    var out = AttributedString("")
    let lines = src.components(separatedBy: "\n")
    for (i, raw) in lines.enumerated() {
        var line = raw
        var bold = false
        if let h = line.range(of: "^#{1,6}\\s+", options: .regularExpression) {
            line.removeSubrange(h)
            bold = true
        }
        if let b = line.range(of: "^\\s*[-*]\\s+", options: .regularExpression) {
            line.removeSubrange(b)
            line = "•  " + line
        }
        var seg = appendInline(line)
        if bold { seg.font = .body.weight(.bold) }
        out += seg
        if i < lines.count - 1 { out += AttributedString("\n") }
    }
    return out
}

/// Build an AttributedString from `text`, rendering `**bold**` spans inline.
private func appendInline(_ text: String) -> AttributedString {
    var result = AttributedString("")
    let ns = text as NSString
    let re = try? NSRegularExpression(pattern: "\\*\\*(.+?)\\*\\*")
    var last = 0
    re?.enumerateMatches(in: text, range: NSRange(location: 0, length: ns.length)) { match, _, _ in
        guard let match else { return }
        let full = match.range
        let inner = match.range(at: 1)
        if full.location > last {
            result += AttributedString(ns.substring(with: NSRange(location: last, length: full.location - last)))
        }
        var strong = AttributedString(ns.substring(with: inner))
        strong.font = .body.weight(.bold)
        result += strong
        last = full.location + full.length
    }
    if last < ns.length {
        result += AttributedString(ns.substring(from: last))
    }
    return result
}
