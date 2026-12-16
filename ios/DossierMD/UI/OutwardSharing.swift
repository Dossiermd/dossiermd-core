import Foundation

// Device-sealed outward sharing copy (ADR-0061). Every string is byte-identical to the
// `copy` block of tests/fixtures/outward_sharing_v1.json, pinned by OutwardSharingTests.swift.
//
// TWINS: web web/src/lib/outwardSharing.ts ↔ Android ui/OutwardSharing.kt ↔ this file.

enum OutwardSharingCopy {
    static let PREPARING = "Preparing a sealed copy on this device…"
    static let AS_OF = "As of {datetime}"
    static let SNAPSHOT_NOTE = "This is a copy made on {date}. Changes made after that are not in it."
    static let EMAIL_KEY_NOTE =
        "Emailing the link sends its key through this server's mail service once. To keep the key off the server, copy the link and send it yourself."
    static let PASSWORD_ONCE =
        "Give this password to the recipient separately. DossierMD can't show it again or recover it."
    static let LINK_KEY_MISSING = "This link is missing part of its key. Ask the sender for the full link."
    static let ENTER_PASSWORD = "Enter the password you were given."
    static let SCHEDULE_NOT_PREPARED =
        "Your scheduled report to {recipient} wasn't sent. Open DossierMD on a signed-in device to prepare it."
    static let SCHEDULE_SKIPPED =
        "Your scheduled report to {recipient} was skipped because no device prepared it in time."
    static let RESEAL_REQUIRED = "This schedule needs a new password before it can send again."
    static let EMERGENCY_NONE_OWNER =
        "No emergency copy has been prepared yet. Open DossierMD on this device to prepare one."
    static let EMERGENCY_STALE = "Your emergency copy was last updated {date}."
    static let EMERGENCY_NONE_CONTACT = "{owner} hadn't prepared an emergency copy, so there is nothing to show."
    static let EMERGENCY_RELEASED_NOTE = "This copy was released to you on {date} and won't change."
    static let EMERGENCY_OPEN_FAILED =
        "Couldn't open this copy on this device. Sign in to DossierMD on this device and try again."
    static let COLLECTION_CHANGED = "The files in this study changed. Check the list and press Create link again."
    static let FILES_CHECKING = "Checking the files…"
    static let FILES_NONE = "No files can be shared from here."
    static let FILES_LIST_FAILED = "Couldn't list these files. Close and try again."
    static let FILES_HEADING_ONE = "1 file will be shared:"
    static let FILES_HEADING_MANY = "{count} files will be shared:"
    // Emergency keys made only against approved settings.
    static let SAFETY_CODE_LABEL = "Safety code"
    static let SAFETY_CODE_OWN_HINT =
        "Your family's safety code. Read it to a family you set up emergency access with, so they can check it matches what they see."
    static let SAFETY_CODE_CONTACT_HINT = "{family}'s safety code. Ask them to read you theirs. If it doesn't match, don't save."
    static let EMERGENCY_REVIEW_REQUIRED = "Emergency access for {person} needs your review before a copy can be prepared."
    static let EMERGENCY_REVIEW_ACTION = "Review"
    static let EMERGENCY_SETTINGS_MISMATCH = "The saved settings don't match what you entered. Nothing was prepared. Try again."
    /// A grant's settings were saved, but this device could not make its emergency copy yet.
    static let EMERGENCY_COPY_NOT_PREPARED =
        "Emergency access was saved, but its emergency copy isn't prepared yet. It will be tried again while you're signed in."

    /// Every key of the fixture's `copy` block (bar `server_key_prompt`), for the pin test.
    static let ALL: [(String, String)] = [
        ("PREPARING", PREPARING),
        ("AS_OF", AS_OF),
        ("SNAPSHOT_NOTE", SNAPSHOT_NOTE),
        ("EMAIL_KEY_NOTE", EMAIL_KEY_NOTE),
        ("PASSWORD_ONCE", PASSWORD_ONCE),
        ("LINK_KEY_MISSING", LINK_KEY_MISSING),
        ("ENTER_PASSWORD", ENTER_PASSWORD),
        ("SCHEDULE_NOT_PREPARED", SCHEDULE_NOT_PREPARED),
        ("SCHEDULE_SKIPPED", SCHEDULE_SKIPPED),
        ("RESEAL_REQUIRED", RESEAL_REQUIRED),
        ("EMERGENCY_NONE_OWNER", EMERGENCY_NONE_OWNER),
        ("EMERGENCY_STALE", EMERGENCY_STALE),
        ("EMERGENCY_NONE_CONTACT", EMERGENCY_NONE_CONTACT),
        ("EMERGENCY_RELEASED_NOTE", EMERGENCY_RELEASED_NOTE),
        ("EMERGENCY_OPEN_FAILED", EMERGENCY_OPEN_FAILED),
        ("COLLECTION_CHANGED", COLLECTION_CHANGED),
        ("FILES_CHECKING", FILES_CHECKING),
        ("FILES_NONE", FILES_NONE),
        ("FILES_LIST_FAILED", FILES_LIST_FAILED),
        ("FILES_HEADING_ONE", FILES_HEADING_ONE),
        ("FILES_HEADING_MANY", FILES_HEADING_MANY),
        ("SAFETY_CODE_LABEL", SAFETY_CODE_LABEL),
        ("SAFETY_CODE_OWN_HINT", SAFETY_CODE_OWN_HINT),
        ("SAFETY_CODE_CONTACT_HINT", SAFETY_CODE_CONTACT_HINT),
        ("EMERGENCY_REVIEW_REQUIRED", EMERGENCY_REVIEW_REQUIRED),
        ("EMERGENCY_REVIEW_ACTION", EMERGENCY_REVIEW_ACTION),
        ("EMERGENCY_SETTINGS_MISMATCH", EMERGENCY_SETTINGS_MISMATCH),
        ("EMERGENCY_COPY_NOT_PREPARED", EMERGENCY_COPY_NOT_PREPARED),
    ]

    static func asOf(_ datetime: String) -> String { AS_OF.replacingOccurrences(of: "{datetime}", with: datetime) }
    static func snapshotNote(_ date: String) -> String { SNAPSHOT_NOTE.replacingOccurrences(of: "{date}", with: date) }
    static func scheduleNotPrepared(_ recipient: String) -> String {
        SCHEDULE_NOT_PREPARED.replacingOccurrences(of: "{recipient}", with: recipient)
    }
    static func scheduleSkipped(_ recipient: String) -> String {
        SCHEDULE_SKIPPED.replacingOccurrences(of: "{recipient}", with: recipient)
    }
    static func emergencyStale(_ date: String) -> String { EMERGENCY_STALE.replacingOccurrences(of: "{date}", with: date) }
    static func emergencyNoneContact(_ owner: String) -> String {
        EMERGENCY_NONE_CONTACT.replacingOccurrences(of: "{owner}", with: owner)
    }
    static func emergencyReleasedNote(_ date: String) -> String {
        EMERGENCY_RELEASED_NOTE.replacingOccurrences(of: "{date}", with: date)
    }

    static func safetyCodeContactHint(_ family: String) -> String {
        SAFETY_CODE_CONTACT_HINT.replacingOccurrences(of: "{family}", with: family)
    }
    static func emergencyReviewRequired(_ person: String) -> String {
        EMERGENCY_REVIEW_REQUIRED.replacingOccurrences(of: "{person}", with: person)
    }

    /// The sealed file list's heading: one file, or `{count}` files.
    static func filesHeading(_ count: Int) -> String {
        count == 1 ? FILES_HEADING_ONE : FILES_HEADING_MANY.replacingOccurrences(of: "{count}", with: String(count))
    }

    /// An emergency copy older than this reads `EMERGENCY_STALE` in the owner's settings.
    /// Android `EMERGENCY_STALE_AFTER_MS`.
    static let emergencyStaleAfter: TimeInterval = 7 * 24 * 60 * 60

    /// The owner's emergency-copy line for a grant: none yet, stale, or plain "as of".
    /// `asOf` is the grant's `snapshot_as_of` (nil when no copy exists for the current key);
    /// `formatDate` / `formatDateTime` are the account formatters.
    static func ownerEmergencyLine(asOf: Date?, now: Date,
                                   formatDate: (Date) -> String,
                                   formatDateTime: (Date) -> String) -> String {
        guard let asOf else { return EMERGENCY_NONE_OWNER }
        if now.timeIntervalSince(asOf) > emergencyStaleAfter { return emergencyStale(formatDate(asOf)) }
        return self.asOf(formatDateTime(asOf))
    }

    /// A schedule's status line from its `last_status`, or nil when there is nothing to say.
    static func scheduleStatusLine(lastStatus: String?, recipient: String) -> String? {
        switch lastStatus {
        case "not_prepared": return scheduleNotPrepared(recipient)
        case "skipped_not_prepared": return scheduleSkipped(recipient)
        case "reseal_required": return RESEAL_REQUIRED
        default: return nil
        }
    }
}

/// Why the "Verify server security keys" prompt is shown (Decision D), set by
/// `VaultCustody.evaluateServerKeys`. TWIN: Android `security.ServerKeyPromptReason`.
enum ServerKeyPromptReason: Equatable {
    case firstUse
    case recoveryKeyAdded
}

/// Decision D: the server-key prompt's copy for its reason.
/// TWINS: web `vaultCustody.ts` `serverKeyPromptCopy` ↔ Android `ui/OutwardSharing.kt` `ServerKeyPromptCopy`.
enum ServerKeyPromptCopy {
    static let TITLE = "Verify server security keys"
    static let FIRST_USE =
        "DossierMD hasn't confirmed the security keys of {origin} on this device yet. Check them before it sends your encrypted vault keys."
    static let RECOVERY_KEY_ADDED =
        "{origin} has added a recovery key since you last confirmed its security keys on this device. Check them again before it sends your encrypted vault keys."

    static func body(_ reason: ServerKeyPromptReason, origin: String) -> String {
        let template: String
        switch reason {
        case .firstUse: template = FIRST_USE
        case .recoveryKeyAdded: template = RECOVERY_KEY_ADDED
        }
        return template.replacingOccurrences(of: "{origin}", with: origin)
    }
}
