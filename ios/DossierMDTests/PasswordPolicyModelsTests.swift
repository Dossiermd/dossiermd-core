import XCTest
@testable import DossierMD

// TWIN: Android PasswordPolicyModelsTest.kt; every declared 422 alternative.
final class PasswordPolicyModelsTests: XCTestCase {
    func testPolicyRefusalRoundTrip() throws {
        let bytes = Data(#"{"detail":{"code":"password_length","field":"new_password","message":"Use 12 to 256 characters."}}"#.utf8)
        let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
        guard case .policy(let value) = model.detail else { return XCTFail("Expected policy") }
        XCTAssertEqual(value.code, "password_length")
        XCTAssertEqual(value.field, "new_password")
        XCTAssertEqual(try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: JSONEncoder().encode(model)), model)
    }

    func testValidationArrayWithMixedLocationAndOptionalContext() throws {
        let bytes = Data(#"{"detail":[{"loc":["body",0,"email"],"msg":"Invalid email","type":"value_error","ctx":{"reason":"format"}}]}"#.utf8)
        let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
        guard case .validation(let issues) = model.detail else { return XCTFail("Expected issues") }
        XCTAssertEqual(issues[0].loc[1], .number(0))
        XCTAssertEqual(issues[0].ctx?["reason"], .string("format"))
        XCTAssertEqual(try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: JSONEncoder().encode(model)), model)
    }

    func testAccountPolicyChangeIsNotAPasswordError() throws {
        let bytes = Data(#"{"detail":{"code":"account_policy_changed","message":"The account policy has changed. Review it and confirm again."}}"#.utf8)
        let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
        guard case .accountPolicy(let value) = model.detail else { return XCTFail("Expected account policy") }
        XCTAssertEqual(value.code, "account_policy_changed")
        XCTAssertEqual(try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: JSONEncoder().encode(model)), model)
    }

    func testPlainStringRefusalsAreNotPasswordErrors() throws {
        for message in ["a name is required", "You must be 18 or older to create an account."] {
            let bytes = try JSONSerialization.data(withJSONObject: ["detail": message])
            let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
            guard case .message(let value) = model.detail else { return XCTFail("Expected message") }
            XCTAssertEqual(value, message)
            XCTAssertEqual(try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: JSONEncoder().encode(model)), model)
        }
    }

    func testOnlyTheThreePasswordCodesDecodeAsPasswordPolicyErrors() throws {
        for code in ["password_too_common", "password_contains_context", "password_length"] {
            let message = code == "password_length" ? "Use 12 to 256 characters." :
                "Choose a less predictable password. Avoid common passwords, your name, your email address and DossierMD."
            let bytes = try JSONSerialization.data(withJSONObject: ["detail": [
                "code": code, "field": "password", "message": message
            ]])
            let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
            guard case .policy(let value) = model.detail else { return XCTFail("Expected policy") }
            XCTAssertEqual(value.code, code)
            XCTAssertEqual(value.message, message)
        }
        let bytes = Data(#"{"detail":{"code":"other_policy","field":"password","message":"A different refusal."}}"#.utf8)
        let model = try JSONDecoder().decode(PasswordPolicyErrorOut.self, from: bytes)
        if case .policy = model.detail { XCTFail("Unknown code is not a password error") }
    }
}
