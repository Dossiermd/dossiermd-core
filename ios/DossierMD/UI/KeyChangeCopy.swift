import Foundation

/// The words of a family key change and of the password prompt that follows it, all from
/// `tests/fixtures/family_key_change_v1.json`.
/// TWIN: web lib/familyKeyChange.ts (`KEY_CHANGE_COPY`, `KEY_CHANGE_FAILED`, `KEY_CHANGE_NOTICES`)
/// ↔ Android ui/KeyChangeCopy.kt. The web app has its own unlock dialog, so the prompt is phones only.
enum KeyChangeCopy {
    static let TITLE = "Change your family's keys"
    static let INTRO = "Everything your family has saved is encrypted again with new keys. Do this if somebody who has left could have kept a copy of the old ones."
    static let RECOMMENDED = "Somebody who could open your family's records has left. We suggest changing the keys."
    static let EFFECTS_HEADING = "What happens"
    static let EFFECTS = [
        "It can take several minutes. Your family can't open its records until it has finished.",
        "You get a new recovery phrase, and the old one stops working.",
        "Everyone else has to enter their password once on each device.",
        "AI assistants and API tokens are disconnected, and scheduled reports with a sealed link stop until you set them up again.",
        "Emergency access has to be confirmed again.",
        "Files keep the key they were saved with. Only the way to that key is locked again.",
    ]
    static let START = "Change the keys"
    static let CONFIRM_TITLE = "Change your family's keys?"
    static let CONFIRM_BODY = "Keep DossierMD open until the new recovery phrase appears."
    static let PREPARING = "Making the new keys. This takes a few seconds."
    static let RUNNING = "Your family's keys are being changed. Keep DossierMD open until the new recovery phrase appears."
    static let RUNNING_ELSEWHERE = "Your family's keys are being changed. This was started somewhere else."
    static let DONE = "Your family's keys have changed."
    static let DONE_ELSEWHERE = "If you didn't save the new recovery phrase, make a new one with Reissue recovery phrase."
    static let UNREADABLE_DAY = "1 journal or cycle day was damaged and couldn't be opened, so what it said can no longer be recovered. It stays listed as damaged until somebody replaces or deletes it."
    static let UNREADABLE_DAYS = "{count} journal or cycle days were damaged and couldn't be opened, so what they said can no longer be recovered. They stay listed as damaged until somebody replaces or deletes them."
    /// What a finished change says about the damaged days it could not open; nil when there were none.
    static func unreadable(_ attempt: FamilyKeyChangeAttempt?) -> String? {
        guard let attempt, attempt.status == "done", let count = attempt.unreadable_days, count > 0 else { return nil }
        return count == 1 ? UNREADABLE_DAY : UNREADABLE_DAYS.replacingOccurrences(of: "{count}", with: String(count))
    }
    static let NOT_RECEIVED = "We couldn't reach the server, so nothing has changed. Please try again."
    static let NOT_PREPARED = "We couldn't make the new keys on this device, so nothing has changed. Please try again."
    static let PHRASE_READY = "Your family's new recovery phrase is ready. Save it on the Security page."
    static let OFFER_ACTION = "Go to Security"
    static let SIGN_OUT = "You haven't saved your family's new recovery phrase yet. Signing out deletes it, and the old one stops working once the keys have changed."

    /// Why an attempt ended without changing anything, by the server's `attempt.error`.
    static let FAILED = [
        "busy": "The server was busy, so nothing has changed. Please try again.",
        "expired": "The change took too long to start, so nothing has changed. Please try again.",
        "owner_changed": "Your sign-in or your role changed while the change was waiting, so nothing has changed. Please try again.",
        "members_changed": "The people in your family changed, so the keys have not. Please try again.",
        "keys_changed": "Your family's keys had already been changed. Please try again.",
        "entries_unreadable": "Some entries could not be opened with the current keys, so nothing has changed. Please ask the person who runs this server for help.",
        "failed": "Something went wrong, so nothing has changed. Please try again.",
    ]
    static func failure(_ error: String?) -> String { error.flatMap { FAILED[$0] } ?? FAILED["failed"]! }

    static let NOTICE_TITLE = "Your family's keys have changed"
    static let NOTICE = "Enter your password once on each device to open your family's records again."
    static let EMERGENCY_NOTICE_TITLE = "Confirm a new safety code"
    static let EMERGENCY_NOTICE = "A family with emergency access to yours has new keys. The access works again once you confirm their new safety code in Connections."

    static let PROMPT_TITLE = "Your family's keys have changed"
    static let PROMPT_BODY = "Enter your password to open your family's records on this phone again. Your password is never sent to the server."
    static let PROMPT_PASSWORD = "Password"
    static let PROMPT_SECRET_KEY = "Secret Key"
    static let PROMPT_ACTION = "Open records"
    static let PROMPT_LATER = "Not now"
    static let PROMPT_BANNER = "Your family's keys have changed. Enter your password to open your family's records."
    static let PROMPT_BANNER_ACTION = "Enter password"
    static let PROMPT_WRONG = "Incorrect password or Secret Key."
    static let PROMPT_FAILED = "We couldn't open the new keys on this phone. Please try again."
    static let PROMPT_NO_COPY = "This phone couldn't get the family's new keys. Ask an owner of your family for help."
}
