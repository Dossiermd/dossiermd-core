import XCTest
@testable import DossierMD
final class StepUpPasskeysTests: XCTestCase {
    func testPayloadsMatchGeneratedDTOFieldsWithFactorOnlyOnCompletion() throws {
        let contractURL=URL(fileURLWithPath:#filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent().appendingPathComponent("openapi.json")
        let contract=try XCTUnwrap(JSONSerialization.jsonObject(with:Data(contentsOf:contractURL)) as? [String:Any])
        let components=try XCTUnwrap(contract["components"] as? [String:Any])
        let schemas=try XCTUnwrap(components["schemas"] as? [String:[String:Any]])
        let credential=try JSONDecoder().decode([String:JSONValue].self,from:Data(#"{"id":"abc","type":"public-key","response":{"clientDataJSON":"YQ","authenticatorData":"Yg","signature":"Yw"}}"#.utf8))
        for code in [String?.none,"123456","recovery-code"] {
            let begin=try XCTUnwrap(JSONSerialization.jsonObject(with:JSONEncoder().encode(StepUpPasskeyBeginRequest(family_id:"family"))) as? [String:Any])
            let proof=StepUpRequest(family_id:"family",totp_code:code,passkey_handle:"handle",credential:credential)
            let complete=try XCTUnwrap(JSONSerialization.jsonObject(with:JSONEncoder().encode(proof)) as? [String:Any])
            for (name,body) in [("StepUpPasskeyBeginRequest",begin),("StepUpRequest",complete)] {
                let schema=try XCTUnwrap(schemas[name])
                let fields=try XCTUnwrap(schema["properties"] as? [String:Any])
                let required=try XCTUnwrap(schema["required"] as? [String])
                XCTAssertEqual(schema["additionalProperties"] as? Bool,false)
                XCTAssertTrue(Set(body.keys).isSubset(of:Set(fields.keys)),name)
                XCTAssertTrue(Set(required).isSubset(of:Set(body.keys)),name)
                XCTAssertEqual(body["family_id"] as? String,"family")
                XCTAssertEqual(body["purpose"] as? String,"bulk_egress")
            }
            XCTAssertEqual(Set(begin.keys),Set(["family_id","purpose"]))
            XCTAssertEqual(complete["totp_code"] as? String,code)
            XCTAssertEqual(complete["passkey_handle"] as? String,"handle")
            XCTAssertNil(complete["current_password"])
            let assertion=try XCTUnwrap(complete["credential"] as? [String:Any])
            XCTAssertEqual(assertion["id"] as? String,"abc")
            XCTAssertNotNil(assertion["response"])
        }
    }
    func testUnpaddedBase64URLAssertionFields() throws {
        let json=StepUpPasskeys.webAuthnJSON(id:Data([251,255]),clientData:Data([1]),authenticatorData:Data([2]),signature:Data([3]),userHandle:nil)
        XCTAssertEqual(json["rawId"] as? String,"-_8")
        XCTAssertEqual(json["id"] as? String,"-_8")
        XCTAssertEqual(json["type"] as? String,"public-key")
        let response=try XCTUnwrap(json["response"] as? [String:Any])
        XCTAssertEqual(response["clientDataJSON"] as? String,"AQ")
        XCTAssertEqual(response["signature"] as? String,"Aw")
        XCTAssertTrue(response["userHandle"] is NSNull)
    }
    @MainActor func testInjectedCancellationProducesNoCredential() async throws {let adapter=StepUpPasskeys(provider:{_ in nil});let value=try await adapter.assertion([:]);XCTAssertNil(value)}
}
