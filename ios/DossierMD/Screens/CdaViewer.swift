import SwiftUI

// Port of android ui/CdaViewer.kt — inline HL7 CDA / NHS CDA (.cdax) narrative rendering.

/// Whether a document is an HL7 CDA / NHS CDA (.cdax) we render inline as narrative
/// (rather than a system download). Mirrors the web `viewerKind` CDA branch.
extension DocumentOut {
    func isCda() -> Bool {
        let ct = content_type.lowercased()
        return ct == "application/x-cdax" || filename.lowercased().hasSuffix(".cdax")
    }
}

// MARK: - Minimal XML tree (the DocumentBuilderFactory substitution)

/// Mixed content of an element, in document order (so narrative text keeps its order
/// around nested markup — the Kotlin `textContent` semantics).
private enum XmlPiece {
    case text(String)
    case node(XmlNode)
}

private final class XmlNode {
    let localName: String
    var pieces: [XmlPiece] = []

    init(localName: String) {
        self.localName = localName
    }

    var children: [XmlNode] {
        pieces.compactMap { if case .node(let n) = $0 { return n } else { return nil } }
    }

    /// Concatenated text of this element and all descendants, in document order —
    /// the DOM `textContent` twin.
    var textContent: String {
        pieces.map { piece in
            switch piece {
            case .text(let t): return t
            case .node(let n): return n.textContent
            }
        }
        .joined()
    }

    /// All descendant elements with the given local name (the
    /// `getElementsByTagNameNS("*", name)` twin).
    func descendants(_ name: String) -> [XmlNode] {
        var out: [XmlNode] = []
        for child in children {
            if child.localName == name { out.append(child) }
            out.append(contentsOf: child.descendants(name))
        }
        return out
    }
}

/// SAX → tiny DOM. Namespace-processed so element names arrive as local names; external
/// entity resolution stays off (the XXE hardening twin of the Kotlin factory flags).
private final class XmlTreeBuilder: NSObject, XMLParserDelegate {
    var root: XmlNode?
    private var stack: [XmlNode] = []
    var failed = false

    func parser(
        _ parser: XMLParser,
        didStartElement elementName: String,
        namespaceURI: String?,
        qualifiedName qName: String?,
        attributes attributeDict: [String: String] = [:]
    ) {
        let node = XmlNode(localName: elementName.lowercased())
        if root == nil { root = node }
        stack.last?.pieces.append(.node(node))
        stack.append(node)
    }

    func parser(
        _ parser: XMLParser,
        didEndElement elementName: String,
        namespaceURI: String?,
        qualifiedName qName: String?
    ) {
        if !stack.isEmpty { stack.removeLast() }
    }

    func parser(_ parser: XMLParser, foundCharacters string: String) {
        stack.last?.pieces.append(.text(string))
    }

    func parser(_ parser: XMLParser, foundCDATA CDATABlock: Data) {
        if let text = String(data: CDATABlock, encoding: .utf8) {
            stack.last?.pieces.append(.text(text))
        }
    }

    func parser(_ parser: XMLParser, parseErrorOccurred parseError: Error) {
        failed = true
    }
}

/// A CDA never needs a DTD, and without one no entity can be declared — so refusing any
/// `<!DOCTYPE`/`<!ENTITY` (any case) before parsing is the entity guard on every client, whatever
/// its parser supports. TWIN: web `hasXmlDeclarations` (`lib/documents.ts`) ↔ Android
/// `hasXmlDeclarations` (`ui/CdaViewer.kt`).
func hasXmlDeclarations(_ xml: String) -> Bool {
    xml.range(of: "<!DOCTYPE", options: .caseInsensitive) != nil
        || xml.range(of: "<!ENTITY", options: .caseInsensitive) != nil
}

/// The one text a CDA preview scans and parses: strict UTF-8 with one leading BOM dropped, or
/// nil — not UTF-8 (an ISO-8859-1 "5 µg" must not render with replacement characters), or
/// decoded to any U+0000, which is how a BOM-less UTF-16/UTF-32 file reads, its declarations
/// hidden between NULs from `hasXmlDeclarations` while libxml2, which sniffs the first bytes,
/// would read them. Nil is the "cannot be previewed, download it" fallback. TWIN: web
/// `decodeCdaText` (`lib/documents.ts`) ↔ Android `decodeCdaText` (`ui/CdaViewer.kt`).
func decodeCdaText(_ bytes: Data) -> String? {
    // The standard library's strict UTF-8, not Foundation's `String(data:encoding:)`, which on some
    // versions drops a leading BOM itself: the one removed below would then be a SECOND BOM, which
    // web and Android keep in the text.
    let malformed = transcode(bytes.makeIterator(), from: UTF8.self, to: UTF8.self, stoppingOnError: true) { _ in }
    guard !malformed else { return nil }
    var text = String(decoding: bytes, as: UTF8.self)
    if text.unicodeScalars.first == "\u{FEFF}" { text.unicodeScalars.removeFirst() }
    return text.unicodeScalars.contains("\u{0}") ? nil : text
}

/// Extract the human-readable narrative from a CDA document — title + each section's
/// title + narrative text. Returns nil if it isn't UTF-8 text (`decodeCdaText`), isn't a CDA
/// ClinicalDocument, won't parse, or declares a DOCTYPE/ENTITY (`hasXmlDeclarations`); external
/// entity resolution stays off too. Twin of the web `cdaToHtml` in `web/src/lib/documents.ts` /
/// Android `cdaToText`.
func cdaToText(_ bytes: Data) -> String? {
    // Decoded once and parsed from exactly that text, minus its own XML declaration, behind one
    // that names UTF-8: libxml2 picks the encoding from the first bytes and the declaration, so
    // these are the only ones it can choose, and no declared encoding can re-read the bytes into
    // a declaration the refusal never saw.
    guard var xml = decodeCdaText(bytes), !hasXmlDeclarations(xml) else { return nil }
    if xml.hasPrefix("<?xml"), let end = xml.range(of: "?>") { xml = String(xml[end.upperBound...]) }
    let parser = XMLParser(data: Data(("<?xml version=\"1.0\" encoding=\"UTF-8\"?>" + xml).utf8))
    parser.shouldProcessNamespaces = true
    parser.shouldResolveExternalEntities = false
    let builder = XmlTreeBuilder()
    parser.delegate = builder
    guard parser.parse(), !builder.failed, let root = builder.root else { return nil }
    guard root.localName == "clinicaldocument" else { return nil }

    var sb = ""
    for child in root.children where child.localName == "title" {
        let t = child.textContent.trimmingCharacters(in: .whitespacesAndNewlines)
        if !t.isEmpty { sb += t + "\n\n" }
    }
    for sec in root.descendants("section") {
        var title = ""
        var body = ""
        for c in sec.children {
            switch c.localName {
            case "title":
                title = c.textContent.trimmingCharacters(in: .whitespacesAndNewlines)
            case "text":
                body = c.textContent
                    .replacingOccurrences(of: "\\s+", with: " ", options: .regularExpression)
                    .trimmingCharacters(in: .whitespacesAndNewlines)
            default:
                break
            }
        }
        if !title.isEmpty { sb += title + "\n" }
        if !body.isEmpty { sb += body + "\n" }
        if !title.isEmpty || !body.isEmpty { sb += "\n" }
    }
    let out = sb.trimmingCharacters(in: .whitespacesAndNewlines)
    return out.isEmpty ? nil : out
}

private enum CdaState {
    case Loading
    case Ready(String)
    // The bytes never arrived — not the same as "won't parse", which is `onUnsupported`.
    case Failed
    case Unsupported
}

/// Inline CDA narrative viewer — the iOS mirror of the web CDA preview. Downloads the
/// decrypted bytes, parses the narrative off the main thread, and shows it scrollable.
/// If it can't be parsed as CDA it calls [onUnsupported] so the caller falls back to
/// the system download path; a fetch that failed shows "Couldn't load" with Retry instead.
/// Presented as a sheet by the caller.
struct CdaViewer: View {
    let repo: DossierMDRepository
    let familyId: String
    let doc: DocumentOut
    let onDismiss: () -> Void
    let onUnsupported: () -> Void

    @State private var state: CdaState = .Loading
    @State private var retry = 0

    var body: some View {
        NavigationStack {
            Group {
                switch state {
                case .Loading:
                    CenteredLoader()
                case .Failed:
                    // Twin: Android CdaViewer's `CdaState.Failed`.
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
        .task(id: "\(doc.id)|\(retry)") {
            state = .Loading
            // `try?` made a failed or cancelled fetch nil bytes, which parse to nothing: offline,
            // and even on closing the sheet mid-load, the caller's download fallback ran. Bounded
            // by the long-request deadline (a whole document); nil when the sheet left.
            guard let step = await loadDocumentPreview(
                read: { [repo, familyId, doc] in try await documentBytes(repo: repo, familyId: familyId, doc: doc) },
                decode: { (bytes: Data) -> String? in
                    guard classifyStoredFile(filename: doc.filename, declaredType: doc.content_type, head: Data(bytes.prefix(FILE_SIGNATURE_BYTES))).previewKind == "cda" else { return nil }
                    return cdaToText(bytes)
                }
            ) else { return }
            switch step {
            case .ready(let text): state = .Ready(text)
            case .unsupported: state = .Unsupported
            case .fetchFailed: state = .Failed
            }
        }
    }
}
