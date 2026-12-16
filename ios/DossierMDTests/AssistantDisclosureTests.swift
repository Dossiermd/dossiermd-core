import XCTest
@testable import DossierMD

// TWIN: Android AssistantDisclosureTest.kt and web AssistantPage.test.tsx ("AI answer
// disclosure") — same sentence, same rule.
final class AssistantDisclosureTests: XCTestCase {
    func testTheSentenceIsByteIdenticalToTheWebAndAndroidTwins() {
        XCTAssertEqual(
            AI_ANSWER_DISCLOSURE,
            "Answers are written by an AI model and can be wrong. Check anything important against your records or with a clinician."
        )
    }

    func testOnlyAReachableGenerativeProviderShowsIt() throws {
        func status(_ json: String) throws -> AssistantStatus {
            try JSONDecoder().decode(AssistantStatus.self, from: Data(json.utf8))
        }
        XCTAssertTrue(showsAiDisclosure(try status(#"{"configured":true,"reachable":true,"chat_provider":"openai"}"#)))
        XCTAssertFalse(showsAiDisclosure(try status(#"{"configured":true,"reachable":true,"chat_provider":"extractive"}"#)))
        XCTAssertFalse(showsAiDisclosure(try status(#"{"configured":true,"reachable":false,"chat_provider":"openai"}"#)))
        XCTAssertFalse(showsAiDisclosure(try status(#"{"configured":true,"reachable":true,"chat_provider":""}"#)))
        XCTAssertFalse(showsAiDisclosure(nil))
    }
}
