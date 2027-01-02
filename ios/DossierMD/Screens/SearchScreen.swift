import SwiftUI

// Port of android ui/SearchScreen.kt. `SearchJumpTarget` is defined in App/Navigation.swift
// (derived from the nav groups — one source of truth); this file only renders it.

/**
 * Global "search or jump to" — the mobile equivalent of the web ⌘K command palette
 * (web/src/components/GlobalSearch.tsx): debounced search across people, documents, records
 * (decrypted titles) and lab panels, **plus** a "Go to" navigation list and "Quick actions"
 * (which reuse the quick-add mechanism, so the add form auto-opens on the target screen).
 */
struct SearchScreen: View {
    let repo: DossierMDRepository
    let session: Session
    let selfId: String?
    /// Who a quick entry is for: never someone shared from another family. Without anybody none is offered.
    var addFor: String? = nil
    let gotoTargets: [SearchJumpTarget]
    let onOpenPerson: (String) -> Void
    let onOpen: (SearchHit) -> Void
    let onJump: (String) -> Void
    let onQuickAdd: (_ route: String, _ key: String) -> Void

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var boundary = 0

    var body: some View {
        SearchContent(repo: repo, session: session, selfId: selfId, addFor: addFor, gotoTargets: gotoTargets,
                      onOpenPerson: onOpenPerson, onOpen: onOpen, onJump: onJump, onQuickAdd: onQuickAdd)
            .id("\(session.me.id)|\(session.activeFamilyId)|\(selfId ?? "")|\(activePerson.memberId ?? "")|\(repo.tokens.formEpoch())|\(boundary)")
            .onReceive(NotificationCenter.default.publisher(for: TokenStore.formBoundaryChanged, object: repo.tokens).receive(on: DispatchQueue.main)) { _ in
                boundary += 1
            }
    }
}

private struct SearchContent: View {
    @ObservedObject private var offline = OfflineState.shared
    let repo: DossierMDRepository
    let session: Session
    let selfId: String?
    /// Who a quick entry is for: never someone shared from another family. Without anybody none is offered.
    var addFor: String? = nil
    let gotoTargets: [SearchJumpTarget]
    let onOpenPerson: (String) -> Void
    let onOpen: (SearchHit) -> Void
    let onJump: (String) -> Void
    let onQuickAdd: (_ route: String, _ key: String) -> Void

    @State private var live = true
    @State private var selectionTask: Task<Void, Never>?
    @State private var selecting = false
    @State private var selectionError: String?
    @State private var retryHit: SearchHit?
    // Twin: Android currentSession. Pending lookups must read refreshed policy, not a captured View.
    @State private var currentFlags: [String: Bool] = [:]
    @State private var query = ""
    @State private var search = SearchRead()
    // Bumped by Retry: re-runs the search for the same query.
    @State private var retry = 0
    @State private var doseOpen = false
    /// The dose sheet's "Add a new …" pick, issued once that sheet has dismissed.
    @State private var addAfterDose: (route: String, kind: String)? = nil

    var body: some View {
        let fid = session.activeFamilyId
        let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
        let ql = q.lowercased()

        // Quick actions — create flows reuse the quick-add mechanism (the dialog auto-opens on
        // the target screen via PendingAdd); the rest just navigate. Mirrors the web palette's
        // actions. A reading is for the header's active person, not always the signed-in user
        // — like "Log a dose" below and the ＋ sheet. Twin: android SearchScreen.
        let subject = addFor
        let quickActions: [QuickActionItem] = [
            QuickActionItem(
                label: "Log a reading", icon: "waveform.path.ecg", tone: .TEAL,
                route: subject.map { "measurements/\($0)" } ?? "measurements", addKey: "measurement", flag: nil
            ),
            // Opens the tracked-dose sheet in place (see the row action); no route.
            QuickActionItem(
                label: "Log a dose", icon: "pills", tone: .CLAY,
                route: "", addKey: "dose", flag: nil
            ),
            QuickActionItem(
                label: "Upload a document", icon: "square.and.arrow.up", tone: .STEEL,
                route: "documents", addKey: "document", flag: "documents"
            ),
            QuickActionItem(
                label: "Ask the assistant", icon: "bubble.left.and.bubble.right", tone: .TEAL,
                route: "assistant", addKey: nil, flag: "assistant"
            ),
            QuickActionItem(
                label: "Measurement data table", icon: "tablecells", tone: .SAGE,
                route: "measurement-data", addKey: nil, flag: "measurements"
            ),
        ]

        ScreenColumn("Search") {
            Field("Search or jump to…", text: $query)

            // Results — only while actively searching (2+ chars).
            if q.count >= 2 {
                let hits = search.hits.filter { hit in
                    guard hit.kind == "supplement" else { return true }
                    switch hit.regimen_kind {
                    case "medication": return operatorFlagValue(session.featureFlags, "medications")
                    case "supplement": return operatorFlagValue(session.featureFlags, "supplements")
                    default: return true
                    }
                }
                switch search.phase == .results && hits.isEmpty ? .noMatches : search.phase {
                case .loading:
                    ProgressView()
                        .controlSize(.small)
                case .failed:
                    // Not "No matches.": that told someone offline their record held nothing.
                    // Twin: Android SearchScreen's error branch.
                    PollReadError(message: "Search couldn't load. Your query is still here.", checking: false, onRetry: { retry += 1 })
                case .noMatches:
                    if !search.truncated { MutedText("No matches.") }
                case .results:
                    SectionLabel("\(hits.count) result\(hits.count == 1 ? "" : "s")")
                    SectionCard {
                        ForEach(Array(hits.enumerated()), id: \.element.id) { i, h in
                            SearchResultRow(
                                repo: repo,
                                familyId: fid,
                                hit: h,
                                onClick: { openHit(h) }
                            )
                            if i != hits.count - 1 { Divider().overlay(Color.brandBorder) }
                        }
                    }
                }
                // Twins: web GlobalSearch.tsx / Android SearchScreen.kt. A scan cap can leave zero hits.
                if !search.loading && !search.failed && search.truncated {
                    MutedText("Some results are not shown. Refine your search.")
                }
            }

            if selecting { MutedText("Opening item…") }
            if let selectionError {
                if let retryHit {
                    PollReadError(message: selectionError, checking: false, onRetry: { openHit(retryHit) })
                } else { MutedText(selectionError) }
            }
            MutedText("Search includes document text and records available for processing. Your own private medications and supplements are included while this app is unlocked. Other private entries are excluded.")

            // Go to — the real nav (flag-filtered), narrowed by the query.
            let gotos = gotoTargets
                .filter { $0.flag == nil || session.flag($0.flag!) }
                .filter { ql.isEmpty || $0.label.lowercased().contains(ql) || $0.parentLabel?.lowercased().contains(ql) == true || navAliasMatches($0.route, ql) }
            if !gotos.isEmpty {
                SectionLabel("Go to")
                SectionCard {
                    ForEach(Array(gotos.enumerated()), id: \.element) { i, t in
                        PaletteRow(icon: t.icon, tone: .MUTED, title: t.label, subtitle: t.parentLabel) { leave(); onJump(t.route) }
                        if i != gotos.count - 1 { Divider().overlay(Color.brandBorder) }
                    }
                }
            }

            // Quick actions. Create flows (addKey set) are hidden for read-only viewers.
            let qas = quickActions
                .filter { $0.flag == nil || session.flag($0.flag!) }
                .filter { $0.addKey == nil || (canEdit(session) && addFor != nil) }
                .filter { ql.isEmpty || $0.label.lowercased().contains(ql) }
            if !qas.isEmpty {
                SectionLabel("Quick actions")
                SectionCard {
                    ForEach(Array(qas.enumerated()), id: \.element.label) { i, a in
                        PaletteRow(icon: a.icon, tone: a.tone, title: a.label) {
                            if a.addKey == "dose" {
                                // The same tracked-dose sheet as the ＋ quick add (web: the
                                // palette runs the same "dose" action).
                                doseOpen = true
                            } else if let addKey = a.addKey {
                                leave(); onQuickAdd(a.route, addKey)
                            } else {
                                leave(); onJump(a.route)
                            }
                        }
                        if i != qas.count - 1 { Divider().overlay(Color.brandBorder) }
                    }
                }
            }
        }
        // Twins: web GlobalSearch.tsx / Android SearchScreen.kt. Debounce raw edits, including
        // whitespace and edit-back, even when the trimmed query stays the same.
        .task(id: SearchPass(run: run, recovery: offline.recoveryVersion)) {
            let request = run
            let q = query.trimmingCharacters(in: .whitespacesAndNewlines)
            if q.count < 2 {
                search.clear()
                return
            }
            search.clear() // a sweep can run with hits still listed
            search.begin()
            do {
                try await Task.sleep(nanoseconds: 250_000_000)
            } catch {
                return
            }
            // Bounded like every screen read: on a link that trickles bytes URLSession's inactivity
            // timer never fires, and the error + Retry above was unreachable until the session's
            // 10-minute resource cap. A new keystroke cancels this run, which settles as `.cancelled` and
            // changes nothing (URLSession reports it as an error, which read as "No matches.").
            let outcome = await boundedRead { [repo] in try await repo.rawApi.search(fid, q: q, includeOwnPrivateRegimen: true) }
            guard live, !Task.isCancelled, run == request,
                  repo.tokens.formEpoch() == request.generation else { return }
            search.settle(outcome)
        }
        .onChange(of: query) { _, _ in
            selectionTask?.cancel(); selectionTask = nil
            selecting = false; selectionError = nil; retryHit = nil
            search.clear()
        }
        .onChange(of: session.featureFlags, initial: true) { _, flags in currentFlags = flags }
        .onAppear { live = true }
        .onDisappear {
            live = false; selectionTask?.cancel(); selectionTask = nil
            search.clear(); query = ""; retryHit = nil; selectionError = nil
        }
        // "Add a new …" runs once this sheet has finished going away: an add dialog presented
        // while it is still dismissing is dropped, so the form never opened (and never could
        // while that page's `addOpen` stayed stuck on).
        .sheet(isPresented: $doseOpen, onDismiss: {
            guard let add = addAfterDose else { return }
            addAfterDose = nil
            leave(); onQuickAdd(add.route, add.kind)
        }) {
            QuickDoseSheet(
                repo: repo,
                session: session,
                // The header's active person (MainShell keeps it valid for this family).
                defaultMemberId: addFor,
                onDismiss: { doseOpen = false },
                onAddNew: { kind, memberId in
                    // That page opens with its add dialog (PendingAdd, consumed by SupplementsScreen).
                    addAfterDose = (
                        route: memberScopedRoute(
                            kind == "medication" ? Dest.Medications.route : Dest.Supplements.route,
                            memberId: memberId
                        ),
                        kind: kind
                    )
                    doseOpen = false
                }
            )
        }
    }
    private func leave() {
        live = false; selectionTask?.cancel(); selectionTask = nil
        search.clear(); query = ""; retryHit = nil; selectionError = nil; selecting = false
    }

    private var run: SearchRun {
        SearchRun(userId: session.me.id, familyId: session.activeFamilyId,
                  selfId: selfId, personId: ActivePerson.shared.memberId,
                  generation: repo.tokens.formEpoch(), query: query, retry: retry)
    }

    @MainActor private func openHit(_ hit: SearchHit) {
        guard live, !selecting else { return }
        selectionError = nil; retryHit = nil
        if hit.kind != "supplement" {
            leave()
            switch hit.kind {
            case "document", "collection", "lab_panel", "care_provider", "event": onOpen(hit)
            default: if let member = hit.member_id { onOpenPerson(member) }
            }
            return
        }
        guard let memberId = hit.member_id else { selectionError = "This item is no longer available."; return }
        if ["medication", "supplement"].contains(hit.regimen_kind ?? "") { openResolved(hit); return }
        let request = run
        selecting = true
        selectionTask = Task { @MainActor in
            let outcome = await boundedRead { [repo] in
                try await repo.rawApi.supplements(request.familyId, memberId: memberId, includeInactive: true)
            }
            guard live, !Task.isCancelled, run == request,
                  repo.tokens.formEpoch() == request.generation else { return }
            selecting = false
            switch outcome {
            case .cancelled: break
            case .failed:
                selectionError = "Couldn't open this item. Try again."; retryHit = hit
            case .loaded(let rows):
                guard let item = rows.first(where: { $0.id == hit.id && $0.member_id == memberId }),
                      ["medication", "supplement"].contains(item.kind) else {
                    selectionError = "This item is no longer available."; return
                }
                var resolved = hit
                resolved.regimen_kind = item.kind
                openResolved(resolved)
            }
        }
    }

    @MainActor private func openResolved(_ hit: SearchHit) {
        let flag = hit.regimen_kind == "medication" ? "medications" : "supplements"
        guard operatorFlagValue(currentFlags, flag) else {
            selectionError = "This item is currently unavailable."; return
        }
        leave()
        onOpen(hit)
    }

}

/// One run of the debounced search: a new query, or Retry on the same one.
struct SearchRun: Equatable {
    let userId: String
    let familyId: String
    let selfId: String?
    let personId: String?
    let generation: Int
    let query: String
    let retry: Int
}

/// The run, and the recovery sweep it answers: hits found before a key or the connection came back
/// are looked for again.
private struct SearchPass: Equatable {
    let run: SearchRun
    let recovery: Int
}

private struct QuickActionItem {
    let label: String
    /// SF Symbol name.
    let icon: String
    let tone: Tone
    let route: String
    /// Quick-add key (auto-opens the add form on the target screen); nil = plain navigation.
    let addKey: String?
    let flag: String?
}

/// A "Go to" / quick-action row: tone icon tile + label + chevron.
private struct PaletteRow: View {
    let icon: String
    let tone: Tone
    let title: String
    var subtitle: String? = nil
    let onClick: () -> Void

    var body: some View {
        Button(action: onClick) {
            HStack(spacing: 12) {
                ZStack {
                    RoundedRectangle(cornerRadius: 10)
                        .fill(toneTint(tone))
                        .frame(width: 36, height: 36)
                    Image(systemName: icon)
                        .font(.system(size: 15))
                        .foregroundStyle(toneColor(tone))
                }
                .accessibilityHidden(true)
                VStack(alignment: .leading, spacing: 2) {
                    Text(title)
                        .font(.subheadline)
                        .fontWeight(.medium)
                        .foregroundStyle(Color.brandForeground)
                    if let subtitle { MutedText(subtitle) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Image(systemName: "chevron.right")
                    .font(.caption)
                    .foregroundStyle(Color.brandMutedFg)
                    .accessibilityHidden(true)
            }
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

/// One search result: a tone icon tile (or the person's avatar) + title + category, with a
/// "Person" tag for people and a chevron for everything else.
struct SearchResultRow: View {
    let repo: DossierMDRepository
    let familyId: String
    let hit: SearchHit
    let onClick: () -> Void

    var body: some View {
        let (tone, icon) = searchKindStyle(hit.kind)
        Button(action: onClick) {
            HStack(spacing: 12) {
                if hit.kind == "member", let memberId = hit.member_id {
                    MemberAvatar(
                        repo: repo, familyId: familyId, memberId: memberId,
                        name: hit.title, hasPhoto: false, size: 36
                    )
                } else {
                    ZStack {
                        RoundedRectangle(cornerRadius: 10)
                            .fill(toneTint(tone))
                            .frame(width: 36, height: 36)
                        Image(systemName: icon)
                            .font(.system(size: 15))
                            .foregroundStyle(toneColor(tone))
                    }
                    .accessibilityHidden(true)
                }
                VStack(alignment: .leading, spacing: 2) {
                    Text(hit.title)
                        .font(.subheadline)
                        .fontWeight(.medium)
                        .foregroundStyle(Color.brandForeground)
                    Text(searchResultSubtitle(hit))
                        .font(.footnote)
                        .foregroundStyle(Color.brandMutedFg)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                if hit.kind == "member" {
                    Text("Person")
                        .font(.caption2)
                        .foregroundStyle(Color.brandMutedFg)
                        .padding(.horizontal, 10)
                        .padding(.vertical, 4)
                        .background(Capsule().fill(Color.brandMuted))
                } else {
                    Image(systemName: "chevron.right")
                        .font(.caption)
                        .foregroundStyle(Color.brandMutedFg)
                        .accessibilityHidden(true)
                }
            }
            .padding(.vertical, 10)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain)
    }
}

private func searchKindStyle(_ kind: String) -> (Tone, String) {
    switch kind {
    case "document": return (.STEEL, "doc.text")
    case "collection": return (.STEEL, "folder")
    case "record": return (.CLAY, "heart")
    case "lab_panel": return (.STEEL, "testtube.2")
    case "supplement": return (.OCHRE, "pills")
    case "food": return (.SAGE, "fork.knife")
    case "workout": return (.TEAL, "dumbbell")
    case "event": return (.TEAL, "calendar")
    case "measurement": return (.SAGE, "waveform.path.ecg")
    case "care_provider": return (.TEAL, "stethoscope")
    default: return (.MUTED, "doc.text")
    }
}

private func kindLabel(_ kind: String) -> String {
    switch kind {
    case "member": return "Person"
    case "document": return "Document"
    case "collection": return "Scan collection"
    case "record": return "Record"
    case "lab_panel": return "Lab panel"
    case "supplement": return "Supplement"
    case "food": return "Food"
    case "workout": return "Workout"
    case "event": return "Event"
    case "measurement": return "Measurement"
    case "care_provider": return "Care provider"
    default: return kind
    }
}

// Twins: Android SearchScreen.kt; web results retain the server subtype subtitle.
func searchResultLabel(_ hit: SearchHit) -> String {
    guard hit.kind == "supplement" else { return kindLabel(hit.kind) }
    switch hit.regimen_kind {
    case "medication": return "Medication"
    case "supplement": return "Supplement"
    default: return "Regimen"
    }
}

func searchResultSubtitle(_ hit: SearchHit) -> String {
    guard hit.kind == "supplement", ["medication", "supplement"].contains(hit.regimen_kind ?? "")
    else { return hit.subtitle ?? searchResultLabel(hit) }
    var context = (hit.subtitle ?? "").components(separatedBy: " · ").filter { !$0.isEmpty }
    if let first = context.first, ["Medication", "Supplement", "Regimen"].contains(first) { context.removeFirst() }
    return ([searchResultLabel(hit)] + context).joined(separator: " · ")
}
