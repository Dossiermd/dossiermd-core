import XCTest
@testable import DossierMD

final class EstimatePresentationTests: XCTestCase {
    func testPastTodayAndFutureEstimatesAreNamedHonestly() {
        XCTAssertEqual("Period estimate 72 days ago", estimateLabel(-72, .PERIOD))
        XCTAssertEqual("Period estimated today", estimateLabel(0, .PERIOD))
        XCTAssertEqual("Next period estimated in 1 day", estimateLabel(1, .PERIOD))
        XCTAssertEqual("Next period estimated in 5 days", estimateLabel(5, .PERIOD))
        XCTAssertEqual("Estimated due date 100 days ago · Review pregnancy record", estimateLabel(-100, .DUE_DATE))
        XCTAssertEqual("Estimated due date today", estimateLabel(0, .DUE_DATE))
        XCTAssertEqual("Estimated due date in 2 days", estimateLabel(2, .DUE_DATE))
    }
}
