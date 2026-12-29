/**
 * Invite copy must never claim what the server can't observe: an SMTP relay accepting a
 * message is not delivery, and a server with no mail set up sent nothing at all. And the
 * server's 409 `person_reserved:` machine code must reach people as plain language.
 */
import { describe, expect, it } from "vitest";
import { capabilityFragment, claimPermissionError, friendlyClaimError, invitationLink, inviteDeliveryMessage, giveLoginIntro, familyAccessNote, inviteInboxRequirement, inviteProofSentCopy, PERSON_RESERVED_COPY } from "./invites";
import links from "../../../tests/fixtures/capability_links_v1.json";
import { captureCapability } from "./capabilityTransport";

const EMAIL = "robin@example.com";
const CLAIMS_DELIVERY = /we['’]ve emailed|we['’]ve sent|delivered|received/i;

describe("inviteDeliveryMessage", () => {
  it.each([["not_configured"], ["failed"], [undefined], [null]] as const)(
    "%s never claims an email went out, and points at the link to share",
    (delivery) => {
      const msg = inviteDeliveryMessage(delivery, "Robin", EMAIL);
      expect(msg).not.toMatch(CLAIMS_DELIVERY);
      expect(msg).toMatch(/share/i);
    },
  );

  it("not_configured says no email was sent without setup jargon", () => {
    expect(inviteDeliveryMessage("not_configured", "Robin", EMAIL)).toContain("No email was sent");
  });

  it("sent never claims delivery or receipt, and still mentions the link", () => {
    const msg = inviteDeliveryMessage("sent", "Robin", EMAIL);
    expect(msg).not.toMatch(/delivered|received|they have/i);
    expect(msg).toMatch(/link/i);
  });

  it("each state is the frozen copy verbatim", () => {
    expect(inviteDeliveryMessage("sent", "Robin", EMAIL)).toBe(
      "We've sent an invite email to robin@example.com. You can also copy the link and share it with Robin.",
    );
    expect(inviteDeliveryMessage("failed", "Robin", EMAIL)).toBe(
      "We couldn't send the invite email to robin@example.com. Copy the link and share it with Robin.",
    );
    expect(inviteDeliveryMessage("not_configured", "Robin", EMAIL)).toBe(
      "No email was sent to robin@example.com. Copy the link and share it with Robin.",
    );
    expect(inviteDeliveryMessage(undefined, "Robin", EMAIL)).toBe(
      "Copy the link and share it with Robin.",
    );
    expect(inviteDeliveryMessage(null, "Robin", EMAIL)).toBe(
      "Copy the link and share it with Robin.",
    );
  });

  it("a missing name reads 'them'", () => {
    expect(inviteDeliveryMessage(undefined, null, EMAIL)).toBe(
      "Copy the link and share it with them.",
    );
    expect(inviteDeliveryMessage("failed", undefined, EMAIL)).toBe(
      "We couldn't send the invite email to robin@example.com. Copy the link and share it with them.",
    );
  });
});

describe("friendlyClaimError", () => {
  it("turns the server's person_reserved code into the plain sentence", () => {
    const server =
      "person_reserved: this person kept a private journal under their previous login, so only " +
      "that login can be linked to them again";
    expect(friendlyClaimError(server)).toBe(PERSON_RESERVED_COPY);
    expect(PERSON_RESERVED_COPY).toBe(
      "This person kept a private journal under their previous login, so only that login can " +
        "be linked to them again.",
    );
    expect(PERSON_RESERVED_COPY).not.toContain("person_reserved");
  });

  it("passes any other message through unchanged", () => {
    expect(friendlyClaimError("something else")).toBe("something else");
    expect(friendlyClaimError("This person is already linked to an account.")).toBe(
      "This person is already linked to an account.",
    );
  });
});

it("pins inbox-proof copy across the three client twins", () => {
  // The "give login access" explanation — twins: InvitesTest.kt / InvitesTests.swift pin the same strings.
  expect(giveLoginIntro("Robin")).toBe("We'll email Robin an invite to set up their own login.");
  expect(giveLoginIntro("Robin", false)).toBe(
    "Invite Robin to set up their own login. Email isn't set up here, so you'll get a link to share with them.",
  );
  expect(familyAccessNote("Robin")).toBe("Everyone in your family can see and change each other's records, except private journals. For more privacy, Robin can start their own family and connect it to yours.");
  expect(inviteInboxRequirement()).toBe("They'll need a code sent to the invited email address before they can accept.");
  expect(inviteProofSentCopy("robin@example.com")).toBe("Check robin@example.com for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited.");
});

it("says a handover email has no link in it, and to send the link yourself", () => {
  expect(inviteDeliveryMessage("sent", "Robin", "robin@example.com", true)).toBe(
    "We've emailed robin@example.com to expect a link from you. The email doesn't contain the link, so copy it and send it to Robin yourself.",
  );
  expect(inviteDeliveryMessage("failed", "Robin", "robin@example.com", true)).toBe(inviteDeliveryMessage("failed", "Robin", "robin@example.com"));
});

describe("capability links (twin, tests/fixtures/capability_links_v1.json)", () => {
  it.each(links.fragments)("encodes $token like the server", ({ token, fragment }) => {
    expect(capabilityFragment(token)).toBe(fragment);
  });

  it.each(links.fragments)("puts the invitation token only in the fragment, and the reader gets it back: $token", ({ token, fragment }) => {
    const link = invitationLink("https://app.example.com", token);
    expect(link).toBe(`https://app.example.com${links.landings.invite}#${fragment}`);
    const url = new URL(link);
    expect(url.search).toBe("");
    expect(captureCapability({ pathname: url.pathname, search: url.search, hash: url.hash })).toMatchObject({ purpose: "invite", token });
  });

  // A handover link's key is a parameter of its own: encoded into the token, it never arrives.
  it.each(links.handover_fragments)("keeps a handover link's key apart from its token, both ways: $token", ({ token, link_key, fragment }) => {
    const url = new URL(invitationLink("https://app.example.com", token, link_key));
    expect(url.hash).toBe(`#${fragment}`);
    expect(captureCapability({ pathname: url.pathname, search: url.search, hash: url.hash })).toEqual({
      purpose: "invite", token, cleanPath: "/accept-invite", clientKey: link_key,
    });
  });

  it("every producer landing opens on the reader", () => {
    for (const [purpose, path] of Object.entries(links.landings)) {
      expect(captureCapability({ pathname: path, search: "", hash: "#token=t" })?.purpose).toBe(purpose);
    }
  });
});

// Three-way twin with Android/iOS ClaimGrantDialog: mint-side passkey rows.
describe("claimPermissionError passkey rows", () => {
  it("maps a mint's passkey_required and reauth_failed by code", () => {
    expect(claimPermissionError(400, "passkey_required", "Use your passkey to confirm it's you.", true)).toBe("Use your passkey to confirm it's you.");
    expect(claimPermissionError(400, "reauth_failed", "raw", true)).toBe("Could not confirm it's you. Try again.");
  });
  it("leaves a claim (not a mint) and other statuses alone", () => {
    expect(claimPermissionError(400, "passkey_required", "x", false)).toBe("Could not complete the claim.");
    expect(claimPermissionError(409, "passkey_required", "x", true)).toBe("Could not create a claim code. Try again.");
  });
});
