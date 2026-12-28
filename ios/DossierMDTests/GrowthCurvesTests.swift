import XCTest
@testable import DossierMD

/// An adult got four empty growth charts. TWIN: Android GrowthCurvesTest.kt.
final class GrowthCurvesTests: XCTestCase {
    private func weight(_ day: String) -> MeasurementOut { testReading("weight", "kg", 10, at: "\(day)T09:00:00Z") }

    func testAnAdultWithOnlyAdultReadingsIsPastTheCurves() {
        XCTAssertTrue(pastGrowthCurves("1980-01-01", 46, []))
        XCTAssertTrue(pastGrowthCurves("1980-01-01", 46, [weight("2026-05-01")]))
    }

    func testChildhoodReadingsAndPeopleUnderTwentyKeepTheCharts() {
        XCTAssertFalse(pastGrowthCurves("1980-01-01", 46, [weight("1982-01-01")]))
        XCTAssertFalse(pastGrowthCurves("2010-01-01", 16, []))
    }

    func testAnUnknownAgeOrUnloadedReadingsKeepTheCharts() {
        XCTAssertFalse(pastGrowthCurves("1980-01-01", nil, []))
        XCTAssertFalse(pastGrowthCurves(nil, 46, []))
        XCTAssertFalse(pastGrowthCurves("1980-01-01", 46, nil))
    }
}
