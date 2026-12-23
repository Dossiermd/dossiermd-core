import XCTest
@testable import DossierMD

/// Change email and the reissue dialog's in-flight lock.
///
/// A change-email commits before it answers, so a lost answer says nothing about whether the address
/// changed — "check your password" sent people back to a password that was fine. And the success path
/// signs out, which deletes the unsent queue, so the dialog carries the sign-out warning. The reissue
/// dialog must not close mid-flight: a phrase that lands in a closed sheet is the only copy lost.
/// TWIN: Android ui/Screens.kt `ChangeEmailDialog` (same strings).
final class ChangeEmailCopyTests: XCTestCase {
    private static func json(_ status: Int, _ detail: String = "refused") -> ApiError {
        .http(status: status, body: #"{"detail":"\#(detail)"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
    }

    private static func html(_ status: Int) -> ApiError {
        .http(status: status, body: "<html>blocked</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)
    }

    private static let unconfirmed =
        "We couldn't confirm the change. If you get signed out, sign in with your new email; otherwise try again."

    func testALostChangeEmailAnswerNeverBlamesThePassword() {
        let lost: [Error] = [
            URLError(.timedOut), URLError(.notConnectedToInternet), Self.html(503), Self.json(500), Self.json(503),
        ]
        for error in lost {
            XCTAssertEqual(Self.unconfirmed, changeEmailFailureMessage(error), "\(error)")
        }
    }

    func testAWrongPasswordStillSaysSo() {
        XCTAssertEqual(
            "Couldn't change email — check your password, or it may be in use.",
            changeEmailFailureMessage(Self.json(403, "current password is incorrect"))
        )
    }

    /// Dropping any of these compiles and brings its bug back: the email dialog blames the password
    /// or signs out over unsent entries unwarned; the reissue sheet closes mid-flight.
    func testTheScreensWireTheChangeEmailAndReissueFixes() throws {
        let screens = URL(fileURLWithPath: #filePath)
            .deletingLastPathComponent().deletingLastPathComponent()
            .appendingPathComponent("DossierMD/Screens")
        let calls: [String: [String]] = [
            "AccountDialogs.swift": [
                "self.error = changeEmailFailureMessage(error)",
                "ErrorText(unsentWarning)",
            ],
            "SecurityScreen.swift": [
                "unsentWarning = await vm.signOutQueueLine()",
                "unsentWarning: unsentWarning",
                ".interactiveDismissDisabled(busy)",
                "Button(\"Cancel\") { ownerCode.clear(); onDismiss() }\n                            .disabled(busy)",
            ],
        ]
        for (name, needed) in calls {
            let source = try String(contentsOf: screens.appendingPathComponent(name), encoding: .utf8)
            for call in needed {
                XCTAssertTrue(source.contains(call), "\(name) no longer has `\(call)`")
            }
        }
    }
}
