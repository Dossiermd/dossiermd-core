import SwiftUI

/*
 * The regimen card's supply block. The server
 * computes every quantity, status and date; this words them through UI/Supply.swift and offers the
 * two stock writes. TWIN: web components/SupplyPanel.tsx ↔ Android ui/SupplyPanel.kt:
 *  - the status line ([supplyLine], with a tone glyph for low (ochre) and out (clay) — the words
 *    carry the meaning, the colour is never the only signal) and the history caption, dates through
 *    the account's short day ([fmtShortDay], the civil-date-safe string overload);
 *  - for writers, Refilled and Count… open one dialog ([StockDialog]: `POST …/stock`, keyed through
 *    the canonical snapshot runner — `formWriteSnapshot` + `runFormWrite(snapshot:)`, the keyed write
 *    the dose log's "Log earlier" uses — answers the item). The attempt lives in the session's
 *    CreateSubmitStore, so an unresolved one (a lost answer) keeps its kind and amount frozen:
 *    reopening either button shows that attempt with Retry, which replays the same Idempotency-Key
 *    and bytes. Online only: offline nothing is sent ("Saving needs a connection…") and
 *    nothing is ever queued;
 *  - "Supply history" reads the ledger only once opened, for every role; ✕ only on a `removable`
 *    row and only for writers, each row and its ✕ label in the row's OWN unit. DELETE has no
 *    key: DossierMD's own 404 (the entry already gone, e.g. our own lost answer) is done, and the
 *    item and history are read again either way.
 * iOS difference (structure only): the dialog is presented by the SCREEN, as the regimen screen's
 * other sheets are — the list re-reads into `.loading` (a realtime `supplements` echo included),
 * which would unmount a sheet hosted by the row. The panel asks for it through `onStock`.
 */

/// Whether Refilled / Count… and the history's ✕ are offered: to writers, and only online;
/// offline mobile states show the line with no actions. The online-only refusal in the dialog stays the
/// backstop. TWIN: Android ui/SupplyPanel.kt `supplyWritesOffered`.
func supplyWritesOffered(editable: Bool, offline: Bool) -> Bool { editable && !offline }

/// The status line's tone: low ochre, out clay; every other status is plain muted text (web `supplyToneClass`).
func supplyTone(_ status: String) -> Tone? {
    if sameUtf16(status, "low") { return .OCHRE }
    if sameUtf16(status, "out") { return .CLAY }
    return nil
}

/// One supply line: a decorative tone dot for low/out (never the only signal — the words say it).
private struct SupplyStatusLine: View {
    let text: String
    let status: String

    var body: some View {
        let tone = supplyTone(status)
        HStack(spacing: 6) {
            if let tone {
                Circle().fill(toneColor(tone)).frame(width: 8, height: 8).accessibilityHidden(true)
            }
            Text(text)
                .font(.footnote)
                .fontWeight(.semibold)
                .foregroundStyle(tone != nil ? Color.brandForeground : Color.brandMutedFg)
                .fixedSize(horizontal: false, vertical: true)
        }
    }
}

/// The server's own sentence for a supply refusal — DossierMD's JSON 409 `supply_not_tracked`
/// (tracking was switched off elsewhere) or `supply_event_locked` — or nil for any other failure. It
/// leads the form's recovery copy. TWIN: web components/SupplyPanel.tsx ↔ Android ui/SupplyPanel.kt
/// `supplyRefusalMessage`.
func supplyRefusalMessage(_ failure: Error?) -> String? {
    guard OfflinePolicy.isApiRejection(failure, statusCodes: [409]), let detail = (failure as? ApiError)?.structuredDetail,
          let code = detail["code"] as? String,
          sameUtf16(code, "supply_not_tracked") || sameUtf16(code, "supply_event_locked"),
          let message = (detail["message"] as? String)?.trimmingCharacters(in: .whitespacesAndNewlines),
          !message.isEmpty else { return nil }
    return message
}

/// The stock dialog's error: the server's sentence for a supply refusal ahead of the form's own.
/// TWIN: Android ui/SupplyPanel.kt `stockWriteError`.
func stockWriteError(_ submit: CreateSubmit) -> String? {
    guard let error = submit.error else { return nil }
    return supplyRefusalMessage(submit.lastFailure).map { "\($0) \(error)" } ?? error
}

/// The short day of a wire date, nil for a missing one.
private func supplyDay(_ iso: String?, _ nowMs: Int64) -> String? {
    guard let iso, !iso.isEmpty else { return nil }
    return fmtShortDay(iso, nowMs: nowMs)
}

/// The owner of one item's stock attempt: its person, and the item's own stock endpoint.
func stockWriteOwner(_ repo: DossierMDRepository, _ session: Session, _ familyId: String, _ s: SupplementOut) -> WriteOwner {
    formWriteOwner(repo, familyId, s.member_id, "supplements/\(s.id)/stock", userId: session.me.id)
}

/// Renders nothing for an item that does not track supply. [onStock] opens the Refilled ("refill")
/// or Count… ("count") dialog; [onChanged] asks the host to read the regimen again (a removal settled
/// either way).
struct SupplyPanel: View {
    let repo: DossierMDRepository
    let familyId: String
    let supplement: SupplementOut
    let editable: Bool
    let onStock: (String) -> Void
    var onChanged: () -> Void = {}

    @ObservedObject private var offline = OfflineState.shared
    // The item as the last removal answered it, until the host's re-read delivers a newer one.
    @State private var answered: SupplementOut?

    var body: some View {
        let item = answered ?? supplement
        Group {
            if let supply = item.supply {
                let now = Int64(Date().timeIntervalSince1970 * 1000)
                VStack(alignment: .leading, spacing: 6) {
                    SupplyStatusLine(text: supplyLine(supply, supplyDay(supply.enough_until, now)), status: supply.status)
                    if let caption = supplyHistoryCaption(supplyDay(supply.last_refill_at, now), supplyDay(supply.counted_at, now)) {
                        MutedText(caption)
                    }
                    // Offline the line stays and the actions go: nothing could be sent.
                    if supplyWritesOffered(editable: editable, offline: offline.offline) {
                        FlowLayout(spacing: 8) {
                            Button(SUPPLY_COPY.action_refill) { onStock("refill") }
                            Button(SUPPLY_COPY.action_count) { onStock("count") }
                        }
                        .buttonStyle(.bordered)
                        .font(.subheadline)
                    }
                    SupplyHistory(repo: repo, familyId: familyId, supplement: item, editable: editable,
                                  onSaved: { answered = $0 }, onChanged: onChanged)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .accessibilityIdentifier("supply-panel")
            }
        }
        .onChange(of: supplement) { _, _ in answered = nil }
    }
}

/// Refilled / Count…: one dialog, one keyed write, in the canonical form chrome. A retained attempt
/// decides what it shows — its kind and its frozen amount, locked, with Retry — whichever button
/// reopened it; otherwise a refill starts on the pack size and a count empty. [onSaved] runs once the
/// write landed, with the item it answered.
struct StockDialog: View {
    let repo: DossierMDRepository
    let session: Session
    let familyId: String
    let supplement: SupplementOut
    /// Which button opened the dialog.
    let kind: String
    let onDismiss: () -> Void
    let onSaved: (SupplementOut) -> Void

    @ObservedObject private var offline = OfflineState.shared
    // One retained keyed attempt per item, in the session's store: a person
    // switch hides it, returning restores it with the same key; leaving the screen keeps it; the
    // session boundary erases it. TWIN: Android `rememberSupplyMemory` → the ViewModel-held
    // `MainViewModel.supplyMemoryFor` (key `supply-stock-<id>`), which RegimenContent hands the
    // panel, so a switch of person or Back keeps the attempt there too .
    @ObservedObject private var submitStore = CreateSubmitStore.shared
    @State private var raw: String
    /// The unit the item was counted in when the dialog opened.
    @State private var openedUnit: String

    init(repo: DossierMDRepository, session: Session, familyId: String, supplement: SupplementOut, kind: String,
         onDismiss: @escaping () -> Void, onSaved: @escaping (SupplementOut) -> Void) {
        self.repo = repo; self.session = session; self.familyId = familyId; self.supplement = supplement
        self.kind = kind; self.onDismiss = onDismiss; self.onSaved = onSaved
        // A held attempt reseeds this on appear (`retainsCreateSubmit`'s onAppearRestored).
        self._raw = State(initialValue: Self.opening(kind, supplement))
        self._openedUnit = State(initialValue: supplement.supply?.unit ?? "dose")
    }

    /// What a fresh opening shows: a refill on the pack size, a count empty.
    private static func opening(_ kind: String, _ s: SupplementOut) -> String {
        sameUtf16(kind, "refill") ? (s.supply?.pack_size.map { formatDecimalInput($0) } ?? "") : ""
    }

    private var writeOwner: WriteOwner { stockWriteOwner(repo, session, familyId, supplement) }
    private var submit: CreateSubmit {
        get { submitStore[writeOwner] }
        nonmutating set { submitStore[writeOwner] = newValue }
    }
    /// The retained attempt's request, when one is held.
    private var frozen: StockEventIn? { try? submit.snapshot?.decoded(StockEventIn.self) }
    /// The kind on screen: the retained attempt's, else the opening button's.
    private var shown: String { frozen?.kind ?? kind }
    /// The amount is typed in the unit shown, so a unit changed elsewhere never replaces it unasked: the
    /// server refuses it and names the new one, which is shown from then on.
    private var unit: String { supplyUnitNow(submit.lastFailure) ?? frozen?.expected_unit ?? openedUnit }

    var body: some View {
        let refill = sameUtf16(shown, "refill")
        let problem = stockQuantityError(shown, raw)
        DialogSheet(
            title: refill ? SUPPLY_COPY.refill_title : SUPPLY_COPY.count_title,
            saveLabel: refill ? SUPPLY_COPY.refill_button : SUPPLY_COPY.count_button,
            valid: problem == nil && !submit.editsLocked && !offline.offline,
            busy: submit.saving,
            unresolved: submit.unconfirmed,
            onDismiss: onDismiss,
            onSave: save
        ) {
            // The keyed write's recovery, as AddFoodDialog shows it: outside the locked fields, so
            // Retry stays usable while the frozen amount cannot be edited.
            FormActionMessage(error: stockWriteError(submit), blockedReason: networkFormBlockReason(offline: offline.offline),
                onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { send(snapshot) } } : nil,
                retryEnabled: !submit.saving,
                failureRevision: submit.failureRevision,
                onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
            Group {
                Text(stockDialogDescription(supplement.name, unit))
                    .font(.subheadline)
                    .foregroundStyle(Color.brandMutedFg)
                // The amount's problem shows only once something is typed; Save waits for a valid one.
                DecimalField(refill ? SUPPLY_COPY.refill_field : SUPPLY_COPY.count_field, text: $raw,
                             error: raw.jsTrim().isEmpty ? nil : problem) { _, _ in }
            }
            .disabled(submit.editsLocked)
        }
        // A person switch hides the attempt (a send still on the wire becomes UNKNOWN; Retry replays
        // it); reopened, a held attempt shows exactly what was sent.
        .retainsCreateSubmit(owner: writeOwner, onShow: { restored in
            raw = restored.flatMap(reseed) ?? Self.opening(kind, supplement)
        }, onAppearRestored: { snapshot in
            // A refusal stored nothing: a new opening starts afresh.
            if !submit.unconfirmed { submitStore.clear(writeOwner) } else if let amount = reseed(snapshot) { raw = amount }
        })
    }

    private func reseed(_ snapshot: WriteSnapshot) -> String? {
        (try? snapshot.decoded(StockEventIn.self)).map { formatDecimalInput($0.quantity) }
    }

    private func save() {
        let kind = shown
        guard !submit.editsLocked, stockQuantityError(kind, raw) == nil, let quantity = parseNumber(raw) else { return }
        do { send(try formWriteSnapshot(StockEventIn(kind: kind, quantity: quantity, expected_unit: unit), owner: writeOwner, submit: submit)) }
        catch { submit.end(formWriteFailureMessage(error, "Could not update.")) }
    }

    /// The ONE sender for Save and its Retry (a closure, so both resend this exact frozen request and
    /// key — the shape of AddSupplementDialog's `send`).
    private var send: (WriteSnapshot) -> Void { { proposal in
        let repo = repo
        let supplementId = supplement.id
        let onSaved = onSaved
        // Online only: never sent, never queued, while known offline (the form says why).
        guard !offline.offline else { return }
        var write = submitStore[proposal.owner]
        let started = formWriteCurrent(proposal, repo: repo) ? write.begin(snapshot: proposal) : nil
        submitStore[proposal.owner] = write
        guard let frozen = started else { return }
        let attempt = write.attempt
        Task { @MainActor in
            let answer = StockAnswer()
            let result = await runFormWrite(snapshot: frozen, failure: "Could not update.") { snapshot in
                let saved = try await repo.api.recordSupplyStock(snapshot.owner.familyId, supplementId,
                                                                 idempotencyKey: snapshot.key, bodyJson: snapshot.bodyJson)
                await MainActor.run { answer.item = saved }
                return .SYNCED
            }
            // A send hidden by a person switch became UNKNOWN: only its Retry's answer settles it.
            guard formWriteCurrent(frozen, repo: repo), submitStore.settle(frozen, attempt: attempt, result) else { return }
            if result.outcome == .SYNCED, let item = answer.item {
                submitStore.clear(frozen.owner)
                onSaved(item)
            }
        }
    } }
}

/// The item one stock write answered, published on the main actor from inside the keyed write.
@MainActor private final class StockAnswer {
    var item: SupplementOut?
}

/// The ledger, newest first, read only once opened.
private struct SupplyHistory: View {
    let repo: DossierMDRepository
    let familyId: String
    let supplement: SupplementOut
    let editable: Bool
    let onSaved: (SupplementOut) -> Void
    let onChanged: () -> Void

    var body: some View {
        // ExpandSection builds its content only while open, so the list (and its read) exists only then.
        ExpandSection(SUPPLY_COPY.action_history) {
            SupplyHistoryList(repo: repo, familyId: familyId, supplement: supplement, editable: editable,
                              onSaved: onSaved, onChanged: onChanged)
        }
    }
}

private struct SupplyHistoryList: View {
    let repo: DossierMDRepository
    let familyId: String
    let supplement: SupplementOut
    let editable: Bool
    let onSaved: (SupplementOut) -> Void
    let onChanged: () -> Void

    @ObservedObject private var offline = OfflineState.shared
    @State private var history: LoadState<[StockEventOut]> = .loading
    @State private var retry = 0
    @State private var removing = false
    @State private var removeError: String?

    /// Keyed on the item's supply too: any write (here or a realtime re-read) reads it again.
    private struct ReadKey: Equatable {
        let familyId: String
        let supplementId: String
        let supply: SupplyOut?
        let retry: Int
    }

    var body: some View {
        let now = Int64(Date().timeIntervalSince1970 * 1000)
        VStack(alignment: .leading, spacing: 4) {
            ReadFactSection(history, subject: SUPPLY_COPY.history_title.lowercased(), onRetry: { retry += 1 }) { rows in
                if rows.isEmpty {
                    MutedText(SUPPLY_COPY.history_empty)
                } else {
                    Text(SUPPLY_COPY.history_title)
                        .font(.caption)
                        .fontWeight(.semibold)
                        .accessibilityAddTraits(.isHeader)
                    ForEach(rows) { entry in row(entry, now) }
                    MutedText(SUPPLY_COPY.history_note)
                }
            }
            if let removeError { WriteErrorText(message: removeError) }
        }
        .loadTask(id: ReadKey(familyId: familyId, supplementId: supplement.id, supply: supplement.supply, retry: retry),
                  into: $history) { [repo, familyId, supplementId = supplement.id] in
            try await repo.api.listSupplyStock(familyId, supplementId)
        }
    }

    /// Each row in the unit it was recorded in, never the item's.
    @ViewBuilder private func row(_ entry: StockEventOut, _ now: Int64) -> some View {
        let date = fmtShortDay(entry.recorded_at, nowMs: now)
        let removableKind = sameUtf16(entry.kind, "refill") || sameUtf16(entry.kind, "count")
        HStack(spacing: 8) {
            Text(stockEventLine(entry.kind, entry.quantity, entry.unit))
                .font(.footnote)
                .frame(maxWidth: .infinity, alignment: .leading)
            Text(date)
                .font(.footnote)
                .foregroundStyle(Color.brandMutedFg)
            if entry.removable && supplyWritesOffered(editable: editable, offline: offline.offline) && removableKind {
                Button { remove(entry) } label: {
                    Image(systemName: "xmark").font(.footnote)
                }
                .buttonStyle(.borderless)
                .frame(minWidth: 44, minHeight: 44)
                .disabled(removing)
                .accessibilityLabel(removeStockEventLabel(entry.kind, entry.quantity, entry.unit, date))
            }
        }
        .frame(minHeight: 40)
    }

    private func remove(_ entry: StockEventOut) {
        guard !removing else { return }
        // Online only, like every stock write: never sent (nor queued) while known offline.
        if offline.offline { removeError = OFFLINE_WRITE_MESSAGE; return }
        removing = true
        removeError = nil
        let repo = repo, familyId = familyId, supplementId = supplement.id, entryId = entry.id
        let onSaved = onSaved
        Task { @MainActor in
            do {
                try await boundedFormWrite {
                    let saved = try await repo.api.deleteSupplyStock(familyId, supplementId, entryId)
                    await MainActor.run { onSaved(saved) }
                }
            } catch {
                // No key on DELETE: DossierMD's own 404 means the entry is already gone (our own
                // retry after a lost answer) — done, not an error. A session refusal says nothing here.
                if !OfflinePolicy.isApiRejection(error, statusCodes: [404]) && !OfflinePolicy.isSessionRejected(error) {
                    removeError = formWriteFailureMessage(error, "Could not update.")
                }
            }
            removing = false
            retry += 1
            onChanged()
        }
    }
}

/// The Home doses card's "Running low" block (web `TodayDoses`'s, Android `RunningLowList`): each row
/// is ONE tap that opens the item, its text the [runningLowRowLabel]. Renders nothing when no item is
/// low or out.
struct RunningLowList: View {
    let rows: [(SupplementOut, String)]
    let onOpen: (SupplementOut) -> Void

    var body: some View {
        if !rows.isEmpty {
            VStack(alignment: .leading, spacing: 2) {
                SectionLabel(SUPPLY_COPY.running_low_heading)
                    .accessibilityAddTraits(.isHeader)
                ForEach(Array(rows.enumerated()), id: \.offset) { _, row in
                    Button { onOpen(row.0) } label: {
                        SupplyStatusLine(text: row.1, status: row.0.supply?.status ?? "")
                            .frame(maxWidth: .infinity, minHeight: 44, alignment: .leading)
                            .contentShape(Rectangle())
                    }
                    .buttonStyle(.plain)
                    .accessibilityLabel(row.1)
                }
            }
            .padding(.top, 4)
        }
    }
}
