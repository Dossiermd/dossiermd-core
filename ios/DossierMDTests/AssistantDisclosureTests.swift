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

    func testWithoutAModelTheNoteSaysSoOnceTheStatusIsKnown() throws {
        func status(_ json: String) throws -> AssistantStatus {
            try JSONDecoder().decode(AssistantStatus.self, from: Data(json.utf8))
        }
        XCTAssertEqual(NO_AI_MODEL_NOTE, "Answers quote your records directly. No AI model is used.")
        XCTAssertNil(answerSourceNote(nil))
        XCTAssertEqual(answerSourceNote(try status(#"{"configured":true,"reachable":true,"chat_provider":"openai"}"#)), AI_ANSWER_DISCLOSURE)
        XCTAssertEqual(answerSourceNote(try status(#"{"configured":true,"reachable":true,"chat_provider":"extractive"}"#)), NO_AI_MODEL_NOTE)
        XCTAssertNil(answerSourceNote(try status(#"{"configured":true,"reachable":false,"chat_provider":"openai"}"#)))
        XCTAssertEqual(answerSourceNote(try status(#"{"configured":false,"reachable":false,"chat_provider":"extractive"}"#)), NO_AI_MODEL_NOTE)
    }

    func testTheSuggestedQuestionsAreTheSharedOnesAndNoneIsOfferedTwice() {
        XCTAssertEqual(ASSISTANT_QUESTIONS, [
            "Summarise my recent lab results",
            "What medications am I taking?",
            "What allergies are on record?",
            "Which vaccinations are on record?",
            "Which results were outside their reference range?",
            "What conditions are on record?",
            "What are my latest measurements?",
            "Which supplements am I taking?",
            "How have I been sleeping?",
        ])
        XCTAssertEqual(followUpQuestions(["What medications am I taking?"]), [
            "Summarise my recent lab results", "What allergies are on record?", "Which vaccinations are on record?",
        ])
        XCTAssertEqual(followUpQuestions(ASSISTANT_QUESTIONS), [])
    }

    func testASourceIsListedOnceAndADocumentAlways() {
        let panel = AssistantCitation(source: "Lipids (05/01/2026)", kind: "lab_panel", source_id: "p-1")
        let letter = AssistantCitation(source: "Clinic letter", kind: "document", source_id: "d-1")
        let shown = sourcesToList("**Lipids (05/01/2026)**\n- LDL 2.9\n\n**Clinic letter**\nStable.", [panel, letter])
        XCTAssertEqual(shown.map(\.source_id), ["d-1"])
        XCTAssertEqual(sourcesToList("Your LDL was 2.9.", [panel, letter]).count, 2)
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
