import XCTest
@testable import DossierMD

/// An adult got four empty growth charts. TWIN: Android GrowthCurvesTest.kt.
final class GrowthCurvesTests: XCTestCase {
    private func weight(_ day: String) -> MeasurementOut { testReading("weight", "kg", 10, at: "\(day)T09:00:00Z") }

    func testAnAdultWithOnlyAdultReadingsIsPastTheCurves() {
        XCTAssertTrue(pastGrowthCurves("1980-01-01", nil, []))
        XCTAssertTrue(pastGrowthCurves("1980-01-01", nil, [weight("2026-05-01")]))
        // The weight curves stop at 5 and there is no height for a BMI, so no chart can plot this one.
        XCTAssertTrue(pastGrowthCurves("1980-01-01", nil, [weight("1998-01-01")]))
    }

    func testChildhoodReadingsAndPeopleUnderTwentyKeepTheCharts() {
        XCTAssertFalse(pastGrowthCurves("1980-01-01", nil, [weight("1982-01-01")]))
        XCTAssertFalse(pastGrowthCurves("\(LocalDate.now().year - 16)-01-01", nil, []))
        XCTAssertFalse(pastGrowthCurves("1980-01-01", "1990-01-01", []), "died as a child")
    }

    func testAChildhoodReadingWhoseUnitNeedsReviewKeepsTheChartsThatSaySo() {
        var unreadable = weight("1982-01-01")
        unreadable.canonical_status = "needs_review"
        XCTAssertFalse(pastGrowthCurves("1980-01-01", nil, [unreadable]))
    }

    func testAnUnknownBirthDateOrUnloadedReadingsKeepTheCharts() {
        XCTAssertFalse(pastGrowthCurves(nil, nil, []))
        XCTAssertFalse(pastGrowthCurves("1980-01-01", nil, nil))
    }
}
