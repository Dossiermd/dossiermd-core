import CryptoKit
import XCTest
@testable import DossierMD

// The widget's saved policy status (status, band, target, summary delta) retires
// on the same changes that retire the saved summaries it came from, while its facts stay.
// TWIN: Android widget/WidgetPolicyRetirementTest.kt (same cases).
final class WidgetPolicyRetirementTests: XCTestCase {
    private let labelled = VitalSnap(
        key: "blood_pressure", label: "BLOOD PRESSURE", value: "142/88", unit: "mmHg", delta: "+2",
        deltaTone: "warn", status: "HIGH", tone: "clay", series: [138, 140, 142],
        bandLow: 90, bandHigh: 120, target: 110, latest: 142
    )
    private var unitReview: VitalSnap {
        var v = labelled
        v.key = "weight"; v.status = "unavailable"; v.bandLow = nil; v.bandHigh = nil; v.target = nil
        return v
    }

    private func snapshot(_ family: String = "fam-1") -> WidgetSnapshot {
        var s = WidgetSnapshot()
        s.familyId = family; s.memberId = "mem-1"; s.vitals = [labelled, unitReview]
        // The store refuses a snapshot that names no sign-in.
        s.sessionGeneration = WidgetSnapshotStore.read().sessionGeneration
        return s
    }

    override func setUp() { super.setUp(); WidgetSnapshotStore.clear() }
    override func tearDown() { WidgetSnapshotStore.clear(); super.tearDown() }

    func testWithoutPolicyStatusKeepsTheFactsAndDropsEveryPolicyDecision() throws {
        let retired = snapshot().withoutPolicyStatus()
        let bp = try XCTUnwrap(retired.vitals.first)
        XCTAssertEqual([bp.value, bp.unit, bp.label], ["142/88", "mmHg", "BLOOD PRESSURE"])
        XCTAssertEqual(bp.series, labelled.series)
        XCTAssertEqual(bp.latest, 142)
        XCTAssertEqual([bp.status, bp.delta, bp.deltaTone], ["", "", "muted"])
        XCTAssertNil(bp.bandLow); XCTAssertNil(bp.bandHigh); XCTAssertNil(bp.target)
        // A unit-review status is a fact about the reading, not a policy.
        XCTAssertEqual(retired.vitals[1].status, "unavailable")
        let encoded = try JSONEncoder().encode(retired)
        XCTAssertEqual(try JSONDecoder().decode(WidgetSnapshot.self, from: encoded).vitals, retired.vitals)
    }

    func testAnotherFamilysSnapshotAndAnUnchangedOneAreLeftAlone() {
        WidgetSnapshotStore.write(snapshot("other-family"))
        XCTAssertFalse(WidgetRefresh.retirePolicyStatus(familyId: "fam-1"))
        XCTAssertEqual(WidgetSnapshotStore.read().vitals.first?.status, "HIGH")
        WidgetSnapshotStore.write(snapshot())
        XCTAssertTrue(WidgetRefresh.retirePolicyStatus(familyId: "fam-1"))
        XCTAssertEqual(WidgetSnapshotStore.read().vitals.first?.status, "")
        XCTAssertEqual(WidgetSnapshotStore.read().vitals.first?.value, "142/88")
        // Already retired: nothing left to change, no second write.
        XCTAssertFalse(WidgetRefresh.retirePolicyStatus(familyId: "fam-1"))
    }

    /// The real retirement path: invalidating the family's saved summaries tells the vault's
    /// listener, which the repository wires to the widget.
    func testInvalidatingSavedSummariesRetiresTheWidgetsSavedStatus() throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        defer { try? FileManager.default.removeItem(at: directory) }
        let key = SymmetricKey(size: .bits256)
        let vault = OfflineVault(baseDir: directory, key: { key })
        let retired = expectation(description: "the listener heard the retirement")
        vault.onSummariesRetired = { user, family in
            XCTAssertEqual([user, family], ["user-1", "fam-1"])
            retired.fulfill()
        }
        MeasurementSummaryVault.invalidate(vault, "user-1", "fam-1")
        wait(for: [retired], timeout: 30)
    }
}
