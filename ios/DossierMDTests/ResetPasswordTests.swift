import XCTest
@testable import DossierMD

/// An opened password-reset link. TWIN: Android `ResetPasswordScreenTest.kt`, on the same
/// `tests/fixtures/reset_links_v1.json`.
@MainActor final class ResetPasswordTests: XCTestCase {
    override func tearDown() async throws { PendingReset.shared.close() }

    func testTakesOnlyAnExactLinkToAnOfficialServer() throws {
        let url = try XCTUnwrap(Bundle(for: ResetPasswordTests.self).url(forResource: "reset_links_v1", withExtension: "json"))
        let raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let rows = try XCTUnwrap(raw["links"] as? [[String: Any]])
        XCTAssertGreaterThan(rows.count, 10)
        for row in rows {
            let address = try XCTUnwrap(row["url"] as? String)
            let link = resetLinkFromUrl(address)
            XCTAssertEqual(link?.env?.rawValue, row["region"] as? String, address)
            XCTAssertEqual(link?.token, row["token"] as? String, address)
        }
        let link = try XCTUnwrap(resetLinkFromUrl("https://app.eu.dossiermd.com/reset#token=secret"))
        XCTAssertFalse("\(link)".contains("secret"))
    }

    func testAStartedResetIsNotReplacedByAnotherLink() {
        let pending = PendingReset.shared
        pending.open(ResetLink(token: "one", env: nil))
        pending.open(ResetLink(token: "two", env: nil))
        XCTAssertEqual(pending.link?.token, "two")
        pending.started = true
        pending.open(ResetLink(token: "three", env: nil))
        XCTAssertEqual(pending.link?.token, "two")
        pending.close()
        pending.open(ResetLink(token: "four", env: nil))
        XCTAssertEqual(pending.link?.token, "four")
    }

    func testThePhraseOpensOnlyItsOwnFamily() throws {
        let familyId = "5f1e2d3c-4b5a-4968-8776-a5b4c3d2e1f0"
        let phrase = "abandon ability able about above absent absorb abstract absurd abuse access accident"
        let bundle = Data((0..<128).map { UInt8($0 + 1) })
        let wrapped = try TnoCrypto.wrapRecoveryKeyV4(recoveryKey: phrase, familyId: familyId, vkBundle: bundle)
        let pubVault = try TnoCrypto.xwingKeygenDerand(Data(bundle[32..<64])).publicKey
        var family = ResetFamilyOut(family_id: familyId, key_epoch: 1, role: "owner", sole_key_holder: true,
                                    pub_vault: TnoCrypto.b64uEncode(pubVault), recovery_wrapped: TnoCrypto.b64uEncode(wrapped))
        XCTAssertEqual(try recoverFamilyBundleFromPhrase(family, phrase), bundle)
        XCTAssertThrowsError(try recoverFamilyBundleFromPhrase(family, "not the right words")) {
            XCTAssertEqual(($0 as? OpaqueResetRefusal)?.message, RECOVERY_PHRASE_MISMATCH)
        }
        // The phrase opens the wrap, but the wrap is not the family's current key.
        family.pub_vault = TnoCrypto.b64uEncode(try TnoCrypto.xwingKeygenDerand(Data(repeating: 9, count: 32)).publicKey)
        XCTAssertThrowsError(try recoverFamilyBundleFromPhrase(family, phrase))
    }

    func testAPastedLinkGoesOnlyToTheServerItNames() throws {
        let eu = "https://app.eu.dossiermd.com/api/", own = "https://health.example.org/api/"
        guard case .ready(let us) = pastedResetLink(" https://app.us.dossiermd.com/reset#token=abc ", serverUrl: eu) else { return XCTFail("refused") }
        XCTAssertEqual(us.env, .prodUs)
        XCTAssertEqual(pastedResetLink("https://health.example.org/reset#token=abc", serverUrl: eu), .refused(resetWrongServer("health.example.org")))
        guard case .ready(let mine) = pastedResetLink("https://health.example.org/reset#token=abc", serverUrl: own) else { return XCTFail("refused") }
        XCTAssertEqual(mine.token, "abc")
        XCTAssertNil(mine.env)
        XCTAssertEqual(pastedResetLink("https://health.example.org:8443/reset#token=abc", serverUrl: own),
                       .refused(resetWrongServer("health.example.org:8443")))
        XCTAssertEqual(pastedResetLink("two words", serverUrl: own), .refused(RECOVERY_RESET_LINK_INVALID))
    }

    func testTheOtherRegionCopyNamesTheServer() {
        XCTAssertEqual(resetOtherServer("United States", signedIn: false), "This reset link is for an account in United States.")
        XCTAssertEqual(resetUseRegion("United States"), "Continue in United States")
    }
}
