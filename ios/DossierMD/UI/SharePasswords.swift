import Foundation
#if canImport(UIKit)
import SwiftUI
import UIKit
import UniformTypeIdentifiers
#endif

// ↔ Android ui/SharePasswords.kt ↔ web/src/lib/sharePasswords.ts
let SHARE_PASSWORD_EMAIL_NOTE = "The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call."

// ↔ Android ui/SharePasswords.kt ↔ web/src/lib/sharePasswords.ts
let SCHEDULE_PASSWORD_NOTE = "Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them."

// ↔ Android ui/SharePasswords.kt ↔ web/src/lib/sharePasswords.ts
let SCHEDULE_PASSWORD_TITLE = "Schedule password"
let SCHEDULE_CREATE_NOTE = "Each run emails a fresh report link. One password protects every future link from this schedule; you will see it once after creating the schedule. Give it to the recipient by a text or a call. The first send is one period from now."
let SCHEDULE_CREATE_FAILED = "Couldn't create the schedule. Try again."
let SCHEDULE_PASSWORD_REPLACE_FAILED = "Couldn't set a new password. Try again."
let SCHEDULE_PASSWORD_REPLACE_TITLE = "Replace the password?"
let SCHEDULE_PASSWORD_REPLACE_NOTE = "Links already sent keep their old password. Future links will need the new one, which you'll see once."
let SCHEDULE_PASSWORD_REPLACE_LABEL = "Replace password"
let SCHEDULE_CREATE_RETRY_NOTE = "Press Schedule again to finish — it won't create a second schedule, and you'll see its password."
let SCHEDULE_PASSWORD_RETRY_NOTE = "Press New password again — the password you see next is the one that works."
func schedulePasswordRecipient(_ recipient: String) -> String { "Links go to \(recipient)." }
func scheduleRecoveredRecipient(_ recipient: String) -> String {
    "This schedule was already created for \(recipient). Delete it and create a new one if that's not right."
}

// TWIN: web/src/lib/sharePasswords.ts comparableRecipient ↔ Android ui/SharePasswords.kt.
func comparableRecipient(_ value: String) -> String {
    let range = value.range(of: "<([^<>]+)>\\s*$", options: .regularExpression)
    let unwrapped = range.map { String(value[$0]).trimmingCharacters(in: .whitespacesAndNewlines).dropFirst().dropLast() }
    let address = (unwrapped.map(String.init) ?? value).trimmingCharacters(in: .whitespacesAndNewlines)
        .precomposedStringWithCanonicalMapping.lowercased()
    guard let at = address.lastIndex(of: "@"), at != address.startIndex else { return address }
    let domain = String(address[address.index(after: at)...])
    guard let host = URL(string: "https://\(domain)", encodingInvalidCharacters: true)?.host else { return address }
    let local = String(address[..<at])
    return "\(local)@\(host.lowercased())"
}

#if canImport(UIKit)
// ↔ Android ui/SharePasswords.kt: sensitive clips. iOS also limits these copies to one minute.
@MainActor
func copyShareText(_ value: String, sensitive: Bool = false,
                   setItems: @MainActor ([[String: Any]], [UIPasteboard.OptionsKey: Any]) -> Void = {
                       UIPasteboard.general.setItems($0, options: $1)
                   }) {
    var options: [UIPasteboard.OptionsKey: Any] = [.localOnly: true]
    if sensitive { options[.expirationDate] = Date().addingTimeInterval(60) }
    setItems([[UTType.plainText.identifier: value]], options)
}

/// A share link is the capability (and a device-sealed link carries its decryption key in the
/// fragment), so it is copied like a password. TWIN: Android ui/SharePasswords.kt `copyShareLink`.
@MainActor
func copyShareLink(_ url: String) { copyShareText(url, sensitive: true) }

/// The one Share button for a secret: a link that is a capability, or a token for a person's own
/// computer. The sheet's own Copy is left out, because it would neither expire nor stay on this
/// device; `copyShareText` is the only copy.
struct ShareSecretButton: View {
    let value: String

    var body: some View {
        ShareButton(item: value, excluding: [.copyToPasteboard]) { Text("Share") }
    }
}

/// Shares a text, or a file its page keeps, in a sheet that closes when the app locks. Use it, never
/// SwiftUI's `ShareLink`: nothing can close that one, so it stays readable above the lock screen.
struct ShareButton<Label: View>: View {
    let item: Any
    var excluding: [UIActivity.ActivityType] = []
    @ViewBuilder let label: () -> Label
    @State private var anchor = UIView()

    var body: some View {
        Button(action: { presentShareSheet(item, over: anchor.window?.windowScene, excluding: excluding) }, label: label)
            .background(ShareAnchor(view: anchor).accessibilityHidden(true))
    }
}

/// Finds the window that was tapped: an iPad can show two of the app's windows at once.
private struct ShareAnchor: UIViewRepresentable {
    let view: UIView
    func makeUIView(context: Context) -> UIView { view.isUserInteractionEnabled = false; return view }
    func updateUIView(_ uiView: UIView, context: Context) {}
}

/// The open share sheets, one for each window at most. They close at the session boundary and when a
/// session starts to end, so a lock or a sign-out never leaves one on screen.
@MainActor
enum OpenShareSheets {
    private static let sheets = NSHashTable<FileShareSheet>.weakObjects()
    private static let boundary = TokenStore.onSessionBoundary { closeAll() }

    static func track(_ sheet: FileShareSheet) {
        _ = boundary
        sheets.add(sheet)
    }

    /// Close only the sheets that hold `secret`, alone or inside a longer text such as a command.
    static func close(holding secret: String) {
        for sheet in sheets.allObjects where sheet.text?.contains(secret) == true {
            sheet.end()
            sheets.remove(sheet)
        }
    }

    static func closeAll() {
        sheets.allObjects.forEach { $0.end() }
        sheets.removeAllObjects()
    }
}
#endif
