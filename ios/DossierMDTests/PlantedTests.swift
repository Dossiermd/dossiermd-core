import XCTest
@MainActor final class PlantedCrashTests: XCTestCase {
    func testA() async throws {}
    func testB() async throws { fatalError("planted") }
    func testC() async throws {}
}
@MainActor final class PlantedSlowTests: XCTestCase {
    func testA() async throws {}
    func testB() async throws { try await Task.sleep(nanoseconds: 600_000_000_000) }
    func testC() async throws {}
}
