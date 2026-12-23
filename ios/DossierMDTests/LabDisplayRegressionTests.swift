import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Runs on the iOS XCTest host.
@MainActor final class LabDisplayRegressionTests: XCTestCase {
    private func labels(_ object: NSObject, depth: Int = 0) -> [String] {
        guard depth < 30 else { return [] }
        var out = object.accessibilityLabel.map { [$0] } ?? []
        if let view = object as? UIView {
            out += view.subviews.flatMap { labels($0, depth: depth + 1) }
        }
        if let elements = object.accessibilityElements {
            out += elements.compactMap { $0 as? NSObject }.flatMap { labels($0, depth: depth + 1) }
        } else {
            let count = object.accessibilityElementCount()
            if count > 0 && count < 500 {
                for index in 0..<count {
                    if let element = object.accessibilityElement(at: index) as? NSObject {
                        out += labels(element, depth: depth + 1)
                    }
                }
            }
        }
        return out
    }

    func testRenderedSleepDurationAxisKeepsHoursAndMinutes() async throws {
        let nights = try JSONDecoder().decode([SleepEntryOut].self, from: Data(#"[{"id":"a","member_id":"mem-1","night_of":"2026-10-14","duration_min":420,"duration_basis":"device"},{"id":"b","member_id":"mem-1","night_of":"2026-10-15","duration_min":480,"duration_basis":"device"}]"#.utf8))
        let host = UIHostingController(rootView: SleepTrendCard(entries: nights, sel: TimeRangeSel(preset: "all")))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 500))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await Task.sleep(nanoseconds: 100_000_000)
        host.view.layoutIfNeeded()
        // The accessible axis names the same label array the Canvas draws, including the midpoint.
        XCTAssertTrue(labels(host.view).contains { $0.contains("Y axis: 8h, 7h 30m, 7h") })
    }

    func testDocumentPreviewUsesLabDisplayWithoutFeedingRoundedTextIntoReview() throws {
        let candidate = try JSONDecoder().decode(ExtractedLabResult.self, from: Data(#"{"analyte":"hba1c","analyte_label":"HbA1c","value":6.24,"unit":"%","ref_low":4.05,"ref_high":6.15}"#.utf8))
        let seed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: nil, documentId: "doc", results: [candidate])
        XCTAssertEqual(formatLabValue(candidate.analyte, try XCTUnwrap(candidate.value), candidate.unit, locale: "en-GB"), "6.2")
        XCTAssertEqual(seed.results[0].value, 6.24)
        XCTAssertEqual(seed.results[0].ref_low, 4.05)
        XCTAssertEqual(seed.results[0].ref_high, 6.15)
        // Supplement the value assertions with the actual screen/editor wiring boundary.
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let preview = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/ParseDocumentScreen.swift"), encoding: .utf8)
        XCTAssertTrue(preview.contains("formatLabValue(c.analyte, c.value, c.unit)"))
        XCTAssertTrue(preview.contains("results: labs.candidates"))
        let editor = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/LabsScreen.swift"), encoding: .utf8)
        let seeding = try XCTUnwrap(editor.range(of: "private func seedRows()"))
        let end = try XCTUnwrap(editor.range(of: "private func", range: seeding.upperBound..<editor.endIndex))
        XCTAssertFalse(editor[seeding.lowerBound..<end.lowerBound].contains("formatLabValue"))
    }

    func testRenderedLabReviewInputsRetainParsedValueAndReferences() async throws {
        let candidate = try JSONDecoder().decode(ExtractedLabResult.self, from: Data(#"{"analyte":"hba1c","analyte_label":"HbA1c","value":6.24,"unit":"%","ref_low":4.05,"ref_high":6.15}"#.utf8))
        let seed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: nil, documentId: "doc", results: [candidate])
        let host = UIHostingController(rootView: AddLabPanelDialog(memberId: "mem-1", catalog: nil,
            onDismiss: {}, onSave: { _, _ in }, seed: seed))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await Task.sleep(nanoseconds: 100_000_000)
        host.view.layoutIfNeeded()
        func fields(_ view: UIView) -> [String] {
            let own = (view as? UITextField).flatMap { $0.text }.map { [$0] } ?? []
            return own + view.subviews.flatMap(fields)
        }
        let values = fields(host.view)
        XCTAssertTrue(values.contains("6.24"))
        XCTAssertTrue(values.contains("4.05"))
        XCTAssertTrue(values.contains("6.15"))
        XCTAssertFalse(values.contains("6.2"))
    }

    func testRangeTheParserCouldNotReadIsNeverReplacedByTheCatalogues() async throws {
        let decoder = JSONDecoder()
        let catalog = try decoder.decode(LabCatalog.self, from: Data(#"{"analytes":[{"key":"alt","label":"ALT","unit":"U/L","ref_low":7,"ref_high":56}],"panels":[]}"#.utf8))
        for (extra, shown) in [("", true), (#","report_flag":"high","range_unread":true"#, false)] {
            let candidate = try decoder.decode(ExtractedLabResult.self, from: Data(#"{"analyte":"alt","analyte_label":"ALT","value":52,"unit":"U/L"\#(extra)}"#.utf8))
            XCTAssertEqual(candidate.report_flag, shown ? nil : "high")
            let seed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: nil, documentId: "doc", results: [candidate])
            let host = UIHostingController(rootView: AddLabPanelDialog(memberId: "mem-1", catalog: catalog,
                onDismiss: {}, onSave: { _, _ in }, seed: seed))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
            window.rootViewController = host
            window.makeKeyAndVisible()
            defer { window.isHidden = true }
            try await Task.sleep(nanoseconds: 100_000_000)
            host.view.layoutIfNeeded()
            func fields(_ view: UIView) -> [String] {
                let own = (view as? UITextField).flatMap { $0.text }.map { [$0] } ?? []
                return own + view.subviews.flatMap(fields)
            }
            let values = fields(host.view)
            XCTAssertTrue(values.contains("52"))
            XCTAssertEqual(values.contains { $0.hasPrefix("56") }, shown)
        }
    }

    func testAReportsUnknownCollectionDateIsAskedForNotToday() async throws {
        let candidate = try JSONDecoder().decode(ExtractedLabResult.self, from: Data(#"{"analyte":"alt","analyte_label":"ALT","value":52,"unit":"U/L"}"#.utf8))
        for (date, asked) in [(nil, true), ("2026-08-14", false)] as [(String?, Bool)] {
            let seed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: date, documentId: "doc", results: [candidate])
            let host = UIHostingController(rootView: AddLabPanelDialog(memberId: "mem-1", catalog: nil,
                onDismiss: {}, onSave: { _, _ in }, seed: seed))
            let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
            window.rootViewController = host
            window.makeKeyAndVisible()
            defer { window.isHidden = true }
            try await Task.sleep(nanoseconds: 100_000_000)
            host.view.layoutIfNeeded()
            XCTAssertEqual(labels(host.view).contains(COLLECTION_DATE_NEEDED), asked)
        }
    }

    func testAResultPrintedOnlyAsALimitStaysText() async throws {
        let candidate = try JSONDecoder().decode(ExtractedLabResult.self, from: Data(#"{"analyte":"crp","analyte_label":"CRP","value":null,"value_text":"< 0.5","ref_text":"< 5","unit":"mg/L"}"#.utf8))
        XCTAssertNil(candidate.value)
        let seed = LabPanelSeed(panelType: "custom", panelName: nil, collectedOn: "2026-08-14", documentId: "doc", results: [candidate])
        let host = UIHostingController(rootView: AddLabPanelDialog(memberId: "mem-1", catalog: nil,
            onDismiss: {}, onSave: { _, _ in }, seed: seed))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 2000))
        window.rootViewController = host
        window.makeKeyAndVisible()
        defer { window.isHidden = true }
        try await Task.sleep(nanoseconds: 100_000_000)
        host.view.layoutIfNeeded()
        func fields(_ view: UIView) -> [String] {
            let own = (view as? UITextField).flatMap { $0.text }.map { [$0] } ?? []
            return own + view.subviews.flatMap(fields)
        }
        let values = fields(host.view)
        XCTAssertTrue(values.contains("< 0.5 mg/L"))
        XCTAssertTrue(values.contains("< 5"))
        XCTAssertEqual(computeQualitativeFlag("< 0.5 mg/L", "< 5"), "indeterminate")
    }

    // TWIN: web ParseDocumentPage `toRow`/`byNeedsAttention` ↔ Android ParseDocumentScreen.
    func testReadingsOnlyTheSecondReaderSawStartExcludedAndDisagreementsComeFirst() throws {
        func reading(_ label: String, _ extra: String) throws -> ExtractedMeasurement {
            try JSONDecoder().decode(ExtractedMeasurement.self,
                from: Data(#"{"metric_type":"weight","value":71,"label":"\#(label)"\#(extra)}"#.utf8))
        }
        let rows = byNeedsAttention(try [
            reading("older server", ""),
            reading("parser", #","source":"regex","confidence":1.0,"conflict":null"#),
            reading("ai", #","source":"llm","confidence":0.6"#),
            reading("agreed", #","source":"both","confidence":1.0"#),
            reading("disputed", #","source":"regex","confidence":0.5,"conflict":"17 kg""#),
            reading("average", #","source":"regex","qualifier":"mean""#),
        ].map(ExtractRow.init(candidate:)))
        XCTAssertEqual(rows.map { $0.label }, ["disputed", "ai", "older server", "parser", "agreed", "average"])
        XCTAssertEqual(rows.map { $0.include }, [true, false, true, true, true, false])
        XCTAssertEqual(rows[0].conflict, "17 kg")
        XCTAssertEqual(rows[2].source, "regex")
    }
}
