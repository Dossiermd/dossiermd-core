import XCTest
@testable import DossierMD

/// Twins: web/src/lib/lifeDates.test.ts and Android LifeDatesTest.kt (the same table).
final class LifeDatesTests: XCTestCase {
    private let today = "2026-09-25"
    private func problem(date: String = "", year: String = "", deceased: Bool = false, died: String = "",
                         approximate: Bool = false) -> LifeDatesProblem? {
        lifeDatesProblem(birthDate: date, birthYear: year, deceased: deceased, deceasedOn: died,
                         deceasedApproximate: approximate, today: today)
    }

    private let futureYear = LifeDatesProblem(field: "birth_year", message: "Birth year can't be in the future.")
    private let futureBirth = LifeDatesProblem(field: "birth_date", message: "Date of birth can't be in the future.")
    private let futureDeath = LifeDatesProblem(field: "deceased_on", message: "Date of passing can't be in the future.")
    private let beforeBirth = LifeDatesProblem(field: "deceased_on", message: "Date of passing can't be before the date of birth.")
    private let tooOld = "This person would be over 120 years old. Mark them as deceased or correct when they were born."

    func testImpossibleDatesAreFlagged() {
        XCTAssertEqual(futureYear, problem(year: "2028"))
        XCTAssertEqual(futureBirth, problem(date: "2026-10-25"))
        XCTAssertEqual(LifeDatesProblem(field: "birth_year", message: tooOld), problem(year: "1850"))
        XCTAssertEqual(LifeDatesProblem(field: "birth_date", message: tooOld), problem(date: "1905-12-31", year: "1905"))
        XCTAssertEqual(futureDeath, problem(deceased: true, died: "2026-10-25"))
        XCTAssertEqual(beforeBirth, problem(date: "2000-01-01", year: "2000", deceased: true, died: "1990-01-01"))
        XCTAssertEqual(beforeBirth, problem(year: "1960", deceased: true, died: "1959-12-31", approximate: true))
        XCTAssertEqual(beforeBirth, problem(date: "1950-06-01", deceased: true, died: "1950-03-01"))
    }

    func testPossibleAndUnfinishedDatesPass() {
        XCTAssertNil(problem())
        XCTAssertNil(problem(date: "1950-06-01", deceased: true, died: "1950-03-01", approximate: true))
        XCTAssertNil(problem(year: "1950", deceased: true, died: "1950-06-01", approximate: true))
        XCTAssertNil(problem(date: "1990-04-12", deceased: true, died: "1990-04-12"))
        XCTAssertNil(problem(year: "1906"))
        XCTAssertNil(problem(year: "19"))
        XCTAssertNil(problem(date: "0019-05-01", year: "0019"))
        XCTAssertNil(problem(year: "1850", deceased: true))
        XCTAssertNil(problem(date: today, year: "2026"))
        XCTAssertNil(problem(year: "1940", deceased: true, died: today))
        XCTAssertNil(problem(date: "2001-01-01", died: "2000-01-01"))
        XCTAssertNil(problem(year: "1940", deceased: true))
    }

    func testTheFirstProblemWinsInTheServersOrder() {
        XCTAssertEqual(futureYear, problem(date: "2030-01-01", year: "2030", deceased: true, died: "2029-01-01"))
        XCTAssertEqual(futureBirth, problem(date: "2030-01-01", deceased: true, died: "2031-01-01"))
        XCTAssertEqual(futureDeath, problem(year: "1950", deceased: true, died: "2031-01-01"))
    }
}
