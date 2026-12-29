/**
 * Invite and claim copy — one definition, so no surface claims what the server can't observe.
 * Pure (viewer-safe): `import type` only.
 *
 * - `inviteDeliveryMessage` never claims delivery. The server's `email_delivery` says only
 *   what happened in THAT response: "sent" = an SMTP relay accepted the message (not proof the
 *   invitee got it), "not_configured" = this server sends no email (nothing left it), "failed" =
 *   the send raised, null/absent = no send happened. Every state points at the link to share.
 *   A handover email carries no link (the link holds the key to the record), and says so.
 * - `friendlyClaimError` maps the server's 409 `PERSON_RESERVED` detail (defined in
 *   `app/services/journal.py`, starting with the machine code `person_reserved:`) to plain
 *   language. It replaces only that fixed string and never names the journal's author.
 *
 * Delivery copy twins: Android ui/Invites.kt ↔ iOS UI/Invites.swift.
 */
import type { EmailDelivery } from "@/lib/types";
import { PASSKEY_REQUIRED, REAUTH_FAILED } from "@/lib/authMessages";
import { quotaMessage } from "@/lib/quotaMessages";

export function inviteDeliveryMessage(
  delivery: EmailDelivery | null | undefined,
  name: string | null | undefined,
  email: string,
  handover = false,
): string {
  const who = name ?? "them";
  switch (delivery) {
    case "sent":
      if (handover) return `We've emailed ${email} to expect a link from you. The email doesn't contain the link, so copy it and send it to ${who} yourself.`;
      return `We've sent an invite email to ${email}. You can also copy the link and share it with ${who}.`;
    case "failed":
      return `We couldn't send the invite email to ${email}. Copy the link and share it with ${who}.`;
    case "not_configured":
      return `No email was sent to ${email}. Copy the link and share it with ${who}.`;
    default:
      return `Copy the link and share it with ${who}.`;
  }
}

/** Shown wherever a claim (invite, accept, claim-self) is refused with `person_reserved`. */
export const PERSON_RESERVED_COPY =
  "This person kept a private journal under their previous login, so only that login can be linked to them again.";

/** A server message starting `person_reserved` → the plain sentence; anything else unchanged. */
export function friendlyClaimError(message: string): string {
  return message.startsWith("person_reserved") ? PERSON_RESERVED_COPY : message;
}

// TWIN: app/services/email.py capability_fragment ↔ Android ui/Invites.kt ↔ iOS UI/Invites.swift,
// pinned by tests/fixtures/capability_links_v1.json. Every byte except RFC 3986 unreserved
// characters is percent-encoded; the token rides the fragment, never a path or query.
export function capabilityFragment(token: string): string {
  return "token=" + encodeURIComponent(token).replace(/[!'()*]/g, (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`);
}

/** The copyable invitation link: the tokenless accept page with the token in the fragment. A
 *  handover link also carries its key there, as a parameter of its own (`handover_fragments`). */
export function invitationLink(origin: string, token: string, linkKey?: string | null): string {
  return `${origin}/accept-invite#${capabilityFragment(token)}${linkKey ? `&gk=${linkKey}` : ""}`;
}

// TWIN: Android ui/Invites.kt ↔ iOS UI/Invites.swift. The "give login access" explanation: one
// plain sentence, then the one fact that matters (a family shares its records; a separate family is
// the way to keep records apart). Whether an email really went is reported afterwards by
// `inviteDeliveryMessage`; the wording here follows the instance's `email_configured`.
export function giveLoginIntro(name: string, emailConfigured = true): string {
  return emailConfigured
    ? `We'll email ${name} an invite to set up their own login.`
    : `Invite ${name} to set up their own login. Email isn't set up here, so you'll get a link to share with them.`;
}

// TWIN: Android ui/Invites.kt ↔ iOS UI/Invites.swift (byte-identical; pinned by invites.test.ts ↔ InvitesTest.kt ↔ InvitesTests.swift).
export function familyAccessNote(name: string): string {
  return `Everyone in your family can see and change each other's records, except private journals. For more privacy, ${name} can start their own family and connect it to yours.`;
}

// TWIN: Android ui/Invites.kt ↔ iOS UI/Invites.swift.
export function inviteInboxRequirement(): string {
  return "They'll need a code sent to the invited email address before they can accept.";
}

export function inviteProofSentCopy(email: string): string {
  return `Check ${email} for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited.`;
}


// TWIN: Android ClaimGrantDialog.kt ↔ iOS ClaimGrantDialog.swift. Code takes precedence over legacy strings.
export function claimPermissionError(status: number, code: string | undefined, message: string, mint = false): string {
  // A quota refusal (a claim takes a login seat) keeps its fixed copy.
  const quota = quotaMessage(status, code);
  if (quota) return quota;
  const reason = code ?? message.split(":")[0];
  if (reason === "claim_unavailable") return "This claim permission is missing or no longer available. Ask a family owner or admin for a new code.";
  if (["person_has_login", "person_already_claimed"].includes(reason)) return "That person is already linked to another login.";
  if (reason === "self_not_empty") return "Your current profile already has data of its own, so it can't be replaced automatically.";
  if (reason === "person_reserved") return PERSON_RESERVED_COPY;
  if (reason === "person_linked") return "This person is linked to their record in a connected family, so they can't be claimed here.";
  if (status === 404) return "This person is no longer available.";
  if (reason === "claim_limit") return "Too many claim attempts. Try again in a minute.";
  if (status === 503) return "Security checks are temporarily unavailable. Try again in 5 seconds.";
  if (reason === "reauth_changed" || reason === "reauthentication_required") return "Your sign-in settings changed. Enter your password and code again.";
  if (status === 429) return "Too many security checks. Try again later.";
  // A passkey-only issuer's mint, matched by code.
  if (mint && status === 400 && code === "passkey_required") return PASSKEY_REQUIRED;
  if (mint && status === 400 && code === "reauth_failed") return REAUTH_FAILED;
  if (mint && reason === "password_required") return "Enter your password to allow this claim.";
  if (mint && [400, 403].includes(status) && /password/i.test(message)) return "That password didn't match.";
  if (mint && [400, 403].includes(status) && /two-factor|code/i.test(message)) return "Invalid code. Try again.";
  return mint ? "Could not create a claim code. Try again." : "Could not complete the claim.";
}


// TWIN: Android ClaimGrantDialog.kt ↔ iOS ClaimGrantDialog.swift.
export function personDepartureMessage(code: string | undefined, message: string): string {
  return code === "person_has_login" || message.startsWith("person_has_login")
    ? "This person has their own login. They can leave this family from Settings → Families and choose what stays."
    : message;
}
