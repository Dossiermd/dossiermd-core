import SwiftUI
import UniformTypeIdentifiers

// Port of android ui/ImportSection.kt. The Android SAF OpenDocument picker becomes an
// iOS `.fileImporter` with a security-scoped URL (vm.previewImport handles the scoped read).

/// The file-import format registry — the SEVEN parsers the backend actually ships
/// (`app/services/health_import.py` IMPORTERS), in the BACKEND's registry order (csv
/// first) — the same order as the Android twin (`android/.../ui/ImportSection.kt`
/// IMPORT_FORMATS), NOT the web picker's order (`web/src/pages/ImportDataPage.tsx`
/// FORMATS deliberately leads with Apple Health for discoverability).
///
/// Detection is SERVER-side (`detect_format`); clients carry label + filter only, never a
/// sniffing heuristic. That does NOT mean a client can't disagree with the parser: this
/// screen's format chip defaults to "csv" and always sends an explicit `format`, and the
/// server's `chosen = format or guess.format` lets an explicit value always win over
/// `detect_format`'s own guess — so a mis-chipped upload is parsed as whatever the chip
/// says, not what the server would have guessed (tracked as an issue).
let IMPORT_FORMATS: [(String, String)] = [
    ("csv", "Generic CSV"),
    ("apple_health", "Apple Health"),
    ("google_fit", "Google Fit (Takeout)"),
    ("libreview", "FreeStyle Libre (LibreView)"),
    ("dexcom", "Dexcom (Clarity)"),
    ("fitbit", "Fitbit (Takeout)"),
    ("garmin", "Garmin Connect"),
]

/// Per-format picker filter — the twin of the web `<input accept="…">` values and Android's
/// IMPORT_MIME_TYPES. `.data` is included on every entry because many cloud providers vend a
/// picked file with no better-typed UTType; it narrows the list without dead-ending it.
let IMPORT_CONTENT_TYPES: [String: [UTType]] = [
    "csv": [.commaSeparatedText, .plainText, .data],
    "apple_health": [.zip, .xml, .data],
    "google_fit": [.commaSeparatedText, .zip, .data],
    "libreview": [.commaSeparatedText, .plainText, .data],
    "dexcom": [.commaSeparatedText, .plainText, .data],
    "fitbit": [.zip, .json, .data],
    "garmin": [.commaSeparatedText, .zip, .data],
]

/// In-app import of a health-export file into a chosen person's record — server-side parsing,
/// same seven parsers as the web Import data page.
struct ImportFromFileCard: View {
    @ObservedObject var vm: MainViewModel
    let session: Session

    @ObservedObject private var activePerson = ActivePerson.shared
    @State private var fmt = "csv"
    @State private var pickerOpen = false
    @State private var cellularConfirmOpen = false
    @State private var pendingSize: Int64?
    @State private var pendingURL: URL?

    var body: some View {
        // The top-bar switcher is this page's one person picker: a second one in the card could
        // send the file to someone other than the person the page names. Android's
        // `ImportFromFileCard(choosePerson = false)` on its Import data page is the twin.
        let person = activePerson.memberId ?? session.selfMemberId
        SectionCard("Import from a file") {
            MutedText(
                "Upload a health export — Apple Health, Google Fit or Fitbit (Takeout), Garmin " +
                "Connect, Dexcom Clarity, FreeStyle Libre / LibreView, or a generic CSV. " +
                "Parsed on the server into your encrypted record."
            )
            ChipRow(options: IMPORT_FORMATS, selected: fmt) { fmt = $0 }
            if let message = vm.importMessage {
                Text(message)
                    .font(.subheadline)
                    .foregroundStyle(Color.brandPrimary)
            }
            Button {
                pickerOpen = true
            } label: {
                Text(vm.importing ? "Reading…" : "Choose a health export")
                    .frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(vm.importing || person == nil)
        }
        .fileImporter(
            isPresented: $pickerOpen,
            allowedContentTypes: IMPORT_CONTENT_TYPES[fmt] ?? [.data]
        ) { result in
            guard case .success(let url) = result, let person else { return }
            // "Sync only on Wi-Fi" — a multi-MB export on cellular asks first, exactly as
            // every other upload path does. Threshold: LARGE_TRANSFER_BYTES (5 MiB).
            let size = pickedSizeBytes([url])
            if shouldConfirmLargeTransfer(
                sizeBytes: size,
                wifiOnly: TokenStore().bgWifiOnly(),
                isMetered: NetworkStatus.shared.isExpensive
            ) {
                pendingSize = size
                pendingURL = url
                cellularConfirmOpen = true
            } else {
                vm.previewImport(session: session, memberId: person, fmt: fmt, url: url)
            }
        }
        .confirmDialog(
            "Use mobile data?",
            isPresented: $cellularConfirmOpen,
            message: mobileDataConfirmMessage(sizeBytes: pendingSize, verb: "upload"),
            confirmLabel: "Upload now",
            isDestructive: false
        ) {
            if let url = pendingURL, let person {
                vm.previewImport(session: session, memberId: person, fmt: fmt, url: url)
            }
            pendingURL = nil
        }
    }
}
