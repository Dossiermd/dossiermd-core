import XCTest
@testable import DossierMD

final class ConnectorActivityModelsTests: XCTestCase {
    func testProvenanceAndLegacyRowsDecode() throws {
        let decoder = JSONDecoder()
        let sleep = try decoder.decode(SleepEntryOut.self, from: Data(
            #"{"id":"s","member_id":"m","night_of":"2024-01-16","source":"device","source_app":"Oura"}"#.utf8
        ))
        XCTAssertEqual(sleep.source_app, "Oura")
        let workout = try decoder.decode(WorkoutSessionOut.self, from: Data(
            #"{"id":"w","member_id":"m","performed_on":"2024-01-15","source":"oura","source_app":"Oura","external_id":"oura:1","elapsed_seconds":600,"calories":42.5}"#.utf8
        ))
        XCTAssertEqual(workout.external_id, "oura:1")
        XCTAssertEqual(workout.elapsed_seconds, 600)
        XCTAssertEqual(workout.calories, 42.5)
        let old = try decoder.decode(WorkoutSessionOut.self, from: Data(
            #"{"id":"w","member_id":"m","performed_on":"2024-01-15"}"#.utf8
        ))
        XCTAssertNil(old.source_app)
        XCTAssertNil(old.external_id)
    }
}
