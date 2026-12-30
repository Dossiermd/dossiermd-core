import SwiftUI
import UIKit
import UniformTypeIdentifiers

// Port of android ui/Screens.kt — DataExportScreen + DataPortabilityCard + the shared
// downloadZip helper (used by BackgroundExports.swift too). The Android SAF import picker
// becomes `.fileImporter`; the Android share-Intent download becomes a temp-file write +
// the system share sheet (the iOS analogue of Intent.createChooser).

/// "Your data" — the portable-archive export/import, moved out of Settings into the Data
/// section. Mirrors the web DataExportPage. [onFamilyErased] is called after a successful
/// whole-family erase — the caller navigates Home over the fresh session.
struct DataExportScreen: View {
    @ObservedObject var vm: MainViewModel
    let session: Session
    var onFamilyErased: () -> Void = {}
    var onOpenSupport: (() -> Void)? = nil
    var onOpenImport: () -> Void = {}
    var onOpenIntegrations: () -> Void = {}

    @State private var advancedOpen = false
    @State private var deleteFamilyOpen = false
    @StateObject private var recentAuth = RecentAuthState()

    var body: some View {
        // Claiming (either from the import flow or a background job's "Is this you?") re-points
        // the caller's login at an existing person and retires their empty starter profile —
        // refresh the same way PersonScreen's move-out does (member lists + the session's own
        // "self" member).
        let onClaimed: () -> Void = {
            MembersRefresh.shared.bump()
            vm.reloadSession()
        }
        ScreenColumn("Your data") {
            MutedText("Yours to take whenever you want it.")
            // Download stays available to viewers; importing writes into the unit (and is off
            // by default at launch — DM_ARCHIVE_IMPORT_ENABLED, surfaced on usage).
            DataPortabilityCard(
                repo: vm.repo,
                familyId: session.activeFamilyId,
                userId: session.me.id,
                editable: canEdit(session),
                archiveImportEnabled: session.usage?.archive_import_enabled == true,
                onOpenSupport: session.flag("support") ? onOpenSupport : nil,
                onOpenImport: onOpenImport,
                onOpenIntegrations: onOpenIntegrations,
                onImported: {},
                onClaimed: onClaimed, recentAuth: recentAuth
            )
            // Very large families: prepare the archive/backup on the worker, download when ready.
            SectionCard("Large families") {
                BackgroundExports(
                    repo: vm.repo, familyId: session.activeFamilyId, userId: session.me.id, editable: canEdit(session),
                    onClaimed: onClaimed, recentAuth: recentAuth
                )
            }
            SectionCard {
                DisclosureGroup(DataPortabilityCopy.advancedTitle, isExpanded: $advancedOpen) {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(DataPortabilityCopy.advancedIntro)
                        MutedText(DataPortabilityCopy.json)
                        MutedText(DataPortabilityCopy.fhir)
                        MutedText(DataPortabilityCopy.fhirLimit)
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                    .padding(.top, 8)
                }
            }
            // Whole-family erasure — owner-only, immediate and irreversible.
            if session.role == "owner" {
                SectionCard("Delete") {
                    MutedText("Remove this family's record from every device and from this server.")
                    Button(role: .destructive) {
                        deleteFamilyOpen = true
                    } label: {
                        Text("Delete this family").frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                }
            }
        }
        .recentAuthHost(recentAuth, repo: vm.repo, familyId: session.activeFamilyId)
        .sheet(isPresented: $deleteFamilyOpen) {
            DeleteFamilyDialog(
                vm: vm,
                familyId: session.activeFamilyId,
                onDismiss: { deleteFamilyOpen = false },
                onErased: {
                    deleteFamilyOpen = false
                    onFamilyErased()
                }
            )
        }
    }
}

/// A transfer on this card held back by the "Use mobile data?" prompt — the Android
/// `PendingTransfer` twin, as an enum so confirming re-runs the ORIGINAL action unchanged
/// (rather than carrying a closure through view state).
private enum PendingTransfer {
    case archiveDownload
    case backupDownload
    case archiveImport(Int64)

    /// nil = unknown, the honest case for an archive/backup built on the server (its size
    /// isn't known until it has been downloaded) — and `shouldConfirmLargeTransfer` asks.
    var sizeBytes: Int64? {
        switch self {
        case .archiveDownload, .backupDownload: return nil
        case .archiveImport(let size): return size
        }
    }

    var verb: String {
        switch self {
        case .archiveDownload, .backupDownload: return "download"
        case .archiveImport: return "upload"
        }
    }

    var confirmLabel: String {
        switch self {
        case .archiveDownload, .backupDownload: return "Download now"
        case .archiveImport: return "Upload now"
        }
    }
}

/// Download a complete, browsable, re-importable portable archive (.zip), or import
/// one back into this unit. Mirrors the web DataExportPage.
private struct DataPortabilityCard: View {
    let repo: DossierMDRepository
    let familyId: String
    let userId: String
    let editable: Bool
    let archiveImportEnabled: Bool
    let onOpenSupport: (() -> Void)?
    let onOpenImport: () -> Void
    let onOpenIntegrations: () -> Void
    let onImported: () -> Void
    let onClaimed: () -> Void
    @ObservedObject var recentAuth: RecentAuthState
    @AccessibilityFocusState private var returnFocus: String?
    @FocusState private var keyboardReturnFocus: String?

    @State private var busy = false
    // One line per card, so each result shows under the button that made it.
    @State private var archiveMessage: String?
    @State private var backupMessage: String?
    @State private var importMessage: String?
    @State private var includedOpen = false
    @State private var unlockOpen = false
    @State private var restoreOpen = false
    // Gate the export: the archive is the DECRYPTED health data of EVERYONE in this family
    // (including relatives) leaving the encryption boundary.
    // Asked again after a lock, which clears the passphrase: a protected export must not turn into a plain one.
    @UntilLock private var exportAck = false
    // Optional archive passphrase (Argon2id + AES-256-GCM outer wrapper). Off = plain ZIP; on with
    // nothing typed downloads nothing, so a protected export never turns into a plain one.
    @UntilLock private var protect = false
    @UntilLock private var exportPassphrase = ""
    @UntilLock private var importPassphrase = ""
    @State private var importPickerOpen = false
    // The picked archive's bytes, kept so "Import anyway" can retry the SAME file with
    // force=true once the duplicate-import prompt is confirmed.
    @State private var pendingBytes: Data?
    @State private var duplicateImportOpen = false
    // An imported person looks like the caller's own self — offers "Is this you?".
    @State private var claimMemberId: String?
    // "Sync only on Wi-Fi" (Data & background settings). An archive/backup is built on the
    // server, so its size isn't knowable before the download — it always asks when it applies;
    // an import knows exactly how many bytes it is about to send.
    // The question goes at a lock with the passphrase and the acknowledgement it was asked with.
    @UntilLock private var pendingTransfer: PendingTransfer? = nil

    var body: some View {
        let passTooShort = archivePassphraseTooShort(exportPassphrase)

        let canDownload = !busy && exportAck && (!protect || (!exportPassphrase.isEmpty && !passTooShort))

        SectionCard("Portable archive") {
            VStack(alignment: .leading, spacing: 4) {
                Text(DataPortabilityCopy.archiveTitle).font(.headline)
                MutedText(DataPortabilityCopy.archiveIntro)
            }
            DisclosureGroup(DataPortabilityCopy.includedTitle, isExpanded: $includedOpen) {
                VStack(alignment: .leading, spacing: 8) {
                    MutedText(DataPortabilityCopy.includedViewer)
                    MutedText(DataPortabilityCopy.includedData)
                    MutedText(DataPortabilityCopy.includedFiles)
                    MutedText(DataPortabilityCopy.includedAccess)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 8)
            }
            ToggleRow(label: "Protect with a passphrase", checked: protect) { on in
                protect = on
                unlockOpen = on
                // Agreeing to keep a protected file safe is not agreeing to a readable one.
                if !on {
                    exportPassphrase = ""
                    exportAck = false
                }
            }
            if protect {
                // Shown as typed: a mistyped passphrase could never be recovered.
                Field("Archive passphrase", text: $exportPassphrase)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Text(passTooShort ? "At least 8 characters." : DataPortabilityCopy.passphrase)
                    .font(.caption2)
                    .foregroundStyle(passTooShort ? Color.brandDestructive : Color.brandMutedFg)
            }
            ExportConsent(isProtected: protect, checked: $exportAck)
            Button {
                confirmOrRun(.archiveDownload)
            } label: {
                Text(DataPortabilityCopy.archiveAction).frame(maxWidth: .infinity)
            }
            .buttonStyle(.brandProminent)
            .disabled(!canDownload)
            .accessibilityFocused($returnFocus, equals: "archive")
            .focused($keyboardReturnFocus, equals: "archive")
            if !busy {
                if !exportAck {
                    MutedText("Tick the box above to download.")
                } else if protect && exportPassphrase.isEmpty {
                    MutedText("Enter a passphrase above to download.")
                }
            }
            if let archiveMessage { MutedText(archiveMessage) }
            DisclosureGroup(DataPortabilityCopy.unlockTitle, isExpanded: $unlockOpen) {
                VStack(alignment: .leading, spacing: 8) {
                    MutedText(DataPortabilityCopy.offline)
                    // Built from viewer/unlock/; it holds no personal data.
                    if let page = Bundle.main.url(forResource: "dossiermd-unlock", withExtension: "html") {
                        ShareButton(item: page) {
                            Text(DataPortabilityCopy.unlockAction).frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 8)
            }
        }
        .fileImporter(isPresented: $importPickerOpen, allowedContentTypes: [.data]) { result in
            guard case .success(let url) = result else { return }
            // Set busy/progress synchronously, before the (synchronous) file read below, so the
            // UI shows feedback immediately instead of appearing frozen while a large archive
            // reads off disk — matches the Android twin and the other iOS .fileImporter sites
            // (ExerciseScreen.swift, MainViewModel.swift).
            busy = true
            importMessage = "Importing…"
            Task {
                do {
                    let (_, _, bytes) = try MainViewModel.readPickedFile(url)
                    pendingBytes = bytes
                    if shouldConfirmLargeTransfer(
                        sizeBytes: Int64(bytes.count),
                        wifiOnly: repo.tokens.bgWifiOnly(),
                        isMetered: NetworkStatus.shared.isExpensive
                    ) {
                        // Reading the file off the device cost nothing — the upload is what
                        // spends data, so stop looking busy while the prompt is up.
                        busy = false
                        importMessage = nil
                        pendingTransfer = .archiveImport(Int64(bytes.count))
                    } else {
                        await runImport(force: false)
                    }
                } catch {
                    busy = false
                    importMessage = friendlyError(error)
                }
            }
        }
        .alert("Already imported", isPresented: $duplicateImportOpen) {
            Button("Import anyway", role: .destructive) {
                Task { await runImport(force: true) }
            }
            Button("Cancel", role: .cancel) { pendingBytes = nil }
        } message: {
            Text(
                "This archive has been imported into this family before. Importing it again " +
                    "will create a second copy of everything it contains."
            )
        }
        // "Use mobile data?" — one prompt for all three transfers on this card. The pending
        // value IS the presentation state: cancelling (or any dismissal) clears it, so nothing
        // is queued or deferred; confirming runs the original action unchanged.
        .alert(
            "Use mobile data?",
            isPresented: Binding(
                get: { pendingTransfer != nil },
                set: { if !$0 { pendingTransfer = nil } }
            ),
            presenting: pendingTransfer
        ) { transfer in
            Button(transfer.confirmLabel) {
                pendingTransfer = nil
                run(transfer)
            }
            Button("Cancel", role: .cancel) { pendingBytes = nil }
        } message: { transfer in
            Text(mobileDataConfirmMessage(sizeBytes: transfer.sizeBytes, verb: transfer.verb))
        }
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

        SectionCard("Encrypted backup") {
            VStack(alignment: .leading, spacing: 4) {
                Text(DataPortabilityCopy.backupTitle).font(.headline)
                MutedText(DataPortabilityCopy.recovery)
            }
            Button {
                confirmOrRun(.backupDownload)
            } label: {
                Text(DataPortabilityCopy.backupAction).frame(maxWidth: .infinity)
            }
            .accessibilityFocused($returnFocus, equals: "backup")
            .focused($keyboardReturnFocus, equals: "backup")
            .buttonStyle(.bordered)
            .disabled(busy)
            if let backupMessage { MutedText(backupMessage) }
            DisclosureGroup(DataPortabilityCopy.restoreTitle, isExpanded: $restoreOpen) {
                VStack(alignment: .leading, spacing: 8) {
                    MutedText(DataPortabilityCopy.restoreRecovery)
                    MutedText(DataPortabilityCopy.supportWarning)
                    if let onOpenSupport {
                        Button("Contact support", action: onOpenSupport).buttonStyle(.bordered)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.top, 8)
            }
        }

        SectionCard("Bring data in") {
            if editable {
                RowItem(title: "Import data", subtitle: "Files and exports from other apps", onClick: onOpenImport)
            }
            RowItem(title: "Integrations", subtitle: "Connected apps and devices", onClick: onOpenIntegrations)
        }

        // Import writes into the unit — download stays available to viewers. Off by default
        // at launch (DM_ARCHIVE_IMPORT_ENABLED); shown only when the instance enables it.
        if editable && archiveImportEnabled {
            SectionCard("Import an archive") {
                Field("Archive passphrase (only if protected)", text: $importPassphrase)
                    .textInputAutocapitalization(.never).autocorrectionDisabled()
                Button {
                    importPickerOpen = true
                } label: {
                    Text("Import archive (.zip or .enc)").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
                .disabled(busy)
                if let importMessage { MutedText(importMessage) }
            }
        }
    }

    /// Ask before spending mobile data on a big transfer, then run it unchanged.
    /// Twin of the Android `confirmOrRun` in Screens.kt's DataPortabilityCard.
    @MainActor
    private func confirmOrRun(_ transfer: PendingTransfer) {
        if shouldConfirmLargeTransfer(
            sizeBytes: transfer.sizeBytes,
            wifiOnly: repo.tokens.bgWifiOnly(),
            isMetered: NetworkStatus.shared.isExpensive
        ) {
            pendingTransfer = transfer
        } else {
            run(transfer)
        }
    }

    @MainActor
    private func run(_ transfer: PendingTransfer) {
        switch transfer {
        case .archiveDownload: startArchiveDownload()
        case .backupDownload: startBackupDownload()
        case .archiveImport: Task { await runImport(force: false) }
        }
    }

    @MainActor
    private func startArchiveDownload() {
        // Read once: the failure copy must describe the archive that was asked for, even if the
        // field is edited while it builds.
        let passphrase = protect ? exportPassphrase : nil
        if let passphrase, !archivePassphraseAccepted(passphrase) {
            archiveMessage = ARCHIVE_PASSPHRASE_REFUSED
            return
        }
        busy = true
        archiveMessage = "Building archive…"
        let exportFileId = UUID().uuidString
        Task {
            do {
                let note = try await recentAuth.run(.archive(familyId,passphrase,[]),repo:repo,returnFocus:{returnFocus="archive";keyboardReturnFocus="archive"}) { token,captured,valid in
                    guard case .archive(let family,let passphrase,let members)=captured else{throw RecentAuthCancelled()}
                    var note: String?
                    try await downloadZip(fileId: exportFileId, format: passphrase == nil ? .zip : .enc,tokens:repo.tokens,ownerValid:valid) {
                        var archive = try await repo.api.downloadArchive(family,stepUpToken:token,memberIds:members)
                        note = try await finishArchive(&archive, userId: userId, passphrase: passphrase)
                        return archive.data
                    }
                    return note
                }
                archiveMessage = DataPortabilityCopy.archiveReady(isProtected: passphrase != nil) + (note.map { " " + $0 } ?? "") + SHARE_SHEET_CLOSED_HINT
            } catch {
                archiveMessage = syncBuildFailureMessage(error, "archive", canPrepare: editable, passphraseSet: passphrase != nil)
            }
            busy = false
        }
    }

    @MainActor
    private func startBackupDownload() {
        busy = true
        backupMessage = "Building backup…"
        let backupFileId = UUID().uuidString
        Task {
            do {
                try await recentAuth.run(.backup(familyId),repo:repo,returnFocus:{returnFocus="backup";keyboardReturnFocus="backup"}) { token,captured,valid in
                    try await downloadZip(fileId: backupFileId, format: .zip,tokens:repo.tokens,ownerValid:valid) {
                        try await repo.api.downloadBackup(captured.familyId,stepUpToken:token)
                    }
                }
                backupMessage = "Encrypted backup ready — choose where to save it." + SHARE_SHEET_CLOSED_HINT
            } catch {
                backupMessage = syncBuildFailureMessage(error, "backup", canPrepare: editable, passphraseSet: false)
            }
            busy = false
        }
    }

    @MainActor
    private func runImport(force: Bool) async {
        // Taken out of the state, so that this is the only copy and changes in place.
        guard var archive = pendingBytes else { return }
        pendingBytes = nil
        let login = repo.tokens.loginGeneration()
        busy = true
        importMessage = "Importing…"
        do {
            // Off this phone without the words of sealed journals: the server must not see them.
            try await archiveForImport(&archive, passphrase: importPassphrase)
            // Opening a large archive takes a while: it must not go out under the next person's sign-in.
            guard repo.tokens.loginGeneration() == login else { throw RecentAuthCancelled() }
            let part = MultipartPart(
                name: "file",
                filename: "archive.zip",
                contentType: "application/zip",
                data: archive
            )
            let c = try await repo.api.importArchive(familyId, part, force: force)
            onImported()
            let imported = "Imported \(c.counts["members"] ?? 0) people, \(c.counts["records"] ?? 0) records, " +
                "\(c.counts["measurements"] ?? 0) measurements, \(c.counts["documents"] ?? 0) documents."
            if let leftOut = importLeftOut(c.counts) {
                importMessage = "\(imported) \(leftOut)"
            } else {
                importMessage = imported
            }
            if let suggested = c.suggested_self_member_id { claimMemberId = suggested }
        } catch let e as ApiError where e.status == 409 && (e.detail?.hasPrefix("archive_already_imported") ?? false) {
            // The exact archive was already imported before — offer to re-import anyway rather
            // than just failing (the raw prefix is machine-checked, per Global Constraints).
            pendingBytes = archive
            duplicateImportOpen = true
        } catch {
            let m = friendlyError(error)
            if m.contains("passphrase_required") {
                importMessage = "This archive is passphrase-protected — enter its passphrase and import again."
            } else if m.contains("passphrase_incorrect") {
                importMessage = "That passphrase didn't match the archive."
            } else {
                importMessage = m.isEmpty ? "Import failed." : m
            }
        }
        busy = false
    }
}

/// The file goes when its share sheet closes, so this line outlives it (Android keeps the file and
/// shows Save and Share buttons instead).
private let SHARE_SHEET_CLOSED_HINT = " If you closed the share sheet without saving, download it again."

/// The deliberate step before readable health data leaves the app. `isProtected` changes what is agreed to.
private struct ExportConsent: View {
    let isProtected: Bool
    @Binding var checked: Bool

    var body: some View {
        let ack = isProtected ? DataPortabilityCopy.protectedAck : DataPortabilityCopy.plainAck
        let detail = isProtected ? DataPortabilityCopy.protectedAckDetail : DataPortabilityCopy.plainAckDetail
        Toggle(isOn: $checked) {
            VStack(alignment: .leading, spacing: 2) {
                Text(ack).font(.subheadline.weight(.semibold))
                Text(detail).font(.footnote).opacity(0.8)
            }
            .accessibilityElement(children: .ignore)
            .accessibilityLabel("\(ack) \(detail)")
        }
        .toggleStyle(CheckboxToggleStyle())
        .padding(12)
        .background(RoundedRectangle(cornerRadius: 12).fill(toneTint(checked ? .TEAL : .OCHRE)))
    }
}

/// What a failed archive/backup download says. These downloads are built
/// whole on the server before the first byte, so a large family's can outlast the connection or a
/// gateway; "Could not build the archive." left no way forward, when this page's "Large families"
/// section builds it in the background for download when ready. Said only when no answer came from
/// DossierMD and the caller has that section's Prepare buttons ([canPrepare]: editors only). The
/// rate-limit message passes through: the background route draws on the same hourly budget.
/// [artifact] is "archive" or "backup", the word on its Prepare button.
///
/// [passphraseSet]: the background build takes no passphrase (`ExportRequest` is `{kind}` only), so
/// "Prepare archive" makes a plain ZIP of everyone's decrypted records. Someone who asked for an
/// encrypted archive is told that instead of being sent there — pointed at it unwarned, they would
/// keep an unprotected copy believing it was protected. (A backup is always encrypted.)
func syncBuildFailureMessage(_ error: Error, _ artifact: String, canPrepare: Bool, passphraseSet: Bool) -> String {
    if error is RecentAuthCancelled {return RECENT_AUTH_ACTION_CANCELLED}
    let m = friendlyError(error)
    if m == RECENT_AUTH_UNAVAILABLE {return m}
    if m.hasPrefix("You can export") { return m }
    if let api = error as? ApiError, errorDetailCode(api) == "backup_too_large" { return EXPORT_JOB_BACKUP_TOO_LARGE_MESSAGE }
    if let api = error as? ApiError, api.status == 409 && api.detail == "export_authority_changed" {
        return friendlyWriteError(error, "Could not build the \(artifact).")
    }
    guard canPrepare, OfflinePolicy.isUnreachable(error) else { return "Could not build the \(artifact)." }
    if passphraseSet {
        return "Could not build the \(artifact). Try again on a faster connection — \u{201C}Prepare \(artifact)\u{201D} " +
            "under Large families can't add a passphrase."
    }
    return "Could not build the \(artifact). For a large family, use \u{201C}Prepare \(artifact)\u{201D} under " +
        "Large families below — it's built in the background and you download it when it's ready."
}

/// The body of the "Use mobile data?" prompt — the ONE definition of the copy the Android
/// `MobileDataConfirmDialog` (ui/Common.kt) states, kept here beside `downloadZip` (this file
/// already hosts the shared export helpers) so the wording can't drift between the gated
/// transfer sites: document upload, study upload, archive + backup download, archive import,
/// export-job download. [sizeBytes] nil = unknown; [verb] is "upload" or "download".
func mobileDataConfirmMessage(sizeBytes: Int64?, verb: String) -> String {
    guard let sizeBytes else {
        return "This \(verb) may be large and you've set sync to Wi-Fi only."
    }
    return "This \(verb) is \(formatBytes(sizeBytes)) and you've set sync to Wi-Fi only."
}

/// Puts the person's own journal words in a downloaded archive, then protects it when there is a
/// passphrase. Both on this phone: the server never sees either. Returns the note about days and words
/// that are not in it. An async function of no actor, so the work stays off the main thread.
func finishArchive(_ archive: inout ArchiveDownload, userId: String, passphrase: String?) async throws -> String? {
    let unopened = try addJournalWords(&archive.data, userId: userId)
    if let passphrase { try protectArchive(&archive.data, passphrase: passphrase) }
    let notes = [leftOutDaysNote(archive.unreadableDays), journalWordsNote(unopened)].compactMap { $0 }
    return notes.isEmpty ? nil : notes.joined(separator: " ")
}

/// Fetch a ZIP (portable archive, encrypted backup, or a ready export job), write it to a
/// temp file, and hand it to the system share/save sheet — the iOS twin of the Android
/// `downloadZip` (FileProvider + ACTION_SEND). Maps the 429 export rate-limit to a plain
/// sentence the callers surface verbatim.
///
/// A download that finishes while the app is inactive waits in memory for the app to be in front
/// again and for any other sheet to close, then opens the share sheet. The wait ends, and the bytes
/// go, when [ownerValid] does: an app lock, a sign-out, another family or leaving the page. No file
/// exists until the sheet can open.
@MainActor
func downloadZip(fileId: String, format: GeneratedFileFormat, tokens:TokenStore, ownerValid:()->Bool, scene: @MainActor () -> UIWindowScene? = activeScene, fetch: () async throws -> Data) async throws {
    let generation = LocalPHI.generation
    let sessionGeneration = tokens.refreshOwner()?.generation ?? -1
    guard ownerValid() else{throw RecentAuthCancelled()}
    let data: Data
    do {
        data = try await fetch()
    } catch let e as ApiError where e.status == 429 {
        // Export/backup is rate-limited (6/hour) — surface that plainly rather than a raw error.
        throw RepositoryError("You can export up to 6 times per hour — try again shortly.")
    }
    let dir = LocalPHI.exports
    let out = dir.appendingPathComponent(try safeFileName(fileId: fileId, safety: generatedFileSafety(format)))
    guard ownerValid() else{throw RecentAuthCancelled()}
    var presenter = sharePresenter(over: scene())
    while presenter == nil {
        try await Task.sleep(nanoseconds: 50_000_000)
        guard ownerValid() else{throw RecentAuthCancelled()}
        presenter = sharePresenter(over: scene())
    }
    guard let root = presenter else { return }
    // Nothing below suspends: the sheet opens over the scene just checked.
    do {
        try LocalPHI.write(data,to:out,generation:generation)
        guard ownerValid() else{throw RecentAuthCancelled()}
        try tokens.withSessionGeneration(sessionGeneration) {
            try LocalPHI.withGeneration(generation){presentFileShareSheet(url:out,over:root)}
        }
    }catch{try? FileManager.default.removeItem(at:out);throw error}
}

/// The only scene a file is shared over: an inactive one may be about to lock, and one that just
/// came back from the background may not have decided its lock yet ([AppFront]).
@MainActor
func activeScene() -> UIWindowScene? {
    guard AppFront.lockDecided else { return nil }
    return UIApplication.shared.connectedScenes.compactMap { $0 as? UIWindowScene }
        .first { $0.activationState == .foregroundActive }
}

/// What a share sheet can open over now, or nil while it has to wait: nothing is in front, or
/// something is open, the app lock included. A sheet opened on another (the password prompt, "Use
/// mobile data?") would go with it when that closes, unseen and with its file left behind.
@MainActor
func sharePresenter(over scene: UIWindowScene?) -> UIViewController? {
    guard !HiddenShell.hidden, FileShareSheet.opening == nil,
          let root = scene?.keyWindow?.rootViewController, root.presentedViewController == nil else { return nil }
    return root
}

/// The system share sheet, for everything the app shares. The lock screen would appear underneath it,
/// so each one is tracked (`OpenShareSheets`) and closes when the session locks or ends. SwiftUI's
/// `ShareLink` can't be closed, so the app never uses it.
class FileShareSheet: UIActivityViewController {
    /// The sheet on its way up: iOS sets `presentedViewController` for it only some time after
    /// `present`. A sheet that never comes up is let go by `dropIfRefused` or with its last reference.
    fileprivate(set) static weak var opening: FileShareSheet?
    /// A file made only for this sheet, deleted with it.
    fileprivate var file: URL?
    /// The text on this sheet, if any (`OpenShareSheets.close(holding:)`).
    var text: String?
    private var appeared = false
    private var ended = false

    /// UIKit ignores a dismissal while this sheet, or one it opened (Mail, Save to Files), is still on
    /// its way, so this asks again until the sheet is gone.
    func end() {
        ended = true
        if let file { try? FileManager.default.removeItem(at: file) }
        presentingViewController?.dismiss(animated: false)
        Task { [weak self] in
            try? await Task.sleep(nanoseconds: 200_000_000)
            if let self, self.presentingViewController != nil { self.end() }
        }
    }

    // A lock can come before UIKit has set `presentingViewController`.
    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        appeared = true
        if Self.opening === self { Self.opening = nil }
        if ended { end() }
    }

    // A sheet UIKit refused (another opened in the same moment) never reports that it is done, so its
    // file goes with it, or here when UIKit still holds on to the sheet.
    fileprivate func dropIfRefused() {
        guard !appeared, presentingViewController == nil, let file else { return }
        try? FileManager.default.removeItem(at: file)
        self.file = nil
        if Self.opening === self { Self.opening = nil }
        ended = true
    }

    deinit {
        if !appeared, let file { try? FileManager.default.removeItem(at: file) }
    }
}

/// Present the system share sheet for a file (the Intent.createChooser substitution). The file is
/// deleted when the sheet closes, never opens, or its session locks or ends.
@MainActor
func presentFileShareSheet(url: URL, over root: UIViewController) {
    let controller = FileShareSheet(activityItems: [url], applicationActivities: nil)
    controller.file = url
    controller.completionWithItemsHandler = { _, _, _, _ in
        try? FileManager.default.removeItem(at: url)
    }
    FileShareSheet.opening = controller
    present(shareSheet: controller, over: root)
    Task { [weak controller] in
        try? await Task.sleep(nanoseconds: 10_000_000_000)
        controller?.dropIfRefused()
    }
}

/// Present the system share sheet for text, or for a file its page keeps, over whatever is open now.
@MainActor
func presentShareSheet(_ item: Any, over scene: UIWindowScene?, excluding: [UIActivity.ActivityType] = []) {
    guard !HiddenShell.hidden, var top = scene?.keyWindow?.rootViewController else { return }
    while let presented = top.presentedViewController { top = presented }
    let controller = FileShareSheet(activityItems: [item], applicationActivities: nil)
    controller.text = item as? String
    controller.excludedActivityTypes = excluding
    present(shareSheet: controller, over: top)
}

/// Anchored as a centred popover on iPad (UIActivityViewController requires a source there).
@MainActor
private func present(shareSheet controller: FileShareSheet, over presenter: UIViewController) {
    OpenShareSheets.track(controller)
    if let popover = controller.popoverPresentationController {
        popover.sourceView = presenter.view
        popover.sourceRect = CGRect(x: presenter.view.bounds.midX, y: presenter.view.bounds.midY, width: 0, height: 0)
        popover.permittedArrowDirections = []
    }
    presenter.present(controller, animated: true)
}

/// What an archive import changed, or nil when nothing was: impossible dates (a future birth, a
/// death before birth) and relationships that contradict the family tree are left out, a schedule
/// can have an unknown time zone or be unreadable, and a copy's duplicate reminders stay off.
/// TWIN: web `lib/archiveImport.ts` ↔ Android `ui/Screens.kt` `importLeftOut`.
func importLeftOut(_ counts: [String: Int]) -> String? {
    let dates = counts["life_dates_skipped"] ?? 0
    let relationships = counts["relationships_skipped"] ?? 0
    var parts: [String] = []
    if dates > 0 { parts.append(dates == 1 ? "1 impossible date" : "\(dates) impossible dates") }
    if relationships > 0 {
        parts.append(
            relationships == 1
                ? "1 relationship that contradicts the family tree"
                : "\(relationships) relationships that contradict the family tree"
        )
    }
    var sentences = parts.isEmpty ? [] : ["Left out \(parts.joined(separator: " and "))."]
    let zones = counts["schedule_zones_dropped"] ?? 0
    let unreadable = counts["schedules_unreadable"] ?? 0
    let off = counts["duplicate_reminders_off"] ?? 0
    if zones > 0 {
        sentences.append(
            zones == 1
                ? "1 medication or supplement schedule had an unknown time zone. Check its reminder times."
                : "\(zones) medication or supplement schedules had an unknown time zone. Check their reminder times."
        )
    }
    if unreadable > 0 {
        sentences.append(
            unreadable == 1
                ? "1 medication or supplement schedule couldn't be read. Set its times and reminders again."
                : "\(unreadable) medication or supplement schedules couldn't be read. Set their times and reminders again."
        )
    }
    if off > 0 {
        sentences.append(
            off == 1
                ? "Reminders are off for 1 copied medication or supplement, because this family already gets the same ones."
                : "Reminders are off for \(off) copied medications or supplements, because this family already gets the same ones."
        )
    }
    return sentences.isEmpty ? nil : sentences.joined(separator: " ")
}

/// Counts in an import's result that say what was left out or changed, not what was added.
private let IMPORT_NOT_ITEMS: Set<String> = [
    "life_dates_skipped",
    "relationships_skipped",
    "schedule_zones_dropped",
    "schedules_unreadable",
    "duplicate_reminders_off",
    "record_document_links_dropped",
    "meal_photos_dropped_malware",
    "workout_values_dropped",
]

/// A finished background import in one line: how many items it added, then what it left out.
/// TWIN: web `lib/archiveImport.ts` ↔ Android `ui/Screens.kt` `importSummary`.
func importSummary(_ counts: [String: Int]) -> String {
    let items = counts.filter { !IMPORT_NOT_ITEMS.contains($0.key) }.values.reduce(0, +)
    let added = "Imported \(items) \(items == 1 ? "item" : "items")"
    return importLeftOut(counts).map { "\(added). \($0)" } ?? added
}
