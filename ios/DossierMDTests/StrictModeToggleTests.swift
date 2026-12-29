import XCTest
@testable import DossierMD

/// The strict-mode toggle's order of work (`changeStrictMode`, Screens/SecurityScreen.swift).
/// The server charges a sign-in attempt when the proof starts and only the change settles it, so a
/// local failure must happen before the server is asked anything.
/// TWIN: Android `StrictModeToggleTest.kt` `aRecoveryCopyThatCannotBeBuiltStartsNoServerChallenge`
/// and `reEnablingRecoverySealsItsCopyBeforeTheChallengeAndSendsItOnlyWithTheProof`.
final class StrictModeToggleTests: XCTestCase {
    private let familyId = "11111111-2222-4333-8444-555555555555"

    private struct SealFailed: Error {}

    /// A recovery copy that failed to seal used to stop the flow AFTER the challenge,
    /// leaving the charged proof start unsettled (five lock the account). No start call now.
    func testARecoveryCopyThatCannotBeSealedStartsNoServerChallenge() async {
        var started = false
        var applied = false
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
                secretKey: nil,
                unlockKeys: { true },
                sealRecoveryCopy: { throw SealFailed() },
                challenge: { body in
                    started = true
                    return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
                },
                apply: { body in
                    applied = true
                    return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false)
                }
            )
            XCTFail("a copy that cannot be sealed must refuse")
        } catch {
            XCTAssertTrue(error is SealFailed, "got \(error)")
        }
        XCTAssertFalse(started, "no server start may be sent")
        XCTAssertFalse(applied)
    }

    /// Parity with Android `STRICT_RECOVERY_LOCKED`: when no copy can be built (keys locked, or no
    /// recovery key on this server) re-enabling is refused here, with Android's copy, and nothing
    /// is sent. iOS used to send the change without a copy.
    func testReEnablingWithNoRecoveryCopyIsRefusedAndSendsNothing() async {
        var started = false
        var applied = false
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
                secretKey: nil,
                unlockKeys: { true },
                sealRecoveryCopy: { nil },
                challenge: { body in
                    started = true
                    return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
                },
                apply: { body in
                    applied = true
                    return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false)
                }
            )
            XCTFail("re-enabling without a recovery copy must refuse")
        } catch let error as StrictModeRecoveryError {
            XCTAssertEqual(error.message, STRICT_RECOVERY_LOCKED)
            XCTAssertEqual(
                STRICT_RECOVERY_LOCKED,
                "Your encryption keys aren't unlocked on this device. Sign in again, then turn on 72-hour recovery."
            )
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertFalse(started, "no server start may be sent")
        XCTAssertFalse(applied, "no change may be sent")
    }

    /// Locked keys are opened in place, before the copy is sealed; the person is not sent away to
    /// sign in again. TWIN: Android `reEnablingRecoveryUnlocksTheKeysFirstAndCompletes`.
    func testReEnablingUnlocksTheKeysFirstAndCompletes() async throws {
        var order: [String] = []
        _ = try await changeStrictMode(
            familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
            secretKey: nil,
            unlockKeys: { order.append("unlock"); return true },
            sealRecoveryCopy: { order.append("seal"); return "sealed-copy" },
            challenge: { body in
                order.append("challenge")
                return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
            },
            apply: { body in
                order.append("apply")
                XCTAssertEqual(body.recovery_hsm_wrapped, "sealed-copy")
                return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false)
            }
        )
        XCTAssertEqual(order, ["unlock", "seal", "challenge", "apply"])
    }

    func testKeysThatStayLockedOrAWrongPasswordSendNothing() async {
        let cases: [(() async throws -> Bool, String)] = [
            ({ false }, STRICT_RECOVERY_LOCKED),
            ({ throw OpaqueAccount.wrongPasswordError }, STRICT_WRONG_PASSWORD),
        ]
        for (unlock, message) in cases {
            do {
                _ = try await changeStrictMode(
                    familyId: familyId, nextStrict: false, email: "pat@example.com", password: "some-password",
                    secretKey: nil,
                    unlockKeys: unlock,
                    sealRecoveryCopy: { XCTFail("sealed without keys"); return nil },
                    challenge: { _ in XCTFail("no server start may be sent"); throw SealFailed() },
                    apply: { _ in XCTFail("no change may be sent"); throw SealFailed() }
                )
                XCTFail("must refuse")
            } catch {
                XCTAssertEqual(strictModeFailureMessage(error), message)
            }
        }
    }

    /// The copy is sealed before the challenge; turning strict mode ON seals nothing.
    /// Changed with the parity fix: a challenge answered with no ceremony used to stop the flow
    /// (`authenticationFailed`), so this test pinned `["seal", "challenge"]` and failed on any
    /// `apply`. Android and web send the change without a proof then (a password-era account; the
    /// server applies its own recent-sign-in rule), so the order is now `seal, challenge, apply`
    /// and the change is checked to carry no proof.
    func testTheCopyIsSealedBeforeTheChallengeAndOnlyWhenReEnabling() async throws {
        var order: [String] = []
        var changes: [StrictTnoIn] = []
        let challenge: (StrictTnoIn) async throws -> StrictTnoOut = { body in
            order.append("challenge")
            XCTAssertNil(body.recovery_hsm_wrapped, "the challenge carries no copy")
            XCTAssertNil(body.strict_tno, "the challenge carries no change")
            // No ceremony in the answer: an account the server does not challenge.
            return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
        }
        let apply: (StrictTnoIn) async throws -> StrictTnoOut = { body in
            order.append("apply")
            changes.append(body)
            return StrictTnoOut(family_id: body.family_id, strict_tno: body.strict_tno ?? false, recovery_escrow_active: false, has_secret_key: false)
        }
        _ = try await changeStrictMode(
            familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
            secretKey: nil,
            unlockKeys: { true },
            sealRecoveryCopy: { order.append("seal"); return "sealed-copy" },
            challenge: challenge,
            apply: apply
        )
        XCTAssertEqual(order, ["seal", "challenge", "apply"])
        XCTAssertEqual(changes.last?.recovery_hsm_wrapped, "sealed-copy")

        order = []
        _ = try await changeStrictMode(
            familyId: familyId, nextStrict: true, email: "pat@example.com", password: "right-password",
            secretKey: nil,
            unlockKeys: { true },
            sealRecoveryCopy: { order.append("seal"); return "sealed-copy" },
            challenge: challenge,
            apply: apply
        )
        XCTAssertEqual(order, ["challenge", "apply"], "turning strict mode on seals no copy")
        XCTAssertNil(changes.last?.recovery_hsm_wrapped)
    }

    /// Parity with Android `anAccountTheServerDoesNotChallengeSendsTheChangeWithoutAProof` and web:
    /// no challenge in the answer, so the change goes without a proof. iOS used to throw
    /// `authenticationFailed` and send nothing.
    func testAnAccountTheServerDoesNotChallengeSendsTheChangeWithoutAProof() async throws {
        var sent: [StrictTnoIn] = []
        let out = try await changeStrictMode(
            familyId: familyId, nextStrict: true, email: "pat@example.com", password: "any-password",
            secretKey: nil,
            unlockKeys: { true },
            sealRecoveryCopy: { XCTFail("turning strict mode on seals nothing"); return nil },
            challenge: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false)
            },
            apply: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
            }
        )
        XCTAssertTrue(out.strict_tno)
        XCTAssertEqual(sent.count, 2)
        XCTAssertEqual(sent.last?.strict_tno, true)
        XCTAssertNil(sent.last?.rebind_ceremony_id)
        XCTAssertNil(sent.last?.rebind_ke3)
    }

    /// The second factor rides only a change that carries the OPAQUE proof (the proof shows the
    /// password, never the factor); an unchallenged change keeps the server's recent-sign-in rule
    /// and carries none. It is asked for once, before the proof starts (`testACancelledPasskeyPromptStartsNoProof`).
    /// TWIN: Android `theSecondFactorRidesTheChangeNotTheChallenge`.
    func testTheSecondFactorGoesOnlyWithAProof() async throws {
        var asked = 0
        var sent: [StrictTnoIn] = []
        _ = try await changeStrictMode(
            familyId: familyId, nextStrict: true, email: "pat@example.com", password: "any-password",
            secretKey: nil,
            unlockKeys: { true },
            sealRecoveryCopy: { nil },
            challenge: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false)
            },
            apply: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
            },
            secondFactor: { asked += 1; return SecondFactor(totpCode: "123456", passkey: nil) }
        )
        XCTAssertEqual(asked, 1)
        XCTAssertNil(sent.first?.totp_code, "the challenge never carries the factor")
        XCTAssertNil(sent.last?.totp_code)

        let factor = SecondFactor(totpCode: "123456", passkey: nil)
        let body = factor.on(StrictTnoIn(family_id: familyId, strict_tno: true, rebind_ceremony_id: "c", rebind_ke3: "k"))
        XCTAssertEqual(body.totp_code, "123456")
        XCTAssertEqual(body.rebind_ke3, "k")
        XCTAssertNil(body.passkey_handle)
        XCTAssertFalse(String(describing: factor).contains("123456"), "never logged")
    }

    /// A well-formed `rebind_ke2` that does not verify against the client's first message: the same
    /// outcome on this device as a wrong password against a real server. Built from the client's
    /// own KE1 points (blinded element as the evaluated element, ephemeral key as the server's), so
    /// every point decodes and the envelope check is what fails.
    private static func unverifiableKe2(forKe1 ke1B64: String?) throws -> String {
        let ke1 = try TnoCrypto.b64uDecode(try XCTUnwrap(ke1B64))
        XCTAssertEqual(ke1.count, 98)
        let ke2 = Data(ke1[0..<33]) + Data(count: 32) + Data(count: 97) + Data(count: 32)
            + Data(ke1[65..<98]) + Data(count: 32)
        XCTAssertEqual(ke2.count, TnoCrypto.opaqueKe2Len)
        return TnoCrypto.b64uEncode(ke2)
    }

    /// Parity with Android `aWrongPasswordIsRefusedOnTheDeviceAndTheChangeIsNeverSent` and web: a
    /// proof that does not verify shows "Incorrect current password." (iOS used to show the
    /// generic refusal), and the change is never sent.
    func testAWrongPasswordIsRefusedOnTheDeviceAndTheChangeIsNeverSent() async {
        var sent: [StrictTnoIn] = []
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: true, email: "pat@example.com", password: "wrong-password",
                secretKey: nil,
                unlockKeys: { true },
                sealRecoveryCopy: { nil },
                challenge: { body in
                    sent.append(body)
                    return StrictTnoOut(
                        family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: false,
                        rebind_ceremony_id: "ceremony-1", rebind_ke2: try Self.unverifiableKe2(forKe1: body.rebind_ke1)
                    )
                },
                apply: { body in
                    sent.append(body)
                    XCTFail("the change was sent without a valid proof")
                    return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
                }
            )
            XCTFail("a proof that does not verify must refuse")
        } catch let error as StrictModeProofError {
            XCTAssertEqual(error.message, STRICT_WRONG_PASSWORD)
            XCTAssertEqual(STRICT_WRONG_PASSWORD, "Incorrect current password.")
            XCTAssertEqual(strictModeFailureMessage(error), "Incorrect current password.")
        } catch {
            XCTFail("unexpected error \(error)")
        }
        XCTAssertEqual(sent.count, 1, "only the challenge may have been sent")
        XCTAssertNil(sent.first?.strict_tno)
    }

    /// Parity with Android `aCancelledPasskeyPromptStartsNoProof`: a mailed code and a sign-in attempt
    /// go with the first step of the password proof, so the passkey prompt comes before both.
    func testACancelledPasskeyPromptStartsNoProof() async {
        var started = 0
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
                secretKey: nil,
                unlockKeys: { started += 1; return true },
                sealRecoveryCopy: { "sealed-copy" },
                challenge: { _ in started += 1; throw SealFailed() },
                apply: { _ in started += 1; throw SealFailed() },
                secondFactor: { throw CancellationError() }
            )
            XCTFail("a closed passkey prompt must stop the change")
        } catch {
            XCTAssertTrue(error is CancellationError, "unexpected error \(error)")
        }
        XCTAssertEqual(started, 0)
    }

    /// Parity with Android `anAccountWithASecretKeyNamesItInTheRefusal`.
    func testAnAccountWithASecretKeyNamesItInTheRefusal() async {
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: true, email: "pat@example.com", password: "right-password",
                secretKey: "DM3-AAAAAA-AAAAAA-AAAAAA-AAAAAA",
                unlockKeys: { true },
                sealRecoveryCopy: { nil },
                challenge: { body in
                    StrictTnoOut(
                        family_id: body.family_id, strict_tno: false, recovery_escrow_active: true, has_secret_key: true,
                        rebind_ceremony_id: "ceremony-1", rebind_ke2: try Self.unverifiableKe2(forKe1: body.rebind_ke1)
                    )
                },
                apply: { _ in XCTFail("the change was sent without a valid proof"); throw SealFailed() }
            )
            XCTFail("a proof that does not verify must refuse")
        } catch let error as StrictModeProofError {
            XCTAssertEqual(error.message, "Incorrect current password or Secret Key.")
            XCTAssertEqual(error.message, STRICT_WRONG_PASSWORD_OR_KEY)
        } catch {
            XCTFail("unexpected error \(error)")
        }
    }

    /// Parity with Android `STRICT_RECOVERY_UNAVAILABLE`: a server with no recovery key is refused
    /// with its own sentence, not the locked-keys one, and nothing is sent. iOS used to treat it
    /// as a nil copy and tell the person their keys were not unlocked.
    func testAServerWithNoRecoveryKeyIsRefusedWithItsOwnSentenceAndSendsNothing() async {
        var started = false
        do {
            _ = try await changeStrictMode(
                familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
                secretKey: nil,
                unlockKeys: { true },
                sealRecoveryCopy: { throw StrictModeRecoveryError(message: STRICT_RECOVERY_UNAVAILABLE) },
                challenge: { body in
                    started = true
                    return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
                },
                apply: { _ in XCTFail("the change was sent without a recovery copy"); throw SealFailed() }
            )
            XCTFail("a server with no recovery key must refuse")
        } catch {
            XCTAssertEqual(strictModeFailureMessage(error), STRICT_RECOVERY_UNAVAILABLE)
            XCTAssertNotEqual(strictModeFailureMessage(error), STRICT_RECOVERY_LOCKED)
        }
        XCTAssertEqual(STRICT_RECOVERY_UNAVAILABLE, "72-hour recovery is not available on this server.")
        XCTAssertFalse(started, "no server start may be sent")
    }

    /// TWIN: Android `leavingStrictModeOnAServerWithoutRecoverySealsNothing`.
    func testLeavingStrictModeOnAServerWithoutRecoverySealsNothing() async throws {
        var sent: [StrictTnoIn] = []
        _ = try await changeStrictMode(
            familyId: familyId, nextStrict: false, email: "pat@example.com", password: "right-password",
            secretKey: nil,
            unlockKeys: { XCTFail("no keys are needed"); return false },
            sealRecoveryCopy: { XCTFail("no copy is sealed"); return nil },
            challenge: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: true, recovery_escrow_active: false, has_secret_key: false)
            },
            apply: { body in
                sent.append(body)
                return StrictTnoOut(family_id: body.family_id, strict_tno: false, recovery_escrow_active: false, has_secret_key: false)
            },
            noServerRecovery: true
        )
        XCTAssertEqual(sent.last?.strict_tno, false)
        XCTAssertNil(sent.last?.recovery_hsm_wrapped)
    }

    func testFailuresNeverShowRawText() {
        XCTAssertEqual(strictModeFailureMessage(URLError(.notConnectedToInternet)), "Could not save this change. Try again.")
        XCTAssertEqual(strictModeFailureMessage(TnoCryptoError.invalidInput("raw detail")), STRICT_UPDATE_FAILED)
        XCTAssertEqual(strictModeFailureMessage(StrictModeRecoveryError(message: STRICT_RECOVERY_LOCKED)), STRICT_RECOVERY_LOCKED)
    }
}
