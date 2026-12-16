/**
 * Device-sealed outward sharing: the copy (ADR-0061).
 *
 * Twin: Android `ui/OutwardSharing.kt` ↔ iOS `UI/OutwardSharing.swift`. Every string is pinned
 * byte-for-byte to the `copy` block of `tests/fixtures/outward_sharing_v1.json` by
 * `outwardSharing.test.ts`. Pure: the offline viewer may import it.
 */

export const PREPARING = "Preparing a sealed copy on this device…";
export const AS_OF = "As of {datetime}";
export const SNAPSHOT_NOTE = "This is a copy made on {date}. Changes made after that are not in it.";
export const EMAIL_KEY_NOTE =
  "Emailing the link sends its key through this server's mail service once. To keep the key off the server, copy the link and send it yourself.";
export const PASSWORD_ONCE =
  "Give this password to the recipient separately. DossierMD can't show it again or recover it.";
export const LINK_KEY_MISSING = "This link is missing part of its key. Ask the sender for the full link.";
export const ENTER_PASSWORD = "Enter the password you were given.";
export const SCHEDULE_NOT_PREPARED =
  "Your scheduled report to {recipient} wasn't sent. Open DossierMD on a signed-in device to prepare it.";
export const SCHEDULE_SKIPPED =
  "Your scheduled report to {recipient} was skipped because no device prepared it in time.";
export const RESEAL_REQUIRED = "This schedule needs a new password before it can send again.";
export const EMERGENCY_NONE_OWNER =
  "No emergency copy has been prepared yet. Open DossierMD on this device to prepare one.";
export const EMERGENCY_STALE = "Your emergency copy was last updated {date}.";
export const EMERGENCY_NONE_CONTACT = "{owner} hadn't prepared an emergency copy, so there is nothing to show.";
export const EMERGENCY_RELEASED_NOTE = "This copy was released to you on {date} and won't change.";

/** Decision D: the server-key prompt, with the reason it is shown. */
export const SERVER_KEY_PROMPT = {
  title: "Verify server security keys",
  first_use:
    "DossierMD hasn't confirmed the security keys of {origin} on this device yet. Check them before it sends your encrypted vault keys.",
  recovery_key_added:
    "{origin} has added a recovery key since you last confirmed its security keys on this device. Check them again before it sends your encrypted vault keys.",
} as const;

export type ServerKeyPromptReason = "first_use" | "recovery_key_added";

/**
 * Strings the client lanes added beyond the fixture's first `copy` block. They are the
 * canonical wording for all three clients and are pinned literally in `outwardSharing.test.ts`
 * until the fixture carries them (then the fixture loop pins them too).
 */
/** A prepare answer named something other than what was asked: nothing was read or sealed. */
export const OUTWARD_SCOPE_MISMATCH =
  "DossierMD answered for something other than what you chose, so nothing was shared. Try again.";
/** The collection's files changed between the list shown and Share: nothing was prepared. */
export const COLLECTION_CHANGED = "The files in this study changed. Check the list and press Create link again.";
export const FILES_CHECKING = "Checking the files…";
export const FILES_NONE = "No files can be shared from here.";
export const FILES_LIST_FAILED = "Couldn't list these files. Close and try again.";
export const FILES_HEADING_ONE = "1 file will be shared:";
export const FILES_HEADING_MANY = "{count} files will be shared:";
/** The family's keys are not unlocked on this device, so nothing can be sealed. */
export const FAMILY_KEYS_LOCKED = "This device can't unlock this family's keys right now.";
/** A released emergency copy could not be opened with this device's keys. */
export const EMERGENCY_OPEN_FAILED =
  "Couldn't open this copy on this device. Sign in to DossierMD on this device and try again.";

/** The owner's action that sets a grant's next key epoch and prepares its copy now. */
export const EMERGENCY_PREPARE_ACTION = "Prepare emergency copy";

/** Safety codes and approved emergency settings. */
export const SAFETY_CODE_LABEL = "Safety code";
export const SAFETY_CODE_OWN_HINT =
  "Your family's safety code. Read it to a family you set up emergency access with, so they can check it matches what they see.";
export const SAFETY_CODE_CONTACT_HINT =
  "{family}'s safety code. Ask them to read you theirs. If it doesn't match, don't save.";
export const EMERGENCY_REVIEW_REQUIRED =
  "Emergency access for {person} needs your review before a copy can be prepared.";
export const EMERGENCY_REVIEW_ACTION = "Review";
export const EMERGENCY_SETTINGS_MISMATCH =
  "The saved settings don't match what you entered. Nothing was prepared. Try again.";
/** A grant's settings were saved, but this device could not make its emergency copy yet. */
export const EMERGENCY_COPY_NOT_PREPARED =
  "Emergency access was saved, but its emergency copy isn't prepared yet. It will be tried again while you're signed in.";

export const filesHeading = (count: number): string =>
  count === 1 ? FILES_HEADING_ONE : FILES_HEADING_MANY.replace("{count}", String(count));

/** The schedule statuses the server writes for sealed schedules (`report_schedule.py`). */
export const NOT_PREPARED_STATUS = "not_prepared";
export const SKIPPED_NOT_PREPARED_STATUS = "skipped_not_prepared";
export const RESEAL_REQUIRED_STATUS = "reseal_required";

/** An emergency copy older than this reads `EMERGENCY_STALE` in the owner's settings. */
export const EMERGENCY_STALE_DAYS = 7;

const fill = (template: string, key: string, value: string): string => template.replace(`{${key}}`, value);

export const asOfLine = (datetime: string): string => fill(AS_OF, "datetime", datetime);
export const snapshotNote = (date: string): string => fill(SNAPSHOT_NOTE, "date", date);
export const scheduleNotPrepared = (recipient: string): string => fill(SCHEDULE_NOT_PREPARED, "recipient", recipient);
export const scheduleSkipped = (recipient: string): string => fill(SCHEDULE_SKIPPED, "recipient", recipient);
export const emergencyStale = (date: string): string => fill(EMERGENCY_STALE, "date", date);
export const emergencyNoneContact = (owner: string): string => fill(EMERGENCY_NONE_CONTACT, "owner", owner);
export const emergencyReleasedNote = (date: string): string => fill(EMERGENCY_RELEASED_NOTE, "date", date);
export const safetyCodeContactHint = (family: string): string => fill(SAFETY_CODE_CONTACT_HINT, "family", family);
export const emergencyReviewRequired = (person: string): string => fill(EMERGENCY_REVIEW_REQUIRED, "person", person);

/** The plain line for a sealed schedule's `last_status`, or null when the status is not one of
 *  the sealed ones (the caller then shows its existing copy). */
export function sealedScheduleStatus(lastStatus: string | null | undefined, recipient: string): string | null {
  switch (lastStatus) {
    case NOT_PREPARED_STATUS:
      return scheduleNotPrepared(recipient);
    case SKIPPED_NOT_PREPARED_STATUS:
      return scheduleSkipped(recipient);
    case RESEAL_REQUIRED_STATUS:
      return RESEAL_REQUIRED;
    default:
      return null;
  }
}

/** The owner's line about a grant's emergency copy: none yet, stale (older than 7 days), or
 *  null when it is current (the caller shows `asOfLine`). */
export function emergencyCopyLine(
  snapshotAsOf: string | null | undefined,
  formatDate: (iso: string) => string,
  nowMs: number,
): string | null {
  if (!snapshotAsOf) return EMERGENCY_NONE_OWNER;
  const at = Date.parse(snapshotAsOf);
  if (!Number.isFinite(at)) return EMERGENCY_NONE_OWNER;
  return nowMs - at > EMERGENCY_STALE_DAYS * 86_400_000 ? emergencyStale(formatDate(snapshotAsOf)) : null;
}
