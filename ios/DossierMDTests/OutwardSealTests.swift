import XCTest
@testable import DossierMD

// TWIN: Android `OutwardSealTest.kt` ↔ web `web/src/lib/outwardSeal.test.ts` ↔ server
// `tests/test_outward_seal.py`. All read ONE fixture, `tests/fixtures/outward_sharing_v1.json`
// (bundled as a test resource, project.yml), and every table in it is consumed
// (`testConsumesEveryTable`).
final class OutwardSealTests: XCTestCase {
    private var raw: [String: Any] = [:]
    private var consumed: Set<String> = ["version"]

    override func setUpWithError() throws {
        let url = try XCTUnwrap(Bundle(for: OutwardSealTests.self).url(forResource: "outward_sharing_v1", withExtension: "json"))
        raw = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        consumed = ["version"]
    }

    private func rows(_ key: String) throws -> [[String: Any]] {
        consumed.insert(key)
        return try XCTUnwrap(raw[key] as? [[String: Any]], key)
    }

    private func object(_ key: String) throws -> [String: Any] {
        consumed.insert(key)
        return try XCTUnwrap(raw[key] as? [String: Any], key)
    }

    private func hex(_ value: Any?) throws -> Data? {
        guard let s = value as? String else { return nil }
        return try TnoCrypto.hexToBytes(s)
    }

    private func h(_ d: Data) -> String { TnoCrypto.bytesToHex(d).lowercased() }

    func testConstantsMatch() throws {
        let c = try object("constants")
        XCTAssertEqual(c["magic"] as? String, String(decoding: OutwardSeal.magic, as: UTF8.self))
        XCTAssertEqual(c["envelope_version"] as? Int, Int(OutwardSeal.version))
        XCTAssertEqual(c["header_len"] as? Int, OutwardSeal.headerLen)
        XCTAssertEqual(c["aad_prefix"] as? String, String(decoding: OutwardSeal.aadPrefix, as: UTF8.self))
        XCTAssertEqual(c["password_alphabet"] as? String, OutwardSeal.passwordAlphabet)
        XCTAssertEqual(c["password_length"] as? Int, OutwardSeal.passwordLength)
        XCTAssertEqual(c["kdf_params"] as? String, OutwardSeal.kdfParams)
        for (purpose, code) in try XCTUnwrap(c["purposes"] as? [String: Int]) {
            XCTAssertEqual(OutwardSeal.purposeCodes[purpose], UInt8(code), purpose)
        }
        for (purpose, flags) in try XCTUnwrap(c["allowed_flags"] as? [String: [Int]]) {
            XCTAssertEqual(OutwardSeal.allowedFlags[purpose], Set(flags.map(UInt8.init)), purpose)
        }
    }

    func testPasswordNormalisation() throws {
        for row in try rows("password_norm") {
            XCTAssertEqual(OutwardSeal.normPassword(row["input"] as! String), row["normalised"] as? String, "\(row["input"]!)")
        }
    }

    func testGeneratedPasswordsAreThreeGroupsOfFourFromTheAlphabet() {
        let alphabet = Set(OutwardSeal.passwordAlphabet)
        for _ in 0..<200 {
            let pw = OutwardSeal.generatePassword()
            let groups = pw.split(separator: "-", omittingEmptySubsequences: false)
            XCTAssertEqual(groups.map(\.count), [4, 4, 4], pw)
            XCTAssertTrue(groups.joined().allSatisfy { alphabet.contains($0) }, pw)
            XCTAssertEqual(OutwardSeal.normPassword(pw), groups.joined())
        }
    }

    func testPasswordKdf() throws {
        for row in try rows("password_kdf") {
            XCTAssertEqual(OutwardSeal.normPassword(row["password"] as! String), row["normalised"] as? String)
            let keys = try OutwardSeal.passwordKeys(row["password"] as! String, salt: try XCTUnwrap(try hex(row["salt"])))
            XCTAssertEqual(h(keys.pwMaster), row["pw_master"] as? String)
            XCTAssertEqual(h(keys.pwRoot), row["pw_root"] as? String)
            XCTAssertEqual(h(keys.auth), row["auth"] as? String)
            XCTAssertEqual(TnoCrypto.b64uEncode(keys.auth), row["auth_b64u"] as? String)
            XCTAssertEqual(h(keys.verifier), row["verifier"] as? String)
        }
        XCTAssertThrowsError(try OutwardSeal.passwordKeys("ABCD-EFGH-JKMI", salt: Data(count: 16)))
    }

    func testContentKeys() throws {
        for row in try rows("cek") {
            let cek = try OutwardSeal.deriveCek(purpose: row["purpose"] as! String, blobId: row["blob_id"] as! String,
                                                blobSalt: try XCTUnwrap(try hex(row["blob_salt"])),
                                                kLink: try hex(row["k_link"]), pwRoot: try hex(row["pw_root"]))
            XCTAssertEqual(h(cek), row["cek"] as? String, row["info"] as? String ?? "")
        }
        let blob = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0", key = Data(repeating: 1, count: 32), salt = Data(count: 16)
        XCTAssertThrowsError(try OutwardSeal.deriveCek(purpose: "schedule", blobId: blob, blobSalt: salt, kLink: key, pwRoot: nil))
        XCTAssertThrowsError(try OutwardSeal.deriveCek(purpose: "emergency", blobId: blob, blobSalt: salt, kLink: nil, pwRoot: key))
        XCTAssertThrowsError(try OutwardSeal.deriveCek(purpose: "report", blobId: blob, blobSalt: salt, kLink: nil, pwRoot: nil))
    }

    func testEnvelopesSealByteForByteAndOpen() throws {
        for row in try rows("envelope") {
            let name = row["name"] as! String
            let kLink = try hex(row["k_link"]), pwRoot = try hex(row["pw_root"])
            let meta = try XCTUnwrap(JSONSerialization.jsonObject(with: Data((row["meta_json"] as! String).utf8)) as? [String: Any])
            let rebuilt = OutwardSeal.metaJson(asOf: meta["as_of"] as! String, contentType: meta["content_type"] as! String,
                                               filename: meta["filename"] as? String, subjectLabel: meta["subject_label"] as? String)
            XCTAssertEqual(String(decoding: rebuilt, as: UTF8.self), row["meta_json"] as? String, name)
            let frame = OutwardSeal.frame(meta: rebuilt, body: try XCTUnwrap(try hex(row["body"])))
            XCTAssertEqual(h(frame), row["frame"] as? String, name)
            let env = try OutwardSeal.seal(purpose: row["purpose"] as! String, blobId: row["blob_id"] as! String, plaintext: frame,
                                           kLink: kLink, pwRoot: pwRoot, blobSalt: try hex(row["blob_salt"]), nonce: try hex(row["nonce"]))
            XCTAssertEqual(h(env), row["envelope"] as? String, name)
            XCTAssertEqual(h(env.prefix(OutwardSeal.headerLen)), row["header"] as? String, name)
            if let kLink { XCTAssertEqual(TnoCrypto.b64uEncode(kLink), row["k_link_b64u"] as? String, name) }
            let opened = try OutwardSeal.openEnvelope(try XCTUnwrap(try hex(row["envelope"])), kLink: kLink, pwRoot: pwRoot,
                                                      expectPurpose: row["purpose"] as? String, expectBlobId: row["blob_id"] as? String)
            let unframed = try OutwardSeal.unframe(opened)
            XCTAssertEqual(unframed.metaBytes, rebuilt, name)
            XCTAssertEqual(h(unframed.body), row["body"] as? String, name)
        }
    }

    func testAHeaderNotMatchingTheReservationIsRefused() throws {
        let row = try XCTUnwrap(try rows("envelope").first)
        let env = try XCTUnwrap(try hex(row["envelope"]))
        let kLink = try hex(row["k_link"])
        XCTAssertThrowsError(try OutwardSeal.openEnvelope(env, kLink: kLink, pwRoot: nil, expectPurpose: "document")) {
            XCTAssertEqual($0 as? OutwardSealError, .header("purpose mismatch"))
        }
        XCTAssertThrowsError(try OutwardSeal.openEnvelope(env, kLink: kLink, pwRoot: nil,
                                                          expectBlobId: "00000000-0000-4000-8000-000000000000")) {
            XCTAssertEqual($0 as? OutwardSealError, .header("blob id mismatch"))
        }
    }

    func testNegativesFailWhereTheFixtureSays() throws {
        for row in try rows("negative") {
            let name = row["name"] as! String
            let env = try XCTUnwrap(try hex(row["envelope"]))
            if row["fails_at"] as? String == "header" {
                XCTAssertThrowsError(try OutwardSeal.parseHeader(env), name)
            }
            XCTAssertThrowsError(try OutwardSeal.openEnvelope(env, kLink: try hex(row["k_link"]), pwRoot: try hex(row["pw_root"])), name)
        }
    }

    func testValuesWrappedUnderAFamilyKey() throws {
        for row in try rows("wrap") {
            let name = row["name"] as! String
            let aadText = row["aad"] as! String
            let parts = aadText.split(separator: "|").map(String.init)
            let built = name == "schedule"
                ? OutwardSeal.scheduleKeyAad(familyId: parts[1], scheduleId: parts[2])
                : OutwardSeal.emergencyKeyAad(grantId: parts[1], epoch: Int(parts[2])!)
            XCTAssertEqual(built, Data(aadText.utf8), name)
            let dk = try XCTUnwrap(try hex(row["dk"]))
            let value = try OutwardSeal.wrapUnderFamilyKey(dk, slot: UInt8(row["slot"] as! Int), secret: try XCTUnwrap(try hex(row["secret"])),
                                                           aad: built, nonce: try hex(row["nonce"]))
            XCTAssertEqual(h(value), row["value"] as? String, name)
            let (slot, secret) = try OutwardSeal.unwrapUnderFamilyKey(dk, value: value, aad: built)
            XCTAssertEqual(Int(slot), row["slot"] as? Int)
            XCTAssertEqual(h(secret), row["secret"] as? String)
            XCTAssertThrowsError(try OutwardSeal.unwrapUnderFamilyKey(dk, value: value, aad: Data("other".utf8)))
        }
    }

    func testEmergencyKeysAndTheV5ShareBFrame() throws {
        let e = try object("emergency")
        let gid = e["grant_id"] as! String, fid = e["family_id"] as! String, epoch = e["epoch"] as! Int
        let k = OutwardSeal.emergencyKey(shareA: try XCTUnwrap(try hex(e["share_a"])), shareB: try XCTUnwrap(try hex(e["share_b"])),
                                         familyId: fid, grantId: gid, epoch: epoch)
        XCTAssertEqual(h(k), e["k_emergency"] as? String)
        XCTAssertEqual(h(OutwardSeal.contactHash(e["owner_email"] as! String)), e["contact_hash"] as? String)
        let frame = try OutwardSeal.shareBFrameV5(grantId: gid, ownerId: e["owner_id"] as! String,
                                                  contact: try XCTUnwrap(try hex(e["contact_hash"])),
                                                  delaySeconds: e["delay_seconds"] as! Int, epoch: epoch,
                                                  shareB: try XCTUnwrap(try hex(e["share_b"])))
        XCTAssertEqual(h(frame), e["share_b_frame_v5"] as? String)
        XCTAssertEqual(String(decoding: OutwardSeal.shareAAad(grantId: gid, epoch: epoch), as: UTF8.self), e["share_a_aad"] as? String)
        XCTAssertEqual(String(decoding: OutwardSeal.shareBAad(grantId: gid, epoch: epoch), as: UTF8.self), e["share_b_aad"] as? String)
        XCTAssertEqual(String(decoding: OutwardSeal.shareBReleaseAad(grantId: gid, requestId: e["request_id"] as! String, epoch: epoch),
                              as: UTF8.self), e["share_b_release_aad"] as? String)
    }

    /// The owner builds the keys; a stand-in recovery service re-wraps Share B for the release;
    /// the contact joins both and derives the same K_emergency the owner sealed.
    func testTheContactDerivesTheOwnersEmergencyKeyFromARelease() throws {
        let e = try object("emergency")
        let gid = e["grant_id"] as! String, fid = e["family_id"] as! String, epoch = e["epoch"] as! Int
        let rid = e["request_id"] as! String
        let contact = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 &+ 3) }))
        let recovery = try TnoCrypto.xwingKeygenDerand(Data((0..<32).map { UInt8($0 &+ 77) }))
        let dk = Data(repeating: 0x5a, count: 32)
        let keys = try OutwardSeal.buildEmergencyKeys(familyId: fid, grantId: gid, epoch: epoch, ownerId: e["owner_id"] as! String,
                                                      ownerEmail: e["owner_email"] as! String, delaySeconds: 86400,
                                                      contactPubVault: contact.publicKey, pubRecovery: recovery.publicKey,
                                                      familyKey: dk, includePrivate: false)
        XCTAssertEqual([keys.wrappedShareA.count, keys.wrappedShareB.count, keys.wrappedEmergencyKey.count], [1180, 1258, 61])
        let frame = try TnoCrypto.unwrapKeyFromXwing(recipientKeypair: recovery, wrapped: keys.wrappedShareB,
                                                     aad: OutwardSeal.shareBAad(grantId: gid, epoch: epoch))
        let release = try TnoCrypto.wrapKeyToXwing(recipientPubKey: contact.publicKey, secretBytes: Data(frame.suffix(32)),
                                                   aad: OutwardSeal.shareBReleaseAad(grantId: gid, requestId: rid, epoch: epoch))
        let fromContact = try OutwardSeal.contactEmergencyKey(contactVault: contact, ownerFamilyId: fid, grantId: gid, requestId: rid,
                                                              epoch: epoch, wrappedShareA: keys.wrappedShareA, wrappedShareBRelease: release)
        let (_, fromOwner) = try OutwardSeal.unwrapUnderFamilyKey(dk, value: keys.wrappedEmergencyKey,
                                                                  aad: OutwardSeal.emergencyKeyAad(grantId: gid, epoch: epoch))
        XCTAssertEqual(fromContact, fromOwner)
    }

    func testALinkKeyOnlyAndAPasswordOnlyCopyNeverShareAKey() throws {
        let key = Data(repeating: 7, count: 32), salt = Data(repeating: 1, count: 16)
        let blob = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
        let asLink = try OutwardSeal.deriveCek(purpose: "report", blobId: blob, blobSalt: salt, kLink: key, pwRoot: nil)
        let asPassword = try OutwardSeal.deriveCek(purpose: "schedule", blobId: blob, blobSalt: salt, kLink: nil, pwRoot: key)
        XCTAssertNotEqual(asLink, asPassword)
    }

    func testTheRecipientUrlCarriesTheTokenAndKeyInTheFragment() throws {
        let row = try XCTUnwrap(try rows("envelope").first)
        let url = OutwardSeal.recipientUrl(origin: "https://app.example.org/", purpose: "report", token: "ab+c/=",
                                           kLink: try XCTUnwrap(try hex(row["k_link"])))
        XCTAssertEqual(url, "https://app.example.org/report#token=ab%2Bc%2F%3D&k=\(row["k_link_b64u"] as! String)")
        XCTAssertTrue(OutwardSeal.recipientUrl(origin: "https://x.test", purpose: "document", token: "t", kLink: Data(count: 32))
            .hasPrefix("https://x.test/share#token=t&k="))
    }

    /// The recipient URL is built on this device's own origin from the fixture's cases; the server's
    /// key-less URL is only a check (same origin and different → refused; another origin → ignored).
    func testRecipientUrlsMatchTheFixtureOnThisDevicesOwnOrigin() throws {
        let table = try object("url")
        let base = try XCTUnwrap(table["web_base"] as? String)
        let landings = try XCTUnwrap(table["landings"] as? [String: String])
        let cases = try XCTUnwrap(table["cases"] as? [[String: Any]])
        XCTAssertFalse(cases.isEmpty)
        for row in cases {
            let purpose = row["purpose"] as! String, token = row["token"] as! String
            let k = try TnoCrypto.b64uDecode(row["k"] as! String)
            let keyless = row["url"] as! String, keyed = row["url_with_key"] as! String
            XCTAssertTrue(keyless.hasPrefix(base + landings[purpose]!), purpose)
            XCTAssertEqual(try OutwardSeal.keyedLinkUrl(serverUrl: keyless, purpose: purpose, token: token, kLink: k, origin: base), keyed)
            XCTAssertEqual(try OutwardSeal.keyedLinkUrl(serverUrl: nil, purpose: purpose, token: token, kLink: k, origin: base), keyed)
            // A host the server named is never used: the device's own origin carries the key.
            XCTAssertEqual(try OutwardSeal.keyedLinkUrl(serverUrl: "https://evil.example/report#token=x", purpose: purpose,
                                                        token: token, kLink: k, origin: base), keyed)
            XCTAssertThrowsError(try OutwardSeal.keyedLinkUrl(serverUrl: base + "/elsewhere#token=x", purpose: purpose,
                                                              token: token, kLink: k, origin: base))
        }
    }

    /// An upload is checked against its reservation first: purpose, flags and blob id.
    func testAnEnvelopeIsUploadedOnlyWhenItsHeaderMatchesTheReservation() throws {
        let blob = "0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"
        let key = Data(repeating: 1, count: 32)
        let envelope = try OutwardSeal.seal(purpose: "document", blobId: blob, plaintext: Data("x".utf8), kLink: key, pwRoot: key)
        XCTAssertNoThrow(try OutwardSeal.requireHeader(envelope, purpose: "document", flags: 3, blobId: blob))
        XCTAssertThrowsError(try OutwardSeal.requireHeader(envelope, purpose: "report", flags: 3, blobId: blob))
        XCTAssertThrowsError(try OutwardSeal.requireHeader(envelope, purpose: "document", flags: 1, blobId: blob))
        XCTAssertThrowsError(try OutwardSeal.requireHeader(envelope, purpose: "document", flags: 3,
                                                           blobId: "00000000-0000-4000-8000-000000000001"))
        XCTAssertThrowsError(try OutwardSeal.requireHeader(envelope.prefix(20), purpose: "document", flags: 3, blobId: blob))
    }

    /// The report is sealed as the exact bytes the server sent, never re-encoded.
    func testTheReportIsTakenVerbatimFromThePrepareAnswer() {
        let body = Data(#"{"a":1,"report":{"sections":["labs"],"s":"}\"{","n":[1,{"x":null}]} ,"z":"report"}"#.utf8)
        XCTAssertEqual(OutwardSeal.rawJsonMember(body, key: "report").map { String(decoding: $0, as: UTF8.self) },
                       #"{"sections":["labs"],"s":"}\"{","n":[1,{"x":null}]}"#)
        XCTAssertNil(OutwardSeal.rawJsonMember(Data(#"{"report":null}"#.utf8), key: "report"))
        XCTAssertNil(OutwardSeal.rawJsonMember(Data(#"{"x":{"report":1}}"#.utf8), key: "report"))
    }

    // MARK: - Safety codes and the approval record

    func testSafetyCodesMatchTheFixture() throws {
        for row in try rows("safety_code") {
            let family = row["family_id"] as! String
            let pub = try XCTUnwrap(try hex(row["pub_vault"]))
            let code = OutwardSeal.safetyCode(familyId: family, pubVault: pub)
            XCTAssertEqual(code, row["code"] as? String, family)
            XCTAssertEqual(code.count, 35)
            XCTAssertEqual(row["hash_input_prefix"] as? String, "dm-vault-safety-v1|\(family.lowercased())|")
            XCTAssertNotEqual(OutwardSeal.safetyCode(familyId: family, pubVault: pub + Data([0])), code, "the key changes the code")
        }
    }

    private func fixtureApproval(_ a: [String: Any]) throws -> OutwardSeal.EmergencyApproval {
        OutwardSeal.EmergencyApproval(
            seq: a["seq"] as! Int, grantId: a["grant_id"] as! String, connectionId: a["connection_id"] as! String,
            contactFamilyId: a["contact_family_id"] as! String,
            contactKeySha256: OutwardSeal.contactKeySha256(try XCTUnwrap(try hex(a["contact_pub_vault"]))),
            memberId: a["member_id"] as! String, delayHours: a["delay_hours"] as! Int,
            includePrivate: a["include_private"] as! Bool)
    }

    func testTheApprovalSealsByteForByteAndOpens() throws {
        let a = try object("approval")
        let dk = try XCTUnwrap(try hex(a["dk"]))
        let family = a["family_id"] as! String, grant = a["grant_id"] as! String
        let approval = try fixtureApproval(a)
        XCTAssertEqual(OutwardSeal.emergencyApprovalAad(familyId: family, grantId: grant), Data((a["aad"] as! String).utf8))
        XCTAssertEqual(String(decoding: approval.json(), as: UTF8.self), a["plaintext"] as? String)
        let value = try OutwardSeal.sealEmergencyApproval(dk: dk, slot: UInt8(a["slot"] as! Int), familyId: family,
                                                          approval: approval, nonce: try hex(a["nonce"]))
        XCTAssertEqual(h(value), a["value"] as? String)
        XCTAssertEqual(TnoCrypto.b64uEncode(value), a["value_b64u"] as? String)
        XCTAssertLessThanOrEqual(value.count, a["max_len"] as! Int)
        XCTAssertEqual(OutwardSeal.openEmergencyApproval(value, familyId: family, grantId: grant) { _ in dk }, approval)
        // Bound to its family and grant, and to the family key.
        XCTAssertNil(OutwardSeal.openEmergencyApproval(value, familyId: family, grantId: a["member_id"] as! String) { _ in dk })
        XCTAssertNil(OutwardSeal.openEmergencyApproval(value, familyId: a["contact_family_id"] as! String, grantId: grant) { _ in dk })
        XCTAssertNil(OutwardSeal.openEmergencyApproval(value, familyId: family, grantId: grant) { _ in Data(count: 32) })
        XCTAssertNil(OutwardSeal.openEmergencyApproval(value, familyId: family, grantId: grant) { _ in nil })
        // The sequence sits directly after "v", and an out-of-range one is never sealed.
        XCTAssertEqual(approval.seq, 3)
        XCTAssertTrue((a["plaintext"] as! String).hasPrefix(#"{"v":1,"seq":3,"grant_id":"#))
        for seq in [0, -1, 2_147_483_648] {
            let out = OutwardSeal.EmergencyApproval(seq: seq, grantId: grant, connectionId: approval.connectionId,
                                                    contactFamilyId: approval.contactFamilyId, contactKeySha256: approval.contactKeySha256,
                                                    memberId: approval.memberId, delayHours: 24, includePrivate: false)
            XCTAssertThrowsError(try OutwardSeal.sealEmergencyApproval(dk: dk, slot: 1, familyId: family, approval: out), "seq \(seq)")
        }
    }

    func testAnApprovalWithAWrongTypeOrVersionDoesNotParse() {
        let good = #"{"v":1,"seq":1,"grant_id":"g","connection_id":"c","contact_family_id":"f","contact_key_sha256":"aa","member_id":"m","delay_hours":24,"include_private":false}"#
        XCTAssertNotNil(OutwardSeal.EmergencyApproval.parse(Data(good.utf8)))
        XCTAssertEqual(OutwardSeal.EmergencyApproval.parse(Data(good.replacingOccurrences(of: #""seq":1"#, with: #""seq":2147483647"#).utf8))?.seq,
                       2_147_483_647)
        for bad in [good.replacingOccurrences(of: #""v":1"#, with: #""v":2"#),
                    good.replacingOccurrences(of: #""delay_hours":24"#, with: #""delay_hours":"24""#),
                    good.replacingOccurrences(of: #""delay_hours":24"#, with: #""delay_hours":24.5"#),
                    good.replacingOccurrences(of: #""include_private":false"#, with: #""include_private":0"#),
                    good.replacingOccurrences(of: #","member_id":"m""#, with: ""),
                    // Seq is a whole number from 1 to 2^31-1, never a string or boolean.
                    good.replacingOccurrences(of: #""seq":1,"#, with: ""),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":0"#),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":-1"#),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":2147483648"#),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":"1""#),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":true"#),
                    good.replacingOccurrences(of: #""seq":1"#, with: #""seq":1.5"#),
                    "[]", "not json"] {
            XCTAssertNil(OutwardSeal.EmergencyApproval.parse(Data(bad.utf8)), bad)
        }
    }

    func testConsumesEveryTable() throws {
        try testConstantsMatch(); try testPasswordNormalisation(); try testPasswordKdf(); try testContentKeys()
        try testEnvelopesSealByteForByteAndOpen(); try testNegativesFailWhereTheFixtureSays()
        try testValuesWrappedUnderAFamilyKey(); try testEmergencyKeysAndTheV5ShareBFrame()
        try testRecipientUrlsMatchTheFixtureOnThisDevicesOwnOrigin()
        try testSafetyCodesMatchTheFixture(); try testTheApprovalSealsByteForByteAndOpens()
        consumed.insert("copy") // OutwardSharingTests
        XCTAssertEqual(Set(raw.keys), consumed)
    }
}
