import XCTest
@testable import DossierMD

final class InvitesTests: XCTestCase {
    func testInboxProofCopyMatchesWeb() {
        XCTAssertEqual(inviteInboxRequirement(), "They'll need a code sent to the invited email address before they can accept.")
        XCTAssertEqual(inviteProofSentCopy("robin@example.com"), "Check robin@example.com for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited.")
    }

    func testGiveLoginExplanationMatchesWeb() {
        XCTAssertEqual(giveLoginIntro("Robin"), "We'll email Robin an invite to set up their own login.")
        XCTAssertEqual(
            giveLoginIntro("Robin", emailConfigured: false),
            "Invite Robin to set up their own login. Email isn't set up here, so you'll get a link to share with them."
        )
        XCTAssertEqual(familyAccessNote("Robin"), "Everyone in your family can see and change each other's records, except private journals. For more privacy, Robin can start their own family and connect it to yours.")
    }

    func testDeliveryCopyMatchesWebAndNeverClaimsAnUnsentEmail() {
        let email = "robin@example.com"
        XCTAssertEqual(inviteDeliveryMessage("sent", "Robin", email), "We've sent an invite email to \(email). You can also copy the link and share it with Robin.")
        XCTAssertEqual(inviteDeliveryMessage("failed", "Robin", email), "We couldn't send the invite email to \(email). Copy the link and share it with Robin.")
        XCTAssertEqual(inviteDeliveryMessage("not_configured", "Robin", email), "No email was sent to \(email). Copy the link and share it with Robin.")
        XCTAssertEqual(inviteDeliveryMessage(nil, nil, email), "Copy the link and share it with them.")
        XCTAssertEqual(
            inviteDeliveryMessage("sent", "Robin", email, handover: true),
            "We've emailed \(email) to expect a link from you. The email doesn't contain the link, so copy it and send it to Robin yourself."
        )
    }

    // Tests/fixtures/capability_links_v1.json ↔ web invites.test.ts ↔ Android InvitesTest.kt.
    func testCapabilityLinksMatchTheSharedFixture() throws {
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "capability_links_v1", withExtension: "json"))
        let object = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let landings = try XCTUnwrap(object["landings"] as? [String: String])
        let invitePath = try XCTUnwrap(landings["invite"])
        for row in try XCTUnwrap(object["fragments"] as? [[String: String]]) {
            let token = try XCTUnwrap(row["token"])
            let fragment = try XCTUnwrap(row["fragment"])
            XCTAssertEqual(capabilityFragment(token), fragment, token)
            XCTAssertEqual(invitationLink(token, origin: "https://app.example.com"), "https://app.example.com\(invitePath)#\(fragment)")
        }
        for row in try XCTUnwrap(object["handover_fragments"] as? [[String: String]]) {
            let token = try XCTUnwrap(row["token"])
            let linkKey = try XCTUnwrap(row["link_key"])
            let fragment = try XCTUnwrap(row["fragment"])
            XCTAssertEqual(invitationLink(token, origin: "https://app.example.com", linkKey: linkKey), "https://app.example.com\(invitePath)#\(fragment)")
        }
        let link = invitationLink("secret-token", origin: "https://app.example.com")
        XCTAssertEqual(link.split(separator: "#").first.map(String.init), "https://app.example.com/accept-invite")
    }

    func testInvitationReadsTheEmailOutcome() throws {
        let json = #"{"id":"i1","family_id":"f1","email":"robin@example.com","role":"member","status":"pending","created_at":"2026-10-14","expires_at":"2026-10-21","email_delivery":"failed","kind":"graduation"}"#
        XCTAssertEqual(try JSONDecoder().decode(InvitationOut.self, from: Data(json.utf8)).kind, "graduation")
        XCTAssertEqual(try JSONDecoder().decode(InvitationOut.self, from: Data(json.utf8)).email_delivery, "failed")
        let handover = json.replacingOccurrences(of: #""kind":"#, with: #""token":"t","link_key":"k","kind":"#)
        XCTAssertEqual(try JSONDecoder().decode(InvitationOut.self, from: Data(handover.utf8)).link_key, "k")
    }
}
