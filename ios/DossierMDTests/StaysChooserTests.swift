import XCTest
@testable import DossierMD

// TWIN: Android StaysChooserTest.kt ↔ web/src/lib/erasure.ts.
final class StaysChooserTests: XCTestCase {
    func testLabelsAndOrderMatchBothTwinsExactly() throws {
        let expected = [
            ("everything", "Everything stays with the family"),
            ("placeholder", "Only my name stays"),
            ("placeholder_hereditary", "My name and hereditary conditions stay"),
            ("nothing", "Nothing stays — remove me completely"),
        ]
        XCTAssertEqual(STAYS_OPTIONS.map { $0.0 }, expected.map { $0.0 })
        XCTAssertEqual(STAYS_OPTIONS.map { $0.1 }, expected.map { $0.1 })
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent()
            .deletingLastPathComponent().deletingLastPathComponent()
        for (path, pattern) in [
            ("web/src/lib/erasure.ts", #"value: "([^"]+)", label: "([^"]+)""#),
            ("android/app/src/main/java/com/dossiermd/ui/StaysChooser.kt", #""([^"]+)" to "([^"]+)""#),
        ] {
            let source = try String(contentsOf: root.appendingPathComponent(path), encoding: .utf8)
            let matches = try NSRegularExpression(pattern: pattern).matches(in: source, range: NSRange(source.startIndex..., in: source))
            let values = matches.map { (source as NSString).substring(with: $0.range(at: 1)) }
            let labels = matches.map { (source as NSString).substring(with: $0.range(at: 2)) }
            XCTAssertEqual(values, expected.map { $0.0 }, path)
            XCTAssertEqual(labels, expected.map { $0.1 }, path)
        }
    }

    func testMoveOutUsesOnlyTheFirstThreeChoices() {
        XCTAssertEqual(RETENTION_OPTIONS.map { $0.value },
                       ["full_copy", "placeholder", "placeholder_hereditary"])
        XCTAssertEqual(RETENTION_OPTIONS.map { $0.label },
                       ["Full copy", "Basic profile only", "Basic profile + hereditary conditions"])
    }

    func testMoveOutHintsMatchWeb() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("web/src/components/RetentionChooser.tsx"), encoding: .utf8)
        for option in RETENTION_OPTIONS { XCTAssertTrue(source.contains("hint: \"\(option.hint)\"")) }
    }
}
