import SwiftUI

// Port of android ui/EmailViewer.kt — an .eml document rendered in-app as its key headers +
// plain-text body (the parseEmail twin, UI/EmailPreview.swift), instead of handing the file to
// Quick Look, which has no email renderer. Modelled on Screens/CdaViewer.swift.

/// Whether a document is an email we render inline. Mirrors the web `viewerKind` "email" branch
/// (message/rfc822, or a .eml name).
extension DocumentOut {
    func isEmail() -> Bool {
        content_type.lowercased() == "message/rfc822" || filename.lowercased().hasSuffix(".eml")
    }
}

private enum EmailState {
    case Loading
    case Ready(String)
    case Failed
    case Unsupported
}

/// Inline email viewer using the same bounded read and cancellation handling as CdaViewer.
/// A failed fetch stays open with Retry; only unsupported bytes use the download fallback.
struct EmailViewer: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    let onDismiss: () -> Void
    let onUnsupported: () -> Void

    @State private var state: EmailState = .Loading
    @State private var retry = 0

    var body: some View {
        NavigationStack {
            Group {
                switch state {
                case .Loading:
                    CenteredLoader()
                case .Failed:
                    VStack(spacing: 12) {
                        Text("Couldn't load this document.")
                            .font(.subheadline)
                        Button("Retry") { retryRead { retry += 1 } }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                case .Unsupported:
                    VStack { Text(UNSUPPORTED_PREVIEW_COPY)
                        Button("Save or share original", action: onUnsupported).disabled(!isFileServable(doc.scan_status, fileAvailable: doc.file_available)) }
                case .Ready(let text):
                    ScrollView {
                        ContentColumn {
                            Text(text)
                                .font(.subheadline)
                                .textSelection(.enabled)
                                .frame(maxWidth: .infinity, alignment: .leading)
                                .padding(16)
                        }
                    }
                }
            }
            .background(Color.brandBackground)
            .navigationTitle(doc.displayName)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close", action: onDismiss)
                }
            }
        }
        .presentationDetents([.medium, .large])
        .task(id: "\(repo.tokens.refreshOwner()?.generation ?? -1)|\(familyId)|\(doc.id)|\(retry)") {
            state = .Loading
            let owner = repo.tokens.refreshOwner()?.generation
            switch await boundedRead(DOCUMENT_PREVIEW_DEADLINE, { [repo, familyId, doc] in
                try await documentBytes(repo: repo, familyId: familyId, doc: doc)
            }) {
            case .cancelled: return
            case .failed:
                guard repo.tokens.refreshOwner()?.generation == owner, !Task.isCancelled else { return }
                state = .Failed
            case .loaded(let bytes):
                guard repo.tokens.refreshOwner()?.generation == owner, !Task.isCancelled else { return }
                guard classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES))).previewKind == "email" else { state = .Unsupported; return }
                // Detached decoding must be cancelled explicitly when this view's task ends.
                let decoder = Task.detached(priority: .userInitiated) {
                    let email = try parseEmailChecked(String(decoding: bytes, as: UTF8.self), checkCancellation: { try Task.checkCancellation() })
                    return emailPreviewText(email)
                }
                do {
                    let text = try await withTaskCancellationHandler(operation: {
                        try await decoder.value
                    }, onCancel: { decoder.cancel() })
                    try Task.checkCancellation()
                    guard repo.tokens.refreshOwner()?.generation == owner else { return }
                    if text.isEmpty { state = .Unsupported } else { state = .Ready(text) }
                } catch is CancellationError { return }
                catch {
                    guard repo.tokens.refreshOwner()?.generation == owner, !Task.isCancelled else { return }
                    state = .Failed
                }
            }
        }
    }
}
