import SwiftUI
import XCTest
@testable import DossierMD

@MainActor
final class HealthSyncPictures: XCTestCase {
    private struct Store: HealthSyncing {
        func hasAllPermissions() async -> Bool { true }
        func hasCyclePermissions() async -> Bool { true }
        func readSamples(since: Date, until: Date, emit: ([HcSample]) async throws -> Void) async throws -> Bool { true }
        func readSleepSessions(since: Date, until: Date) async throws -> [HcSleepSession] { [] }
        func readCycleDays(since: Date, until: Date) async throws -> [HcCycleDay] { [] }
        let readingKinds: [String] = []
        let totalKinds: [String] = []
        func readAdded(_ kind: String, after anchor: Data?, since floor: Date, limit: Int) async throws -> HealthPage { HealthPage() }
        func readDayTotals(since: Date, until: Date) async throws -> [HcSample] { [] }
    }

    func testPictures() async throws {
        RepoStubURLProtocol.reset()
        RepoStubURLProtocol.respond { _ in
            .init(status: 200, contentType: "application/json",
                  body: #"[{"id":"s","member_id":"member-1","kind":"apple_health","label":"iOS · HealthKit","reading_count":18240,"last_synced_at":"2026-12-28T09:12:00Z"}]"#)
        }
        let tokens = TokenStore()
        tokens.clear()
        try tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session())
        let vm = MainViewModel(repo: DossierMDRepository(api: api, rawApi: api, tokens: tokens, health: Store()), startBackgroundWork: false)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"user-1","email":"ada@example.com","display_name":"Ada","units":[{"id":"family-1","name":"Family","is_personal":true,"role":"owner"}]}"#.utf8))
        let session = Session(me: me, activeFamilyId: "family-1", selfMemberId: "member-1", flagResolution: .resolved)
        let partial = HealthSyncResult(count: 4312, incremental: true, sleepImported: 14, refused: [
            RefusedHealthItem(what: prettyMetric("weight", nil), day: "2026-12-20", reason: "must be between 0.2 and 500"),
        ], moreToSend: true)
        let texts: [(String, Bool, String?)] = [
            ("1-ready", false, nil),
            ("2-syncing", true, nil),
            ("3-cancelled", false, "Sync cancelled. Everything sent so far is saved."),
            ("4-result", false, "Synced \(healthSyncFigure(partial)) from Apple Health." + healthMoreNote(partial) + healthRefusedNote(partial)),
        ]
        for dark in [false, true] {
            for (name, syncing, message) in texts {
                vm.syncing = syncing
                vm.syncMessage = message
                let host = UIHostingController(rootView: ScrollView { HealthKitSyncCard(vm: vm, session: session).padding() })
                let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 520))
                window.overrideUserInterfaceStyle = dark ? .dark : .light
                window.rootViewController = host
                window.makeKeyAndVisible()
                try await Task.sleep(nanoseconds: 2_000_000_000)
                host.view.layoutIfNeeded()
                let image = UIGraphicsImageRenderer(bounds: host.view.bounds).image { _ in
                    host.view.drawHierarchy(in: host.view.bounds, afterScreenUpdates: true)
                }
                let shot = XCTAttachment(image: image, quality: .original)
                shot.name = "\(name)-\(dark ? "dark" : "light")"
                shot.lifetime = .keepAlways
                add(shot)
                window.isHidden = true
            }
        }
    }
}
