import SwiftUI

// Port of android ui/BackgroundExports.kt.
//
// NOTE: the Kotlin file also declares the `ExportsRefresh` one-shot object — on iOS that
// singleton already lives in App/AppSignals.swift (with the other realtime signals), so it
// is NOT redefined here. The Kotlin file's private 1024-based `formatBytes` duplicate is
// not ported either — the shared `formatBytes` (UI/Common.swift) is used instead, avoiding
// a same-signature global redeclaration.

/// How often the export list re-reads while a job is in flight. Twin: Android `BackgroundExports`.
let EXPORTS_POLL_INTERVAL: TimeInterval = 2.5

/// A job the worker has not finished yet.
func exportsInFlight(_ jobs: [ExportJobOut]) -> Bool {
    jobs.contains { $0.status == "pending" || $0.status == "running" }
}

/// Poll while a job the list last LOADED is still in flight — through a failed read too, since
/// that job is still being prepared. `inFlight` used to be derived from `value ?? []`, so one
/// failed read emptied it and ended the poll for good.
func exportPollNext(_ read: PolledRead<[ExportJobOut]>) -> TimeInterval? {
    settledPollDelay(
        wanted: exportsInFlight(read.value ?? []),
        failed: read.failure != nil,
        interval: EXPORTS_POLL_INTERVAL
    )
}

/// What the list says when its last read failed — never the empty list it used to show, which
/// read as "no export jobs" and invited a second Prepare. Twin copy: Android `BackgroundExports`.
func exportsReadError(_ read: PolledRead<[ExportJobOut]>) -> String? {
    guard read.failure != nil else { return nil }
    return "Couldn't check your background exports. Anything already being prepared carries on — " +
        "check again before starting another."
}

/// Prepare is offered only over a list that is KNOWN: not before the first read answers, not while
/// one is in flight, not after the last one failed, and not while a Prepare is being sent. The
/// server does not dedupe a pending export, so every Prepare over an unknown list could start a
/// second one.
func canPrepareExport(_ read: PolledRead<[ExportJobOut]>, preparing: Bool) -> Bool {
    !preparing && !read.loading && read.failure == nil && read.value != nil
}

// Twins: web BackgroundExports.tsx isExpired ↔ Android ui/BackgroundExports.kt.
// An import's TTL schedules source cleanup; its completed result stays available.
func exportJobExpired(_ job: ExportJobOut, nowMs: Int64 = Int64(Date().timeIntervalSince1970 * 1000)) -> Bool {
    job.status == "expired" || (job.kind != "import" && job.status == "ready" &&
        job.expires_at.flatMap(isoMillis).map { $0 <= nowMs } == true)
}

/// An export has no draft to keep, so it doesn't end on `OFFLINE_WRITE_MESSAGE`'s "Your details are still here."
let OFFLINE_EXPORT_MESSAGE = "You're offline and this needs a connection. Try again when you're back online."

// Twins: web BackgroundExports.tsx download error ↔ Android ui/BackgroundExports.kt.
func exportDownloadFailure(_ error: Error) -> String {
    if let api = error as? ApiError {
        let code = api.structuredDetail?["code"] as? String ?? api.detail
        if api.status == 409 && code == "private_source" { return "Private files cannot be shared or exported." }
        if let scan = scanErrorMessage(api.status, code) { return scan }
        if api.status == 409 && code == "export_authority_changed" { return "Prepare a new archive." }
        if api.status == 409 { return "This export has expired — prepare a new one." }
    }
    if OfflinePolicy.isTransportFailure(error) { return "Could not download. " + OFFLINE_EXPORT_MESSAGE }
    return friendlyWriteError(error, "Could not download.")
}

/// What a failed Prepare says. One that got no answer ([boundedFormWrite]'s deadline, or
/// URLSession's own timeout) or lost its connection may still have started the job, and the server does not dedupe a
/// pending export — so it must not read as "that failed, press it again". The list is re-read
/// right after, and that is where the job shows up if it did start.
func prepareExportFailure(_ kind: String, _ error: Error) -> String {
    if let code = (error as? URLError)?.code, [.timedOut, .networkConnectionLost].contains(code) {
        return "DossierMD didn't answer in time, so we can't tell whether the \(kind) started. " +
            "Check the list below before preparing another."
    }
    if OfflinePolicy.isTransportFailure(error) { return "Couldn't start the \(kind). " + OFFLINE_EXPORT_MESSAGE }
    return "Couldn't start the \(kind): " + friendlyWriteError(error, "try again.")
}

/// Live-refreshing list of background export jobs. Twin of web BackgroundExports.tsx: for very
/// large families the archive/backup is built on the worker (no request timeout / OOM), then
/// downloaded here. Polls every 2.5s while a job is in flight (SSE-down fallback) + refreshes on
/// the realtime `exports` event via [ExportsRefresh].
struct BackgroundExports: View {
    let repo: DossierMDRepository
    let familyId: String
    let userId: String
    let editable: Bool
    let onClaimed: () -> Void
    @ObservedObject var recentAuth: RecentAuthState
    @AccessibilityFocusState private var returnFocus: String?
    @FocusState private var keyboardReturnFocus: String?

    @ObservedObject private var exportsRefresh = ExportsRefresh.shared
    @State private var refresh = 0
    // Kept across a failed refresh, and the failure is SAID below ([PolledRead]).
    @State private var jobsState = PolledRead<[ExportJobOut]>()
    @State private var preparing = false
    // A failed Prepare or Delete. Both used to be `try?`: the tap looked like it had worked.
    @State private var writeError: String?
    // Which journal words are not in the archive that was downloaded last.
    @State private var journalNote: String?
    // An import job's suggested "is this you?" person, once one is picked — opens ClaimSelfDialog.
    @State private var claimMemberId: String?
    // "Sync only on Wi-Fi" (Data & background settings) — a finished job knows its real size,
    // so the prompt can quote it. The job IS the presentation state: clearing it closes the
    // prompt and nothing is queued.
    @State private var confirmJob: ExportJobOut?
    @State private var deleting: ExportJobOut?
    /// The exports being downloaded or waiting for their share sheet: a second tap starts nothing.
    @State private var downloading: Set<String> = []

    var body: some View {
        let jobs = jobsState.value ?? []

        VStack(alignment: .leading, spacing: 10) {
            MutedText(
                "Prepare a full archive or backup in the background, then download it when it's ready " +
                "— for families too large to export in one request."
            )
            if editable {
                HStack(spacing: 8) {
                    Button("Prepare archive") { prepare("archive") }
                        .accessibilityFocused($returnFocus,equals:"archive").focused($keyboardReturnFocus,equals:"archive")
                        .buttonStyle(.bordered)
                    Button("Prepare backup") { prepare("backup") }
                        .accessibilityFocused($returnFocus,equals:"backup").focused($keyboardReturnFocus,equals:"backup")
                        .buttonStyle(.bordered)
                }
                .disabled(!canPrepareExport(jobsState, preparing: preparing))
            }
            if let writeError {
                Text(writeError)
                    .font(.footnote)
                    .foregroundStyle(Color.brandDestructive)
            }
            if let journalNote { MutedText(journalNote) }
            if let readError = exportsReadError(jobsState) {
                PollReadError(message: readError, checking: jobsState.loading) {
                    if !jobsState.loading { refresh += 1 }
                }
            } else if jobsState.value == nil {
                ProgressView().controlSize(.small)
            }
            ForEach(jobs) { job in
                ExportJobRow(
                    job: job,
                    editable: editable,
                    returnFocus: $returnFocus,
                    keyboardReturnFocus: $keyboardReturnFocus,
                    onDownload: {
                        if shouldConfirmLargeTransfer(
                            sizeBytes: job.byte_size.map { Int64($0) },
                            wifiOnly: repo.tokens.bgWifiOnly(),
                            isMetered: NetworkStatus.shared.isExpensive
                        ) {
                            confirmJob = job
                        } else {
                            downloadJob(job)
                        }
                    },
                    onDelete: { deleting = job },
                    onClaim: { claimMemberId = job.suggested_self_member_id }
                )
            }
        }
        // Re-read in place, each read only after the last one settled, and only in the
        // foreground ([runSettledPoll]). The old loop was keyed on `inFlight` derived from
        // `value ?? []`: every bump reset the list to "loading" (blank), and one failed read
        // emptied it — no rows, no error — and switched the poll off for good.
        .settledPoll(
            id: familyId,
            refresh: "\(refresh)|\(exportsRefresh.version)",
            into: $jobsState,
            next: exportPollNext
        ) { [repo, familyId] in
            try await repo.api.listExports(familyId)
        }
        // Copy TWIN: web BackgroundExports.tsx ↔ Android ui/BackgroundExports.kt.
        .confirmDialog(
            "Delete this \(deleting?.kind ?? "export")?",
            isPresented: Binding(get: { deleting != nil }, set: { if !$0 { deleting = nil } }),
            message: deleting?.kind == "import"
                ? "This removes the import from the list and deletes its uploaded file. Anything already imported stays in your records."
                : "This deletes the prepared file. Your records in DossierMD aren't affected."
        ) { if let deleting { delete(deleting) } }
        .sheet(isPresented: Binding(get: { claimMemberId != nil }, set: { if !$0 { claimMemberId = nil } })) {
            if let id = claimMemberId {
                ClaimSelfDialog(
                    repo: repo,
                    familyId: familyId,
                    memberId: id,
                    onDismiss: { claimMemberId = nil },
                    onClaimed: onClaimed
                )
            }
        }
        // "Use mobile data?" — confirming downloads the job unchanged; cancelling (or any
        // dismissal) just clears the pending job, so nothing is queued or deferred.
        .alert(
            "Use mobile data?",
            isPresented: Binding(get: { confirmJob != nil }, set: { if !$0 { confirmJob = nil } }),
            presenting: confirmJob
        ) { job in
            Button("Download now") {
                confirmJob = nil
                downloadJob(job)
            }
            Button("Cancel", role: .cancel) {}
        } message: { job in
            Text(mobileDataConfirmMessage(sizeBytes: job.byte_size.map { Int64($0) }, verb: "download"))
        }
    }

    private func delete(_ job: ExportJobOut) {
        Task { [repo, familyId] in
            do {
                try await boundedFormWrite { try await repo.api.deleteExport(familyId, job.id) }
                writeError = nil
            } catch {
                writeError = friendlyWriteError(error, "Could not delete the export.")
            }
            refresh += 1
        }
    }

    /// Start one worker export. The list is re-read either way: a request whose answer was lost
    /// may still have started the job, and the list is what says so. Bounded ([boundedFormWrite]):
    /// both Prepare buttons are disabled while it is in flight.
    @MainActor
    private func prepare(_ kind: String) {
        guard !preparing else { return }
        preparing = true
        writeError = nil
        Task { [repo, familyId] in
            do {
                try await recentAuth.run(.prepare(familyId,kind),repo:repo,returnFocus:{returnFocus=kind;keyboardReturnFocus=kind}) { token,captured,_ in
                    guard case .prepare(let family,let kind)=captured else{throw RecentAuthCancelled()}
                    try await boundedFormWrite {
                        _ = try await repo.api.requestExport(family,ExportRequest(kind:kind),stepUpToken:token)
                    }
                }
            } catch {
                writeError = error is RecentAuthCancelled ? RECENT_AUTH_ACTION_CANCELLED : (friendlyError(error)==RECENT_AUTH_UNAVAILABLE ? RECENT_AUTH_UNAVAILABLE : prepareExportFailure(kind,error))
            }
            preparing = false
            refresh += 1
        }
    }

    @MainActor
    private func downloadJob(_ job: ExportJobOut) {
        guard downloading.insert(job.id).inserted else { return }
        // Each download has its own file, so an earlier one's cleanup can't delete it.
        let fileId = UUID().uuidString
        Task {
            defer { downloading.remove(job.id) }
            do {
                journalNote = nil
                journalNote = try await recentAuth.run(.job(familyId,job.id),repo:repo,returnFocus:{returnFocus=job.id;keyboardReturnFocus=job.id}) { token,captured,valid in
                    guard case .job(let family,let jobId)=captured else{throw RecentAuthCancelled()}
                    var note: String?
                    try await downloadZip(fileId: fileId, format: .zip,tokens:repo.tokens,ownerValid:valid){
                        var file = try await repo.api.downloadExportJob(family,jobId,stepUpToken:token)
                        if job.kind == "archive" {
                            note = try await finishArchive(&file, familyId: family, userId: userId, passphrase: nil)
                        }
                        return file.data
                    }
                    return note
                }
            }catch{writeError=error is RecentAuthCancelled ? RECENT_AUTH_ACTION_CANCELLED : exportDownloadFailure(error)}
        }
    }
}

private struct ExportJobRow: View {
    let job: ExportJobOut
    let editable: Bool
    let returnFocus: AccessibilityFocusState<String?>.Binding
    let keyboardReturnFocus: FocusState<String?>.Binding
    let onDownload: () -> Void
    let onDelete: () -> Void
    let onClaim: () -> Void

    var body: some View {
        let expired = exportJobExpired(job)
        let dot: Color = {
            switch expired ? "expired" : job.status {
            case "ready": return .brandPrimary
            case "failed": return .brandDestructive
            case "expired": return .brandMutedFg
            default: return toneColor(.STEEL) // pending/running (Compose `tertiary` stand-in)
            }
        }()
        let sub: String = {
            if expired { return "This export has expired — prepare a new one." }
            if job.status == "failed" { return exportJobErrorMessage(job.error) }
            if job.kind == "import", let result = job.result {
                return importSummary(result)
            }
            return fmtDateTime(job.created_at)
        }()

        HStack(spacing: 0) {
            Circle()
                .fill(dot)
                .frame(width: 8, height: 8)
                .accessibilityHidden(true)
            Spacer().frame(width: 10)
            VStack(alignment: .leading, spacing: 2) {
                let size = job.byte_size.map { " · \(formatBytes(Int64($0)))" } ?? ""
                let kindLabel = job.kind.prefix(1).uppercased() + String(job.kind.dropFirst())
                Text(kindLabel + size)
                    .font(.body)
                MutedText(sub)
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            if job.status == "ready" && job.kind != "import" && !expired {
                Button(action: onDownload) {
                    Image(systemName: "square.and.arrow.down")
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandPrimary)
                .accessibilityLabel("Download export")
                .accessibilityFocused(returnFocus,equals:job.id).focused(keyboardReturnFocus,equals:job.id)
            }
            if job.kind == "import" && job.status == "ready" &&
                job.suggested_self_member_id != nil && editable {
                Button("Is this you?", action: onClaim)
                    .buttonStyle(.plain)
                    .foregroundStyle(Color.brandPrimary)
                    .padding(.leading, 12)
            }
            if editable {
                Button(action: onDelete) {
                    Image(systemName: "trash")
                }
                .buttonStyle(.plain)
                .foregroundStyle(Color.brandMutedFg)
                .padding(.leading, 12)
                .accessibilityLabel("Delete export")
            }
        }
        .padding(.vertical, 2)
    }
}
