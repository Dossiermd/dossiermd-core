import SwiftUI
import UniformTypeIdentifiers

struct PreparedDocumentDownload {
    let bytes: Data
    let safety: FileSafety
    let filename: String
}
func prepareDocumentDownload(doc: DocumentOut, bytes: Data) throws -> PreparedDocumentDownload {
    let safety = classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES)))
    return PreparedDocumentDownload(bytes: bytes, safety: safety, filename: try safeFileName(fileId: doc.id, safety: safety))
}

// Twin: Android ui/DocumentDownload.kt. Saving an original is available to viewers too.
private struct DocumentDownloadFile: FileDocument {
    static var readableContentTypes: [UTType] { [.data] }
    let bytes: Data

    init(bytes: Data) { self.bytes = bytes }
    init(configuration: ReadConfiguration) throws {
        guard let bytes = configuration.file.regularFileContents else {
            throw CocoaError(.fileReadCorruptFile)
        }
        self.bytes = bytes
    }
    func fileWrapper(configuration: WriteConfiguration) throws -> FileWrapper {
        FileWrapper(regularFileWithContents: bytes)
    }
}

struct DocumentDownloadButton: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    // Background malware scan: a download waits for the check (even the uploader's local copy,
    // matching web and Android); a removed file is never offered one.
    var gate: ScanGate = .OPEN
    @State private var pending: PreparedDocumentDownload?
    @State private var exporting = false
    @State private var busy = false
    @State private var message: String?
    @State private var request: Task<Void, Never>?
    @State private var generation = UUID()

    var body: some View {
        VStack(alignment: .leading) {
            Button {
                guard !busy, isFileServable(doc.scan_status, fileAvailable: doc.file_available) else { return }
                busy = true
                message = nil
                let owner = generation
                let sessionOwner = repo.tokens.formEpoch()
                let phiGeneration = LocalPHI.documentsGeneration
                request = Task {
                    do {
                        let bytes = try await repo.api.documentContent(familyId, doc.id)
                        try Task.checkCancellation()
                        guard owner == generation, sessionOwner == repo.tokens.formEpoch() else { return }
                        // No original is handed on behind the app lock.
                        guard phiGeneration == LocalPHI.documentsGeneration else { throw KnownOfflineError(appLocked: true) }
                        pending = try prepareDocumentDownload(doc: doc, bytes: bytes)
                        exporting = true
                    } catch is CancellationError {
                        return
                    } catch {
                        guard owner == generation, sessionOwner == repo.tokens.formEpoch() else { return }
                        message = readFailureMessage(error, "Couldn't download this document. Try again.")
                        busy = false
                    }
                }
            } label: {
                Label(busy ? "Downloading…" : "Download", systemImage: "arrow.down.to.line")
            }
            .disabled(busy || gate != .OPEN || !isFileServable(doc.scan_status, fileAvailable: doc.file_available))
            .scanGated(gate)
            if let message { Text(message).font(.footnote) }
        }
        .fileExporter(
            isPresented: $exporting,
            document: pending.map { DocumentDownloadFile(bytes: $0.bytes) },
            contentType: pending.flatMap { UTType(mimeType: $0.safety.contentType) } ?? .data,
            defaultFilename: pending?.filename
        ) { result in
            pending = nil
            busy = false
            switch result {
            case .success: message = "Downloaded \(doc.displayName)"
            case .failure: message = "Couldn't download this document. Try again."
            }
        }
        .onChange(of: exporting) { _, presented in
            if !presented { pending = nil; busy = false }
        }
        .onChange(of: "\(ObjectIdentifier(repo))|\(repo.tokens.formEpoch())|\(familyId)|\(doc.id)|\(doc.scan_status ?? "")") { _, _ in
            generation = UUID(); request?.cancel(); pending = nil; exporting = false; busy = false
        }
        .onDisappear {
            generation = UUID()
            request?.cancel()
            pending = nil
            exporting = false
            busy = false
        }
    }
}
