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

    // Same format as Android `assistantShareText`.
    func testTheSharedTextKeepsEverySourceAndTheDisclaimer() {
        let turns = [
            ChatTurn(role: "user", content: "What was my last HbA1c?"),
            ChatTurn(role: "assistant", content: "Your last HbA1c was 6.4%.", citations: [
                AssistantCitation(source: "Lab report", kind: "document", source_id: "doc-1"),
                AssistantCitation(source: "Blood panel", kind: "lab_panel", source_id: "lab-1"),
            ]),
            ChatTurn(role: "assistant", content: "I couldn't find that in your records."),
        ]
        let expected = """
        DossierMD assistant conversation

        You: What was my last HbA1c?

        Assistant: Your last HbA1c was 6.4%.
        Source: Lab report
        Source: Blood panel

        Assistant: I couldn't find that in your records.

        Answers come only from your records and cite their sources. Not medical advice.
        """
        XCTAssertEqual(assistantShareText(turns), expected)
        XCTAssertEqual(assistantShareText(turns, generative: true), expected + "\n" + AI_ANSWER_DISCLOSURE)
    }
}
