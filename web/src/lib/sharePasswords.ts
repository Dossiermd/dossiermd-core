// ↔ Android ui/SharePasswords.kt ↔ iOS UI/SharePasswords.swift
export const SHARE_PASSWORD_EMAIL_NOTE =
  "The email does not include the password. Copy it now — it is shown only once. Give it to the recipient another way, such as a text or a call.";

export const SCHEDULE_PASSWORD_TITLE = "Schedule password";
export const SCHEDULE_PASSWORD_NOTE =
  "Copy this password now — it is shown only once. Each future link from this schedule uses it. Emails do not include it; give it to the recipient another way, such as a text or a call. Already-sent links keep their previous password until they expire or you revoke them.";
export const SCHEDULE_CREATE_NOTE =
  "Each run emails a fresh report link. One password protects every future link from this schedule; you will see it once after creating the schedule. Give it to the recipient by a text or a call. The first send is one period from now.";
export const SCHEDULE_CREATE_FAILED = "Couldn't create the schedule. Try again.";
export const SCHEDULE_CREATE_RETRY_NOTE =
  "Press Schedule again to finish — it won't create a second schedule, and you'll see its password.";
export const SCHEDULE_PASSWORD_RETRY_NOTE =
  "Press New password again — the password you see next is the one that works.";
export const SCHEDULE_PASSWORD_REPLACE_FAILED = "Couldn't set a new password. Try again.";
export const SCHEDULE_PASSWORD_REPLACE_TITLE = "Replace the password?";
export const SCHEDULE_PASSWORD_REPLACE_NOTE =
  "Links already sent keep their old password. Future links will need the new one, which you'll see once.";
export const SCHEDULE_PASSWORD_REPLACE_LABEL = "Replace password";
export const schedulePasswordRecipient = (recipient: string) => `Links go to ${recipient}.`;
export const scheduleRecoveredRecipient = (recipient: string) =>
  `This schedule was already created for ${recipient}. Delete it and create a new one if that's not right.`;

/** Compare EmailStr's display-name/IDN normalisation as well as the API's lowercasing.
 *  ↔ Android ui/SharePasswords.kt comparableRecipient ↔ iOS UI/SharePasswords.swift comparableRecipient. */
export function comparableRecipient(value: string): string {
  const address = (value.match(/<([^<>]+)>\s*$/)?.[1] ?? value).trim().normalize("NFC").toLowerCase();
  const at = address.lastIndexOf("@");
  if (at < 1) return address;
  try {
    return `${address.slice(0, at)}@${new URL(`https://${address.slice(at + 1)}`).hostname}`;
  } catch {
    return address;
  }
}
