import XCTest

final class ThrowawayStallTests: XCTestCase {
    /// Hangs once per machine: the simulator shares the host's /tmp.
    func testHangsOnlyTheFirstTime() {
        let marker = "/tmp/throwaway-stall"
        if FileManager.default.fileExists(atPath: marker) { return }
        FileManager.default.createFile(atPath: marker, contents: nil)
        Thread.sleep(forTimeInterval: 200)
    }
}
