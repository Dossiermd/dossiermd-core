import PhotosUI
import SwiftUI
import UniformTypeIdentifiers

// Port of android ui/UploadDialog.kt — the document + collection upload form dialogs.
// Platform substitutions: SAF GetContent → .fileImporter; TakePicture/ML Kit document
// scanner → PhotosPicker (the system photo library, which includes camera captures).

private let DOC_TYPES: [(String, String)] = [
    "email", "other", "letter", "lab_report", "imaging", "prescription",
    "vaccination_record", "discharge_summary", "sleep_study", "insurance",
].map { ($0, prettyDocumentType($0)) }

/// Total byte size of the picked file(s), or nil if ANY of them can't be sized — which
/// `shouldConfirmLargeTransfer` treats as large, so an unknown size still prompts. (The
/// Android twin reads `OpenableColumns.SIZE` off the content resolver; a picker URL is
/// security-scoped here, so access is opened for the stat and closed again.)
///
/// Shared by every upload site (document, study/collection, onboarding), so there is ONE
/// definition of "how big is this?" — hence internal rather than file-private.
func pickedSizeBytes(_ urls: [URL]) -> Int64? {
    var total: Int64 = 0
    for url in urls {
        let scoped = url.startAccessingSecurityScopedResource()
        defer { if scoped { url.stopAccessingSecurityScopedResource() } }
        guard
            let attrs = try? FileManager.default.attributesOfItem(atPath: url.path),
            let size = attrs[.size] as? NSNumber
        else { return nil }
        total += size.int64Value
    }
    return total
}

/// The frozen non-file fields of one document upload attempt. The password is held
/// only in the mounted attempt — never in saved state, the vault or the queue.
/// TWIN: Android ui/MainViewModel.kt DocumentUploadFields.
struct DocumentUploadFields: Codable, Equatable, Sendable {
    var member_id: String
    var document_type: String
    var document_date: String? = nil
    var password: String? = nil
    var display_name: String? = nil
}

/// The frozen non-file fields of one collection ("study") upload attempt.
/// TWIN: Android ui/MainViewModel.kt CollectionUploadFields.
struct CollectionUploadFields: Codable, Equatable, Sendable {
    var member_id: String
    var name: String
    var document_type: String
    var collection_date: String? = nil
}

/// Reads one picked file into an immutable upload part: copied bytes, the file's
/// name and type. A failed read throws BEFORE any HTTP, so it never starts a send, rotates a key
/// or claims an upload. TWIN: Android ui/UploadDialog.kt readUploadPart.
func readUploadPart(_ url: URL, field: String) throws -> WriteUploadPart {
    let (name, mime, bytes) = try MainViewModel.readPickedFile(url)
    return WriteUploadPart(fieldName: field, filename: name, contentType: mime ?? "application/octet-stream", bytes: bytes)
}

/// Reads the picked files off the main actor, stopping before the next file once the caller is
/// cancelled: a detached task does not inherit that on its own.
func readUploadParts(
    _ urls: [URL], field: String,
    read: @escaping @Sendable (URL, String) throws -> WriteUploadPart = { try readUploadPart($0, field: $1) }
) async throws -> [WriteUploadPart] {
    let reading = Task.detached(priority: .userInitiated) { () throws -> [WriteUploadPart] in
        var parts: [WriteUploadPart] = []
        for url in urls {
            try Task.checkCancellation()
            parts.append(try read(url, field))
        }
        return parts
    }
    return try await withTaskCancellationHandler {
        try await reading.value
    } onCancel: {
        reading.cancel()
    }
}

/// One frozen upload attempt: a retained attempt keeps its key and capture time (a Retry or a
/// password correction resends under the same key); a new one takes the submit's fresh key.
/// TWIN: Android ui/UploadDialog.kt uploadSnapshot.
func uploadSnapshot<B: Encodable>(_ submit: CreateSubmit, owner: WriteOwner, fields: B, parts: [WriteUploadPart]) throws -> WriteSnapshot {
    WriteSnapshot(owner: owner,
        bodyJson: try captureBodyJson(fields),
        key: submit.snapshot?.key ?? submit.key,
        capturedAtEpochMs: submit.snapshot?.capturedAtEpochMs ?? RetryClock.system.wallMs(),
        upload: WriteUpload(parts: parts))
}

/// Pick a file or a photo, choose member + type, and upload.
///
/// Password-protected files (PDF/Office/encrypted zip) are handled like the web
/// UploadDocumentDialog: the chosen file is held, and if the server replies that a
/// password is required (or wrong), a password field appears and the upload retries
/// — the password is used once and never stored.
///
/// One canonical keyed attempt (``CreateSubmit`` + ``runFormWrite``). Upload freezes
/// the picked bytes and every field; a lost answer locks them with Retry of the same bytes and
/// key; a definite password refusal unlocks the password (and file) for a correction under the
/// same key; only a verified answer closes the sheet. TWIN: web UploadDocumentDialog / Android
/// UploadDocumentDialog.
struct UploadDocumentDialog: View {
    let members: [MemberDto]
    let defaultMemberId: String?
    let onDismiss: () -> Void
    /// Sends one frozen attempt (its parts, fields and key); the host maps it to the view model.
    let onUpload: (_ snapshot: WriteSnapshot) async -> UploadOutcome

    /// Whose sheet this is, kept from when it opened: a family switch under an open sheet re-renders
    /// it, and the file chosen for one family must never be sent to the next.
    @State private var owner: WriteOwner
    @State private var memberId: String
    @State private var type = "other"
    @State private var date = ""
    @State private var docName = ""
    // Selected file/photo, held until the user taps Upload (so we can re-try with a
    // password without re-picking).
    @State private var pickedURL: URL?
    @State private var pickedLabel: String?
    // Password retry state — mirrors the web flow.
    @State private var needsPassword = false
    @UntilLock private var password = ""
    @State private var pwError: String?
    @State private var reading = false
    @State private var filePickerOpen = false
    @State private var photoItem: PhotosPickerItem?
    @State private var photoTask: Task<Void, Never>?
    @State private var pickedPhotoURL: URL?
    // "Sync only on Wi-Fi" (Data & background settings) — a large upload on mobile data asks
    // first. The picked file's size is held while the prompt is up so it can state it.
    @State private var cellularConfirmOpen = false
    @State private var pendingSize: Int64?
    // The upload in flight, so leaving the sheet cancels it and frees the one upload claim at
    // once instead of holding it for the 5-minute upload budget. Twin: Android `UploadSheetExit`.
    @State private var uploadTask: Task<Void, Never>?
    // The canonical keyed attempt: its key, frozen snapshot, phase and recovery copy.
    @State private var submit = CreateSubmit()
    // Why the picked file could not be read, shown in the sheet. Twin: Android `transferError`.
    @State private var transferError: String?

    init(
        members: [MemberDto],
        defaultMemberId: String?,
        owner: WriteOwner,
        onDismiss: @escaping () -> Void,
        onUpload: @escaping (_ snapshot: WriteSnapshot) async -> UploadOutcome
    ) {
        self.members = members
        self.defaultMemberId = defaultMemberId
        self.onDismiss = onDismiss
        self.onUpload = onUpload
        self._owner = State(initialValue: owner)
        self._memberId = State(initialValue: defaultMemberId ?? members.first?.id ?? "")
    }

    private var locked: Bool { reading || submit.editsLocked }
    private var busy: Bool { reading || submit.saving }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        if !members.isEmpty {
                            MutedText("For")
                            ChipRow(options: members.map { ($0.id, $0.display_name) }, selected: memberId) {
                                if !locked { memberId = $0 }
                            }
                            .disabled(locked)
                        }
                        MutedText("Type")
                        ChipRow(options: DOC_TYPES, selected: type) { if !locked { type = $0 } }
                            .disabled(locked)
                        DateField("Date on the document (optional)", value: date) { if !locked { date = $0 } }
                            .disabled(locked)
                        PhotosPicker(selection: $photoItem, matching: .images) {
                            Text("Choose a photo")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.brandProminent)
                        .disabled(locked)
                        Button {
                            filePickerOpen = true
                        } label: {
                            Text("Choose a file")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(locked)
                        if let pickedLabel {
                            MutedText("Ready to upload: \(pickedLabel)")
                        }
                        Field("Name (optional)", text: $docName)
                            .disabled(locked)
                            .accessibilityHint("For example, Sleep test results. Leave it blank to use the file name.")
                            .onChange(of: docName) { _, value in
                                if value.count > 400 { docName = String(value.prefix(400)) }
                            }
                        MutedText("For example, Sleep test results. Leave it blank to use the file name.")
                        if needsPassword {
                            MutedText(
                                "This file is password-protected. We'll unlock it once and store it " +
                                "unlocked — your password isn't saved."
                            )
                            VStack(alignment: .leading, spacing: 4) {
                                Text("Document password")
                                    .font(.caption)
                                    .foregroundStyle(Color.brandMutedFg)
                                SecureField("Document password", text: $password)
                                    .disabled(locked)
                                    .padding(.horizontal, 12)
                                    .padding(.vertical, 10)
                                    .background(RoundedRectangle(cornerRadius: 12).fill(Color.brandCard))
                                    .overlay(
                                        RoundedRectangle(cornerRadius: 12)
                                            .stroke(
                                                pwError != nil ? Color.brandDestructive : Color.brandBorder,
                                                lineWidth: 1
                                            )
                                    )
                            }
                            if let pwError {
                                Text(pwError)
                                    .font(.footnote)
                                    .foregroundStyle(Color.brandDestructive)
                            }
                        }
                        if let transferError {
                            Text(transferError)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                        FormActionMessage(error: submit.error,
                            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Upload document")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") {
                        // A send stopped mid-flight may still have been stored: the attempt
                        // becomes UNKNOWN (its late answer ignored) — canonical in-flight rule.
                        submit.parkForPersonSwitch()
                        uploadTask?.cancel()
                        onDismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(busy ? "Uploading…" : (needsPassword ? "Unlock & upload" : "Upload")) {
                        doUpload()
                    }
                    .fontWeight(.semibold)
                    .disabled(
                        pickedURL == nil || locked ||
                            (needsPassword &&
                                password.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    )
                }
            }
        }
        .presentationDetents([.medium, .large])
        // A swipe down leaves without Close.
        .onDisappear {
            submit.parkForPersonSwitch()
            uploadTask?.cancel()
            photoTask?.cancel()
            clearPickedPhoto()
        }
        .fileImporter(
            isPresented: $filePickerOpen,
            allowedContentTypes: [.item],
            allowsMultipleSelection: false
        ) { result in
            if case .success(let urls) = result, let url = urls.first {
                selectFile(url, "Selected file")
            }
        }
        .onChange(of: photoItem) { _, item in
            guard let item else { return }
            let generation = LocalPHI.generation
            photoTask?.cancel()
            photoTask = Task {
                if let data = try? await item.loadTransferable(type: Data.self) {
                    guard !Task.isCancelled else { return }
                    let ext = item.supportedContentTypes.first?.preferredFilenameExtension ?? "jpg"
                    let url = LocalPHI.pickedPhotos
                        .appendingPathComponent("photo_\(UUID().uuidString).\(ext)")
                    do {
                        try LocalPHI.write(data, to: url, generation: generation)
                        selectFile(url, "Photo")
                        pickedPhotoURL = url
                    } catch { transferError = "Couldn't read this photo." }
                }
                photoItem = nil
            }
        }
        // "Use mobile data?" — confirming uploads unchanged; cancelling closes the prompt and
        // nothing is queued or deferred.
        .confirmDialog(
            "Use mobile data?",
            isPresented: $cellularConfirmOpen,
            message: mobileDataConfirmMessage(sizeBytes: pendingSize, verb: "upload"),
            confirmLabel: "Upload now",
            isDestructive: false
        ) {
            doUpload(skipCellularCheck: true)
        }
    }

    private func selectFile(_ url: URL, _ label: String) {
        guard !locked else { return }
        clearPickedPhoto()
        pickedURL = url
        pickedLabel = label
        transferError = nil
        // A freshly chosen file may not be protected — reset the password prompt.
        needsPassword = false
        password = ""
        pwError = nil
    }

    private func clearPickedPhoto() {
        if let url = pickedPhotoURL { try? FileManager.default.removeItem(at: url) }
        pickedPhotoURL = nil
    }

    /// Tap handler: ask before spending mobile data on a big upload, then freeze the file's bytes
    /// and every field ONCE (the Android twin's `requestUpload` + `doUpload` pair).
    private func doUpload(skipCellularCheck: Bool = false) {
        guard let url = pickedURL, !locked else { return }
        if !skipCellularCheck {
            let size = pickedSizeBytes([url])
            if shouldConfirmLargeTransfer(
                sizeBytes: size,
                wifiOnly: TokenStore().bgWifiOnly(),
                isMetered: NetworkStatus.shared.isExpensive
            ) {
                pendingSize = size
                cellularConfirmOpen = true
                return
            }
        }
        reading = true
        pwError = nil
        transferError = nil
        let fields = DocumentUploadFields(member_id: memberId, document_type: type,
            document_date: date.isEmpty ? nil : date, password: password.isEmpty ? nil : password,
            display_name: docName.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                ? nil : docName.trimmingCharacters(in: .whitespacesAndNewlines))
        uploadTask = Task { @MainActor in
            // Off the main actor: a picked file can be a long scan or a video. The bytes are read
            // ONCE, here; Retry resends this snapshot, never the picker's URL.
            let part = try? await readUploadParts([url], field: "file").first
            reading = false
            guard !Task.isCancelled else { return }
            guard let part, let proposal = try? uploadSnapshot(submit, owner: owner, fields: fields, parts: [part]) else {
                transferError = "We couldn't read that file. Choose it again."
                return
            }
            dispatch(proposal)
        }
    }

    /// Sends (or resends) the frozen attempt. A retry is the same snapshot: same bytes, same key.
    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        uploadTask = Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                switch await onUpload(snapshot) {
                case .Success: return .SYNCED
                case .PasswordRequired: throw LocalWriteRefusal(message: Self.passwordRequired)
                case .PasswordIncorrect: throw LocalWriteRefusal(message: Self.passwordIncorrect)
                case .Failed(let message, let cause): throw cause ?? LocalWriteRefusal(message: message)
                }
            }
            guard submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            // A definite password refusal unlocks the password field for a correction under the
            // same key (the Android twin sets these inside its sender).
            switch (result.error as? LocalWriteRefusal)?.message ?? "" {
            case Self.passwordRequired: needsPassword = true
            case Self.passwordIncorrect: needsPassword = true; pwError = Self.passwordIncorrect
            default: break
            }
            if result.outcome != nil && result.error == nil { onDismiss() }
        }
    }

    // TWIN: Android ui/UploadDialog.kt UploadDocumentDialog's two password refusals.
    private static let passwordRequired = "This file is password-protected. Enter its password."
    private static let passwordIncorrect = "Incorrect password — please try again."
}

/// Upload a folder/zip of files as one collection ("study") — e.g. DICOM slices.
/// Mirrors the web UploadCollectionDialog: pick many files OR a single .zip.
/// One canonical keyed attempt, as ``UploadDocumentDialog`` — the files' bytes and
/// the person/name/type/date freeze on Upload; a lost answer locks them with Retry of the same
/// study and key. TWIN: web UploadCollectionDialog / Android UploadCollectionDialog.
struct UploadCollectionDialog: View {
    let members: [MemberDto]
    let defaultMemberId: String?
    let onDismiss: () -> Void
    /// Sends one frozen attempt (its parts, fields and key); the host maps it to the view model.
    let onUpload: (_ snapshot: WriteSnapshot) async -> UploadOutcome

    /// Whose sheet this is, kept from when it opened: a family switch under an open sheet re-renders
    /// it, and the file chosen for one family must never be sent to the next.
    @State private var owner: WriteOwner
    @State private var memberId: String
    @State private var name = ""
    @State private var type = "imaging"
    @State private var date = ""
    @State private var urls: [URL] = []
    @State private var reading = false
    @State private var pickerOpen = false
    // "Sync only on Wi-Fi" (Data & background settings) — a study is the biggest upload the
    // app has, so a large one on mobile data asks first.
    @State private var cellularConfirmOpen = false
    @State private var pendingSize: Int64?
    // The upload in flight, cancelled when the sheet goes away (as UploadDocumentDialog).
    @State private var uploadTask: Task<Void, Never>?
    @State private var submit = CreateSubmit()
    @State private var transferError: String?

    init(
        members: [MemberDto],
        defaultMemberId: String?,
        owner: WriteOwner,
        onDismiss: @escaping () -> Void,
        onUpload: @escaping (_ snapshot: WriteSnapshot) async -> UploadOutcome
    ) {
        self.members = members
        self.defaultMemberId = defaultMemberId
        self.onDismiss = onDismiss
        self.onUpload = onUpload
        self._owner = State(initialValue: owner)
        self._memberId = State(initialValue: defaultMemberId ?? members.first?.id ?? "")
    }

    private var locked: Bool { reading || submit.editsLocked }
    private var busy: Bool { reading || submit.saving }

    var body: some View {
        NavigationStack {
            ScrollView {
                ContentColumn {
                    VStack(alignment: .leading, spacing: 8) {
                        MutedText(
                            "Pick the files of a scan (e.g. DICOM slices) or a .zip — they're kept " +
                            "together as one study and encrypted before they're stored."
                        )
                        Button {
                            pickerOpen = true
                        } label: {
                            Text("Choose files or a .zip")
                                .frame(maxWidth: .infinity)
                        }
                        .buttonStyle(.bordered)
                        .disabled(locked)
                        if !urls.isEmpty {
                            MutedText("\(urls.count) file\(urls.count == 1 ? "" : "s") selected")
                        }
                        Field("Study name (e.g. Brain MRI 2024)", text: $name)
                            .disabled(locked)
                        if !members.isEmpty {
                            MutedText("For")
                            ChipRow(options: members.map { ($0.id, $0.display_name) }, selected: memberId) {
                                if !locked { memberId = $0 }
                            }
                            .disabled(locked)
                        }
                        MutedText("Type")
                        ChipRow(options: DOC_TYPES, selected: type) { if !locked { type = $0 } }
                            .disabled(locked)
                        DateField("Scan date (optional)", value: date) { if !locked { date = $0 } }
                            .disabled(locked)
                        if let transferError {
                            Text(transferError)
                                .font(.footnote)
                                .foregroundStyle(Color.brandDestructive)
                        }
                        FormActionMessage(error: submit.error,
                            onRetry: submit.canRetry ? { if let snapshot = submit.snapshot { dispatch(snapshot) } } : nil,
                            retryEnabled: !submit.saving, failureRevision: submit.failureRevision,
                            onStartNewAfterReview: submit.phase == .PARKED ? { submit.startNewAfterReview() } : nil)
                    }
                    .padding(16)
                }
            }
            .background(Color.brandBackground)
            .navigationTitle("Upload a scan or folder")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") {
                        submit.parkForPersonSwitch()
                        uploadTask?.cancel()
                        onDismiss()
                    }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button(
                        busy
                            ? "Uploading…"
                            : "Upload \(urls.isEmpty ? "study" : "\(urls.count) file\(urls.count == 1 ? "" : "s")")"
                    ) {
                        doUpload()
                    }
                    .fontWeight(.semibold)
                    .disabled(
                        urls.isEmpty || locked || memberId.isEmpty ||
                            name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
                    )
                }
            }
        }
        .presentationDetents([.medium, .large])
        // A swipe down leaves without Close.
        .onDisappear { submit.parkForPersonSwitch(); uploadTask?.cancel() }
        // Many files (e.g. a scan folder's slices) or a single .zip; the server unpacks
        // a zip into the same collection.
        .fileImporter(
            isPresented: $pickerOpen,
            allowedContentTypes: [.item],
            allowsMultipleSelection: true
        ) { result in
            if case .success(let picked) = result, !picked.isEmpty, !locked {
                urls = picked
                transferError = nil
            }
        }
        // "Use mobile data?" — confirming uploads unchanged; cancelling closes the prompt and
        // nothing is queued or deferred.
        .confirmDialog(
            "Use mobile data?",
            isPresented: $cellularConfirmOpen,
            message: mobileDataConfirmMessage(sizeBytes: pendingSize, verb: "upload"),
            confirmLabel: "Upload now",
            isDestructive: false
        ) {
            doUpload(skipCellularCheck: true)
        }
    }

    /// Ask before spending mobile data on a big study upload, then freeze every file's bytes and
    /// the fields ONCE.
    private func doUpload(skipCellularCheck: Bool = false) {
        guard !locked else { return }
        if !skipCellularCheck {
            // A study can be hundreds of slices — one `stat` each, summed; if any of them
            // can't be sized the total is unknown, which prompts.
            let size = pickedSizeBytes(urls)
            if shouldConfirmLargeTransfer(
                sizeBytes: size,
                wifiOnly: TokenStore().bgWifiOnly(),
                isMetered: NetworkStatus.shared.isExpensive
            ) {
                pendingSize = size
                cellularConfirmOpen = true
                return
            }
        }
        reading = true
        transferError = nil
        let picked = urls
        let fields = CollectionUploadFields(member_id: memberId,
            name: name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty ? "Untitled" : name,
            document_type: type, collection_date: date.isEmpty ? nil : date)
        uploadTask = Task { @MainActor in
            // Off the main actor — a study is often hundreds of slices.
            let parts = try? await readUploadParts(picked, field: "files")
            reading = false
            guard !Task.isCancelled else { return }
            guard let parts, let proposal = try? uploadSnapshot(submit, owner: owner, fields: fields, parts: parts) else {
                transferError = "We couldn't read those files. Choose them again."
                return
            }
            dispatch(proposal)
        }
    }

    private func dispatch(_ proposal: WriteSnapshot) {
        guard let frozen = submit.begin(snapshot: proposal) else { return }
        let attempt = submit.attempt
        uploadTask = Task { @MainActor in
            let result = await runFormWrite(snapshot: frozen) { snapshot in
                switch await onUpload(snapshot) {
                case .Success: return .SYNCED
                case .PasswordRequired, .PasswordIncorrect:
                    throw LocalWriteRefusal(message: "This collection could not be unlocked. Upload its files individually to enter a password.")
                case .Failed(let message, let cause): throw cause ?? LocalWriteRefusal(message: message)
                }
            }
            guard submit.settle(frozen: frozen, attempt: attempt, result: result) else { return }
            if result.outcome != nil && result.error == nil { onDismiss() }
        }
    }
}
