import SwiftUI

/// TWIN: web/src/lib/invites.ts ↔ Android ui/Invites.kt. Sending is not proof of receipt.
/// A handover email carries no link (the link holds the key to the record), and says so.
func inviteDeliveryMessage(_ delivery: String?, _ name: String?, _ email: String, handover: Bool = false) -> String {
    let who = name ?? "them"
    switch delivery {
    case "sent" where handover:
        return "We've emailed \(email) to expect a link from you. The email doesn't contain the link, so copy it and send it to \(who) yourself."
    case "sent": return "We've sent an invite email to \(email). You can also copy the link and share it with \(who)."
    case "failed": return "We couldn't send the invite email to \(email). Copy the link and share it with \(who)."
    case "not_configured": return "No email was sent to \(email). Copy the link and share it with \(who)."
    default: return "Copy the link and share it with \(who)."
    }
}

/// TWIN: web/src/lib/invites.ts ↔ Android ui/Invites.kt. Whether an email really went is `inviteDeliveryMessage`'s job.
func giveLoginIntro(_ name: String, emailConfigured: Bool = true) -> String {
    emailConfigured
        ? "We'll email \(name) an invite to set up their own login."
        : "Invite \(name) to set up their own login. Email isn't set up here, so you'll get a link to share with them."
}

/// TWIN: web/src/lib/invites.ts ↔ Android ui/Invites.kt.
func familyAccessNote(_ name: String) -> String {
    "Everyone in your family can see and change each other's records, except private journals. For more privacy, \(name) can start their own family and connect it to yours."
}

// TWIN: web/src/lib/invites.ts ↔ Android ui/Invites.kt.
func inviteInboxRequirement() -> String {
    "They'll need a code sent to the invited email address before they can accept."
}

func inviteProofSentCopy(_ email: String) -> String {
    "Check \(email) for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited."
}

func inviteReplayMessage(email: String) -> String {
    "The invite for \(email) was already created. Use Resend under Users for a fresh link."
}

// TWIN: app/services/email.py capability_fragment ↔ web lib/invites.ts ↔ Android ui/Invites.kt,
// pinned by tests/fixtures/capability_links_v1.json. Every UTF-8 byte except RFC 3986 unreserved
// characters is percent-encoded (upper-case hex); the token rides the fragment.
func capabilityFragment(_ token: String) -> String {
    let hex = Array("0123456789ABCDEF")
    var out = "token="
    for byte in token.utf8 {
        switch byte {
        case UInt8(ascii: "A")...UInt8(ascii: "Z"), UInt8(ascii: "a")...UInt8(ascii: "z"),
             UInt8(ascii: "0")...UInt8(ascii: "9"), UInt8(ascii: "-"), UInt8(ascii: "."),
             UInt8(ascii: "_"), UInt8(ascii: "~"):
            out.append(Character(UnicodeScalar(byte)))
        default:
            out.append("%")
            out.append(hex[Int(byte >> 4)])
            out.append(hex[Int(byte & 0x0F)])
        }
    }
    return out
}

/// The web app's origin for a link built on this device: the API base with a trailing `/api`
/// dropped. Shared by invitation links and device-sealed share links (`OutwardSeal.recipientUrl`).
func webAppOrigin() -> String {
    let api = Network.baseURL.absoluteString.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
    return api.hasSuffix("/api") ? String(api.dropLast(4)) : api
}

/// The copyable invitation link: the tokenless accept page with the token in the fragment. A
/// handover link also carries its key there, as a parameter of its own (`handover_fragments`).
func invitationLink(_ token: String, origin: String? = nil, linkKey: String? = nil) -> String {
    let base = origin ?? webAppOrigin()
    return "\(base)/accept-invite#\(capabilityFragment(token))" + (linkKey.map { "&gk=\($0)" } ?? "")
}

/// One result for person invites, user invites and resends; the copy action never scrolls away.
struct InviteLinkResult: View {
    let invite: InvitationOut
    var name: String? = nil

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            MutedText(inviteInboxRequirement())
            if let token = invite.token {
                let link = invitationLink(token, linkKey: invite.link_key)
                MutedText(inviteDeliveryMessage(invite.email_delivery, name, invite.email, handover: invite.link_key != nil))
                HStack(spacing: 8) {
                    Text(link).font(.caption)  // the whole link, wrapped — never an ellipsis
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Button("Copy link") { copyShareText(link, sensitive: true) }
                        .fixedSize()
                }
                ShareSecretButton(value: link).font(.subheadline)
            } else {
                MutedText(inviteReplayMessage(email: invite.email))
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }
}
