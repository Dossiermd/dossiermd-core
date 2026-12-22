import Foundation
#if canImport(UIKit)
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

/// Send a secret to a person's own computer. The sheet's own Copy is left out, because it would
/// neither expire nor stay on this device; `copyShareText` is the only copy.
@MainActor
func shareSensitiveText(_ value: String) -> UIViewController? {
    presentShareSheet([value], over: activeScene(), excluding: [.copyToPasteboard])
}
#endif
