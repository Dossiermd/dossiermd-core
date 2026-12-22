import SwiftUI

// Port of android ui/DicomViewer.kt — the full-screen single-slice viewer and the
// scrollable series viewer over DicomDecoder (UI/DicomDecoder.swift). Presented via
// `.fullScreenCover` (the Kotlin `Dialog(usePlatformDefaultWidth = false)` substitution).

/// Whether a document is a DICOM image we should open with the in-app viewer
/// (rather than the system download). Mirrors the web's content-type check.
extension DocumentOut {
    func isDicom() -> Bool {
        let ct = content_type.lowercased()
        let name = filename.lowercased()
        return ct == "application/dicom" || ct == "image/dicom" ||
            name.hasSuffix(".dcm") || name.hasSuffix(".dicom")
    }
}

private enum SliceState {
    // Failed: the bytes never arrived (offline, a 5xx, the long-request deadline). Not Unsupported,
    // which is a decode result and hands the file to the download fallback.
    case Loading, Ready, Unsupported, Failed
}

/// Full-screen, zoomable single-slice DICOM viewer — the iOS mirror of opening one
/// DICOM in-app (the web app renders it inline via `lib/dicom.ts`). It downloads the
/// decrypted bytes through the authenticated content endpoint, decodes off the main
/// thread with [DicomDecoder], and shows a pinch-to-zoom / drag-to-pan image. If decode
/// returns nil (a compressed transfer syntax we can't handle), it calls [onUnsupported]
/// so the caller falls back to the system download path — only then: a fetch that failed
/// shows "Couldn't load" with Retry instead.
struct DicomViewer: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    let onDismiss: () -> Void
    let onUnsupported: () -> Void

    @State private var image: UIImage?
    @State private var state: SliceState = .Loading
    @State private var retry = 0

    var body: some View {
        ViewerScaffold(title: doc.displayName, onDismiss: onDismiss) {
            switch state {
            case .Loading:
                Loading()
            case .Unsupported:
                Unsupported()
            case .Failed:
                FetchFailed { retry += 1 }
            case .Ready:
                if let image {
                    ZoomableImage(bitmap: image, description: doc.displayName)
                }
            }
        }
        .task(id: "\(doc.id)|\(retry)") {
            state = .Loading
            // `try?` made a failed or cancelled fetch nil bytes, which decode to nothing: offline,
            // and even on closing the viewer mid-load, it said "unsupported" and started a
            // download. Bounded by the long-request deadline (a whole file), and nil when the
            // viewer left — then nothing here runs at all.
            guard let step = await loadDocumentPreview(
                read: { [repo, familyId, doc] in try await documentBytes(repo: repo, familyId: familyId, doc: doc) },
                decode: { (bytes: Data) -> UIImage? in
                    guard classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES))).previewKind == "dicom" else { return nil }
                    return DicomDecoder.decode(bytes)
                }
            ) else { return }
            switch step {
            case .ready(let bmp):
                image = bmp
                state = .Ready
            case .unsupported:
                state = .Unsupported
            case .fetchFailed:
                state = .Failed
            }
        }
    }
}

/// Full-screen, scrollable DICOM **series** viewer for a collection — the iOS mirror
/// of `web/src/components/DicomSeriesViewer.tsx`. Moves through a collection's slices
/// with a slider / arrows; each slice decodes on demand (and the chosen slice is cached).
/// Non-image sidecars (DICOMDIR/readme) are filtered out via [DicomDecoder.isViewableSlice];
/// a slice whose transfer syntax we can't decode shows a per-slice download fallback.
struct DicomSeriesViewer: View {
    let repo: DossierMDRepository
    let familyId: String
    let name: String
    let slices: [DocumentOut]
    let onDismiss: () -> Void
    let onDownload: (DocumentOut) -> Void

    @State private var index = 0
    // doc id -> decoded image (a stored-nil entry = decoded-but-unsupported).
    // Missing key = not loaded, or its fetch failed (never cached, so it is read again).
    @State private var cache: [String: UIImage?] = [:]
    @State private var state: SliceState = .Loading
    @State private var retry = 0

    // Only real image slices (drop DICOMDIR/readme/etc.).
    private var docs: [DocumentOut] {
        slices.filter { DicomDecoder.isViewableSlice($0.filename) }
    }

    var body: some View {
        let docs = self.docs
        let current = docs.indices.contains(index) ? docs[index] : nil

        ViewerScaffold(
            title: name,
            subtitle: docs.isEmpty ? "No images" : "\(index + 1) / \(docs.count)",
            onDismiss: onDismiss
        ) {
            if docs.isEmpty {
                Text("This collection has no viewable images.")
                    .foregroundStyle(.white)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                VStack(spacing: 0) {
                    ZStack {
                        switch state {
                        case .Loading:
                            Loading()
                        case .Ready:
                            if let current, let entry = cache[current.id], let img = entry {
                                ZoomableImage(bitmap: img, description: current.displayName)
                            }
                        case .Unsupported:
                            Unsupported(onDownload: current.map { d in { onDownload(d) } })
                        case .Failed:
                            FetchFailed { retry += 1 }
                        }
                    }
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    if let current {
                        Text(current.displayName)
                            .foregroundStyle(.white.opacity(0.7))
                            .font(.footnote)
                            .lineLimit(1)
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .padding(.horizontal, 16)
                    }
                    HStack(spacing: 4) {
                        Button {
                            if index > 0 { index -= 1 }
                        } label: {
                            Image(systemName: "chevron.left")
                                .foregroundStyle(.white)
                                .padding(8)
                        }
                        .disabled(index <= 0)
                        .accessibilityLabel("Previous slice")
                        Slider(
                            value: Binding(
                                get: { Double(index) },
                                set: { index = min(max(Int($0.rounded()), 0), docs.count - 1) }
                            ),
                            in: 0...Double(max(docs.count - 1, 1)),
                            step: 1
                        )
                        .accessibilityLabel("Slice")
                        .accessibilityValue("\(index + 1) of \(docs.count)")
                        Button {
                            if index < docs.count - 1 { index += 1 }
                        } label: {
                            Image(systemName: "chevron.right")
                                .foregroundStyle(.white)
                                .padding(8)
                        }
                        .disabled(index >= docs.count - 1)
                        .accessibilityLabel("Next slice")
                    }
                    .padding(.horizontal, 8)
                    .padding(.vertical, 4)
                }
            }
        }
        .task(id: "\(current?.id ?? "")|\(retry)") {
            guard let doc = current else { return }
            // Evict decoded slices outside a small window around the current one (current
            // ± 2), so scrolling a long series doesn't retain every bitmap forever.
            // Matches the web viewer.
            let keepIds = Set(
                ((index - 2)...(index + 2)).compactMap { i -> String? in
                    docs.indices.contains(i) ? docs[i].id : nil
                }
            )
            for key in cache.keys where !keepIds.contains(key) {
                cache.removeValue(forKey: key)
            }
            if let entry = cache[doc.id] {
                state = entry != nil ? .Ready : .Unsupported
                return
            }
            state = .Loading
            // A slice is a whole file (a CR/DX slice a whole radiograph): the long-request bound.
            // Moving to another slice or closing the viewer cancels it (nil: nothing changes).
            guard let step = await loadDocumentPreview(
                read: { [repo, familyId, doc] in try await documentBytes(repo: repo, familyId: familyId, doc: doc) },
                decode: { (bytes: Data) -> UIImage? in
                    guard classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES))).previewKind == "dicom" else { return nil }
                    return DicomDecoder.decode(bytes)
                }
            ) else { return }
            // A fetch failure is not cached: it used to be stored as "unsupported", so a slice that
            // failed once on a bad link stayed "can't be previewed" until it left the window.
            step.remember(in: &cache, as: doc.id)
            switch step {
            case .ready: state = .Ready
            case .unsupported: state = .Unsupported
            case .fetchFailed: state = .Failed
            }
        }
    }
}

// MARK: - Shared viewer chrome

/// Black full-bleed canvas with a top bar (title + close), shared by both viewers.
private struct ViewerScaffold<Content: View>: View {
    let title: String
    var subtitle: String? = nil
    let onDismiss: () -> Void
    @ViewBuilder let content: () -> Content

    init(
        title: String,
        subtitle: String? = nil,
        onDismiss: @escaping () -> Void,
        @ViewBuilder content: @escaping () -> Content
    ) {
        self.title = title
        self.subtitle = subtitle
        self.onDismiss = onDismiss
        self.content = content
    }

    var body: some View {
        ZStack {
            Color.black.ignoresSafeArea()
            VStack(spacing: 0) {
                HStack(alignment: .center) {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(title)
                            .foregroundStyle(.white)
                            .font(.headline)
                            .lineLimit(1)
                        if let subtitle {
                            Text(subtitle)
                                .foregroundStyle(.white.opacity(0.7))
                                .font(.footnote)
                        }
                    }
                    .padding(.leading, 8)
                    .frame(maxWidth: .infinity, alignment: .leading)
                    Button(action: onDismiss) {
                        Image(systemName: "xmark")
                            .foregroundStyle(.white)
                            .padding(8)
                    }
                    .accessibilityLabel("Close")
                }
                .padding(.horizontal, 8)
                .padding(.vertical, 4)
                content()
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .preferredColorScheme(.dark)
    }
}

private struct Loading: View {
    var body: some View {
        ProgressView()
            .tint(.white)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// The bytes never arrived. Twin of Android `FetchFailed` (ui/DicomViewer.kt).
private struct FetchFailed: View {
    let onRetry: () -> Void

    var body: some View {
        VStack(spacing: 12) {
            Text("Couldn't load this slice.")
                .foregroundStyle(.white)
                .font(.body)
                .multilineTextAlignment(.center)
            Button("Retry") { retryRead { onRetry() } }
                .foregroundStyle(.white)
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

private struct Unsupported: View {
    var onDownload: (() -> Void)? = nil

    var body: some View {
        VStack(spacing: 4) {
            Text("This slice can't be previewed in-app.")
                .foregroundStyle(.white)
                .font(.body)
                .multilineTextAlignment(.center)
            Text("It uses a compressed format we can't decode here yet — download it to view.")
                .foregroundStyle(.white.opacity(0.7))
                .font(.footnote)
                .multilineTextAlignment(.center)
            if let onDownload {
                Button(action: onDownload) {
                    Label("Download slice", systemImage: "arrow.down.circle")
                        .foregroundStyle(.white)
                }
                .padding(.top, 12)
            }
        }
        .padding(24)
        .frame(maxWidth: .infinity, maxHeight: .infinity)
    }
}

/// Pinch-to-zoom + drag-to-pan image on a black background.
private struct ZoomableImage: View {
    let bitmap: UIImage
    let description: String

    @State private var scale: CGFloat = 1
    @State private var anchorScale: CGFloat = 1
    @State private var offset: CGSize = .zero
    @State private var anchorOffset: CGSize = .zero

    var body: some View {
        let magnify = MagnificationGesture()
            .onChanged { value in
                scale = min(max(anchorScale * value, 1), 6)
                if scale <= 1 {
                    offset = .zero
                    anchorOffset = .zero
                }
            }
            .onEnded { _ in
                anchorScale = scale
            }
        let pan = DragGesture()
            .onChanged { value in
                if scale > 1 {
                    offset = CGSize(
                        width: anchorOffset.width + value.translation.width,
                        height: anchorOffset.height + value.translation.height
                    )
                }
            }
            .onEnded { _ in
                anchorOffset = offset
            }

        Image(uiImage: bitmap)
            .resizable()
            .scaledToFit()
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .scaleEffect(scale)
            .offset(offset)
            .gesture(SimultaneousGesture(magnify, pan))
            // Reset transform when the displayed bitmap changes (scrolling the series).
            .onChange(of: bitmap) { _, _ in
                scale = 1
                anchorScale = 1
                offset = .zero
                anchorOffset = .zero
            }
            .accessibilityLabel(description)
    }
}
