import CryptoKit
import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

/// Hosted production forms and encoded callback/HTTP bodies; twin: DecimalLifestyleFormsTest.kt.
@MainActor final class DecimalLifestyleFormsTests: XCTestCase {
    private var repo: DossierMDRepository!
    private var session: Session!
    private var tokens: TokenStore!
    private let valid: [(String, Double)] = [("6,2", 6.2), ("6.2", 6.2), (" 6,2 ", 6.2), (",5", 0.5),
        (".5", 0.5), ("6,", 6), ("6.", 6), ("1,234", 1.234)]
    private let invalid = ["1,234,567", "1.234,5", "1,234.5", "1 234", "1\u{00a0}234", "1\u{202f}234", "1'234",
        "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２"]
    override func setUp() async throws {
        executionTimeAllowance = 600 // many values typed into real fields, on CI machines whose speed varies twofold
        CreateSubmitStore.shared.clearAll()
        RepoStubURLProtocol.reset(); tokens = TokenStore(); OfflineState.shared.markOnline()
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        repo = DossierMDRepository(api: api, tokens: tokens)
        let me = try JSONDecoder().decode(Me.self, from: Data(#"{"id":"u1","email":"synthetic@example.com","display_name":"Maya","units":[],"country":"GB","onboarding":{}}"#.utf8))
        session = Session(me: me, activeFamilyId: "f1", selfMemberId: "m1", featureFlags: [:], role: "owner", flagResolution: .resolved)
        RepoStubURLProtocol.respond { request in
            let path = request.url!.path
            let body: String
            if path.hasSuffix("/social-history") { body = #"{"member_id":"m1","smoking_status":"current","drug_use_notes":"Private fictional note"}"# }
            else if path.hasSuffix("/members") { body = #"[{"id":"m1","display_name":"Maya","is_self":true,"sex":"female"}]"# }
            else if path.hasSuffix("/weight-goal") { body = #"{"member_id":"m1","target_value":0.0000001,"unit":"lb","start_value":90,"start_date":"2026-10-01","active":true}"# }
            else if path.hasSuffix("/metric-ranges"), request.httpMethod == "GET" { body = #"[{"id":"r","member_id":"m1","metric_type":"weight","unit":"lb","low":130,"high":180}]"# }
            else if path.hasSuffix("/cycle-preference") { body = #"{"member_id":"m1"}"# }
            // The cycle day editor holds Save until the family's privacy default is known.
            else if path.hasSuffix("/usage") { body = #"{"default_private":false}"# }
            else if request.httpMethod == "POST" || request.httpMethod == "PUT" { body = #"{"id":"row","member_id":"m1","night_of":"2026-10-01","logged_on":"2026-10-01","kind":"bottle","started_at":"2026-10-01T08:05:00Z","symptoms":[],"source":"manual"}"# }
            else { body = "[]" }
            return .init(status: 200, contentType: "application/json", body: body)
        }
    }
    override func tearDown() async throws { tokens?.clear(); RepoStubURLProtocol.reset(); OfflineState.shared.markOnline(); repo = nil; tokens = nil }
    // DECIMAL_FORM_CASE D16.cigarettes
    // DECIMAL_FORM_CASE D16.years
    // DECIMAL_FORM_CASE D16.alcohol
    func testCommaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() async throws {
        for (label, key) in [("Cigarettes / day", "cigarettes_per_day"), ("Years smoked", "smoking_years"), ("Alcohol (units / week)", "alcohol_units_per_week")] {
            for (raw, expected) in valid {
                let host = DecimalFormHost(SocialHistorySection(repo: repo, familyId: "f1", memberId: "m1", editable: true))
                defer { host.close() }
                try await host.activate("Edit social history")
                let before = RepoStubURLProtocol.requests(pathSuffix: "/social-history", method: "PUT").count
                for bad in raw == valid[0].0 ? invalid : [] {
                    try await host.paste(bad, into: host.field(label))
                    try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
                    XCTAssertEqual(RepoStubURLProtocol.requests(pathSuffix: "/social-history", method: "PUT").count, before)
                }
                try await host.paste(raw, into: host.field(label)); try await host.activate("Save")
                try await host.waitFor { RepoStubURLProtocol.requests(pathSuffix: "/social-history", method: "PUT").count == before + 1 }
                let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/social-history", method: "PUT").last)
                let saved = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
                XCTAssertEqual(saved[key] as? Double, expected)
                XCTAssertEqual(saved["drug_use_notes"] as? String, "Private fictional note")
                host.close()
            }
        }
    }

    private func count(_ path: String, _ method: String = "POST") -> Int {
        RepoStubURLProtocol.requests(pathSuffix: "/" + path, method: method).count
    }
    private func body(_ path: String, _ method: String = "POST") throws -> [String: Any] {
        let request = try XCTUnwrap(RepoStubURLProtocol.requests(pathSuffix: "/" + path, method: method).last)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(request.body)) as? [String: Any])
    }
    private func reject<C: View>(_ host: DecimalFormHost<C>, _ label: String, _ save: String, _ path: String, _ method: String = "POST", says: String = "Enter a number") async throws {
        let before = count(path, method)
        for bad in invalid {
            try await host.paste(bad, into: host.field(label))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == save && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertTrue(try host.field(label).accessibilityHint?.contains(says) == true)
            XCTAssertEqual(count(path, method), before)
        }
    }
    // DECIMAL_FORM_CASE D17.target
    func testGoalKeepsTheUnitAndBothWrites() async throws {
        for (raw, expected) in valid {
            let host = DecimalFormHost(WeightGoalSection(repo: repo, familyId: "f1", memberId: "m1", editable: true))
            defer { host.close() }
            try await host.activate("Edit goal")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Target weight" } }
            XCTAssertEqual(try host.field("Target weight").text, "0.0000001")
            if raw == valid[0].0 { try await reject(host, "Target weight", "Save", "weight-goal", "PUT") }
            let before = count("weight-goal", "PUT")
            try await host.paste(raw, into: host.field("Target weight")); try await host.activate("Save")
            try await host.waitFor { self.count("weight-goal", "PUT") == before + 1 && self.count("metric-ranges", "PUT") == before + 1 }
            XCTAssertEqual(try body("weight-goal", "PUT")["target_value"] as? Double, expected)
            XCTAssertEqual(try body("metric-ranges", "PUT")["target"] as? Double, expected)
            XCTAssertEqual(try body("metric-ranges", "PUT")["unit"] as? String, "lb")
            XCTAssertEqual(try body("metric-ranges", "PUT")["low"] as? Double, 130)
            XCTAssertEqual(try body("metric-ranges", "PUT")["high"] as? Double, 180)
            host.close()
        }
    }
    // DECIMAL_FORM_CASE D18.hours
    // DECIMAL_FORM_CASE D18.minutes
    // DECIMAL_FORM_CASE D18.latency
    func testSleepComponentsKeepDecimalsAndCounters() async throws {
        for label in ["Hours", "Minutes", "Time to fall asleep (min)"] {
            for (raw, expected) in valid {
                let host = DecimalFormHost(SleepScreen(repo: repo, session: session, preselectMemberId: "m1", openLogger: true))
                defer { host.close() }
                try await host.activate("Just how long")
                try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Hours" } }
                try await host.paste(label == "Time to fall asleep (min)" ? "8" : "0", into: host.field("Hours"))
                try await host.paste("0", into: host.field("Minutes"))
                if raw == valid[0].0 { try await reject(host, label, "Save", "sleep-entries") }
                let before = count("sleep-entries")
                try await host.paste(raw, into: host.field(label)); try await host.activate("Save")
                try await host.waitFor { self.count("sleep-entries") == before + 1 && host.presentedController == nil }
                let saved = try body("sleep-entries")
                XCTAssertEqual(saved["duration_min"] as? Double, label == "Hours" ? expected * 60 : label == "Minutes" ? expected : 480)
                if label == "Time to fall asleep (min)" { XCTAssertEqual(saved["latency_min"] as? Double, expected) }
                XCTAssertEqual(saved["awakenings"] as? Int, 0); XCTAssertEqual(saved["nocturia"] as? Int, 0)
                host.close()
            }
        }
    }
    func testSleepDurationPrefillCarriesRoundedMinutesAndPreservesPrecision() async throws {
        for (duration, hours, minutes) in [(479.6, "8", "0"), (479.4, "7", "59"), (0.4, "0", "0")] {
            let fixture = "{\"id\":\"night\",\"member_id\":\"m1\",\"night_of\":\"2026-10-01\",\"duration_min\":\(duration),\"latency_min\":\(duration),\"source\":\"manual\"}"
            RepoStubURLProtocol.respond { request in
                if request.url!.path.hasSuffix("/sleep-entries"), request.httpMethod == "POST" {
                    return .init(status: 409, contentType: "application/json", body: #"{"detail":{"entry_id":"night"}}"#)
                }
                let body = request.url!.path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true}]"# : request.httpMethod == "PATCH" ? fixture : request.url!.path.hasSuffix("/sleep-entries") ? "[" + fixture + "]" : "[]"
                return .init(status: 200, contentType: "application/json", body: body)
            }
            CreateSubmitStore.shared.clearAll() // the refused night is kept for review, and would open the next form locked
            let host = DecimalFormHost(SleepScreen(repo: repo, session: session, preselectMemberId: "m1", openLogger: true))
            defer { host.close() }
            try await host.activate("Save"); try await host.activate("Edit night")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Hours" } }
            XCTAssertEqual(try host.field("Hours").text, hours); XCTAssertEqual(try host.field("Minutes").text, minutes)
            let before = count("sleep-entries/night", "PATCH")
            try await host.paste("", into: host.field("Hours")); try await host.paste("", into: host.field("Minutes"))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertEqual(count("sleep-entries/night", "PATCH"), before)
            try await host.paste(hours, into: host.field("Hours")); try await host.paste(minutes, into: host.field("Minutes"))
            try await host.activate("Save")
            try await host.waitFor { self.count("sleep-entries/night", "PATCH") == before + 1 }
            XCTAssertEqual(try body("sleep-entries/night", "PATCH")["duration_min"] as? Double, duration)
            // A sleep edit PATCHes only edited fields: the untouched latency is preserved by omission.
            XCTAssertNil(try body("sleep-entries/night", "PATCH")["latency_min"])
            // The form closes once its save settles; closed earlier, the attempt would lock the next form.
            try await host.waitFor { host.presentedController == nil }
            host.close()
        }
    }

    // TWIN: AddSleepDialog.test.tsx / DecimalLifestyleFormsTest.kt sleep bounds.
    func testSleepBoundsBlockWritesAndOfflineQueueUntilCorrected() async throws {
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }; vault.setActiveScope("u1", "f1")
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let offlineRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        defer { vault.wipeAll(); tokens.clear(); OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: directory) }
        let queue = try XCTUnwrap(offlineRepo.offlineQueue())
        for offline in [false, true] {
            if offline { OfflineState.shared.markOffline(nil) }
            let host = DecimalFormHost(SleepScreen(repo: offline ? offlineRepo : repo, session: session, preselectMemberId: "m1", openLogger: true))
            defer { host.close() }
            try await host.activate("Just how long")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Hours" } }
            let before = count("sleep-entries")
            for (hours, minutes, latency) in [
                ("-0.25", "30", ""), ("8", "-30", ""), ("8", "0", "-0.5"),
                ("24.1", "0", ""), ("8", "59.1", ""), ("24", "0", "1440.1"),
                ("24", "1", ""), ("8", "0", "481"), ("0", "0", ""),
            ] {
                try await host.paste(hours, into: host.field("Hours")); try await host.paste(minutes, into: host.field("Minutes"))
                try await host.paste(latency, into: host.field("Time to fall asleep (min)"))
                try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
                XCTAssertEqual(count("sleep-entries"), before)
                let pending = await queue.snapshot(); XCTAssertTrue(pending.isEmpty)
            }
            try await host.activate("Bed & wake time")
            // The default 23:00–07:00 night is at most nine hours, even across a DST change.
            for latency in ["-0.5", "600"] {
                try await host.paste(latency, into: host.field("Time to fall asleep (min)"))
                try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
                XCTAssertEqual(count("sleep-entries"), before)
                let pending = await queue.snapshot(); XCTAssertTrue(pending.isEmpty)
            }
            try await host.activate("Just how long")
            try await host.paste("24", into: host.field("Hours")); try await host.paste("0", into: host.field("Minutes"))
            try await host.paste("1440", into: host.field("Time to fall asleep (min)")); try await host.activate("Save")
            let saved: [String: Any]
            if offline {
                var captured: OfflineQueue.PendingWrite?
                for _ in 0..<1500 {
                    captured = await queue.snapshot().first
                    if captured != nil { break }
                    try await Task.sleep(nanoseconds: 20_000_000)
                }
                let entry = try XCTUnwrap(captured)
                saved = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(entry.bodyJson.utf8)) as? [String: Any])
            } else {
                try await host.waitFor { self.count("sleep-entries") == before + 1 && host.presentedController == nil }
                saved = try body("sleep-entries")
            }
            XCTAssertEqual(saved["duration_min"] as? Double, 1440)
            XCTAssertEqual(saved["latency_min"] as? Double, 1440)
            host.close()
        }
    }

    // DECIMAL_FORM_CASE D20.volume
    func testBottleAndPumpKeepTheRawMillilitres() async throws {
        for kind in ["bottle", "pump"] { for (raw, expected) in valid {
            let host = DecimalFormHost(NewbornScreen(repo: repo, session: session, preselectMemberId: "m1"))
            defer { host.close() }
            try await host.activate("Bottle / pump")
            if kind == "pump" { try await host.activate("Pumping") }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Volume (ml)" } }
            if raw == valid[0].0 { try await reject(host, "Volume (ml)", "Log", "newborn-logs") }
            let before = count("newborn-logs")
            try await host.paste(raw, into: host.field("Volume (ml)")); try await host.activate("Log")
            try await host.waitFor { self.count("newborn-logs") == before + 1 && host.presentedController == nil }
            XCTAssertEqual(try body("newborn-logs")["volume_ml"] as? Double, expected)
            XCTAssertEqual(try body("newborn-logs")["kind"] as? String, kind)
            host.close()
        } }
    }
    // DECIMAL_FORM_CASE D19.hours
    func testEpisodeDurationKeepsTheExistingWholeMinuteArithmetic() async throws {
        for (raw, expected) in valid {
            let host = DecimalFormHost(EpisodesScreen(repo: repo, session: session, preselectMemberId: "m1"))
            defer { host.close() }
            try await host.activate("Log episode")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Duration (minutes)" } }
            // The preset sets the unit the values below are typed in.
            try await host.activate("1 hour")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Duration (hours)" } }
            if raw == valid[0].0 { try await reject(host, "Duration (hours)", "Save", "episodes", says: "Enter a positive duration.") }
            let before = count("episodes")
            try await host.paste(raw, into: host.field("Duration (hours)")); try await host.activate("Save")
            try await host.waitFor { self.count("episodes") == before + 1 && host.presentedController == nil }
            let saved = try body("episodes")
            let start = try XCTUnwrap(saved["started_at"] as? String), end = try XCTUnwrap(saved["ended_at"] as? String)
            XCTAssertEqual(measuredMillis(end) - measuredMillis(start), Int64(expected * 60) * 60_000)
            host.close()
        }
    }
    // DECIMAL_FORM_CASE D21.bbt
    func testCycleCelsiusAndFahrenheitAreConvertedOnce() async throws {
        let previousUnit = TempUnitPrefs.unit
        defer { TempUnitPrefs.unit = previousUnit }
        let vm = MainViewModel(repo: repo, startBackgroundWork: false)
        for (unit, raw, expected) in [("c", "36,2", 36.2), ("f", "97,2", (97.2 - 32) * 5 / 9)] {
            TempUnitPrefs.unit = unit
            let label = "Basal temp (" + (unit == "c" ? "°C" : "°F") + ")"
            let host = DecimalFormHost(CycleScreen(vm: vm, session: session, preselectMemberId: "m1"))
            defer { host.close() }
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == label } }
            try await reject(host, label, "Save day", "cycle-logs")
            let before = count("cycle-logs"), reads = count("cycle-logs", "GET")
            try await host.paste(raw, into: host.field(label)); try await host.activate("Save day")
            try await host.waitFor { self.count("cycle-logs") == before + 1 }
            XCTAssertEqual(try XCTUnwrap(body("cycle-logs")["bbt"] as? Double), expected, accuracy: 1e-10)
            // The days are read again once the save settles; closed earlier, the attempt would lock the next form.
            try await host.waitFor { self.count("cycle-logs", "GET") > reads }
            host.close()
        }
    }

    func testDecimalSleepEditKeepsInstantsAtLondonDstAndKathmandu() async throws {
        let previousZone = DateFormatPrefs.timeZone
        defer { DateFormatPrefs.timeZone = previousZone }
        for zone in ["Europe/London", "Asia/Kathmandu"] { for day in ["2026-03-29", "2026-10-25"] {
            DateFormatPrefs.timeZone = zone
            let fixture = "{\"id\":\"night\",\"member_id\":\"m1\",\"night_of\":\"\(day)\",\"sleep_start\":\"\(day)T03:00:00Z\",\"sleep_end\":\"\(day)T10:00:00Z\",\"duration_min\":420,\"latency_min\":6.2,\"source\":\"manual\"}"
            RepoStubURLProtocol.respond { request in
                if request.url!.path.hasSuffix("/sleep-entries"), request.httpMethod == "POST" {
                    return .init(status: 409, contentType: "application/json", body: #"{"detail":{"entry_id":"night"}}"#)
                }
                let body = request.url!.path.hasSuffix("/members") ? #"[{"id":"m1","display_name":"Maya","is_self":true}]"# : request.httpMethod == "PATCH" ? fixture : request.url!.path.hasSuffix("/sleep-entries") ? "[" + fixture + "]" : "[]"
                return .init(status: 200, contentType: "application/json", body: body)
            }
            CreateSubmitStore.shared.clearAll() // the refused night is kept for review, and would open the next form locked
            let host = DecimalFormHost(SleepScreen(repo: repo, session: session, preselectMemberId: "m1", openLogger: true))
            defer { host.close() }
            try await host.activate("Save"); try await host.activate("Edit night")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Time to fall asleep (min)" && $0.text == "6.2" } }
            let before = count("sleep-entries/night", "PATCH")
            try await host.paste("-0.5", into: host.field("Time to fall asleep (min)"))
            try await host.waitFor { host.accessibleObjects.contains { $0.accessibilityLabel == "Save" && $0.accessibilityTraits.contains(.notEnabled) } }
            XCTAssertEqual(count("sleep-entries/night", "PATCH"), before)
            try await host.paste("6,2", into: host.field("Time to fall asleep (min)")); try await host.activate("Save")
            try await host.waitFor { self.count("sleep-entries/night", "PATCH") == before + 1 }
            let saved = try body("sleep-entries/night", "PATCH")
            // A sleep edit PATCHes only edited fields: untouched bed and wake instants are preserved by omission.
            XCTAssertNil(saved["sleep_start"]); XCTAssertNil(saved["sleep_end"])
            XCTAssertEqual(saved["latency_min"] as? Double, 6.2); XCTAssertNil(saved["duration_min"])
            // The form closes once its save settles; closed earlier, the attempt would lock the next form.
            try await host.waitFor { host.presentedController == nil }
            host.close()
        } }
    }
    func testReviewedEpisodeDecimalKeepsOriginalInstantsAcrossZones() async throws {
        let previousZone = DateFormatPrefs.timeZone
        let directory = FileManager.default.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        let key = SymmetricKey(data: Data(repeating: 7, count: 32))
        let vault = OfflineVault(baseDir: directory) { key }; vault.setActiveScope("u1", "f1")
        try tokens.save(TokenPair(access_token: "synthetic-access", refresh_token: "synthetic-refresh"))
        let api = ApiService(tokens: tokens, session: RepoStubURLProtocol.session(), baseURL: { URL(string: "https://fixture.invalid/")! })
        let offlineRepo = DossierMDRepository(api: api, rawApi: api, tokens: tokens, vault: vault)
        defer { vault.wipeAll(); tokens.clear(); DateFormatPrefs.timeZone = previousZone; OfflineState.shared.markOnline(); try? FileManager.default.removeItem(at: directory) }
        OfflineState.shared.markOffline(nil)
        let queue = try XCTUnwrap(offlineRepo.offlineQueue())
        for zone in ["Europe/London", "Asia/Kathmandu"] { for day in ["2026-03-29", "2026-10-25"] {
            DateFormatPrefs.timeZone = zone
            let original = EpisodeCreate(member_id: "m1", started_at: day + "T03:00:00Z", ended_at: day + "T09:12:00Z", kind: "migraine", notes: "Private synthetic note")
            let json = String(data: try JSONEncoder().encode(original), encoding: .utf8)!
            try await queue.enqueue(.init(idempotencyKey: "review-" + zone.replacingOccurrences(of: "/", with: "-") + "-" + day, kind: "episode", familyId: "f1", pathSuffix: "episodes", bodyJson: json, capturedAtEpochMs: 1, failureStatus: 422))
            let host = DecimalFormHost(EpisodesScreen(repo: offlineRepo, session: session, preselectMemberId: "m1"))
            defer { host.close() }
            try await host.activate("Review episode")
            try await host.waitFor { host.fields.contains { $0.accessibilityLabel == "Duration (minutes)" && $0.text == "372" } }
            try await host.paste("372,0", into: host.field("Duration (minutes)")); try await host.activate("Save")
            var captured: OfflineQueue.PendingWrite?
            for _ in 0..<1500 {
                captured = await queue.snapshot().first { $0.failureStatus == nil }
                if captured != nil { break }
                try await Task.sleep(nanoseconds: 20_000_000)
            }
            let entry = try XCTUnwrap(captured)
            let saved = try JSONDecoder().decode(EpisodeCreate.self, from: Data(entry.bodyJson.utf8))
            XCTAssertEqual(saved.started_at, original.started_at); XCTAssertEqual(saved.ended_at, original.ended_at)
            XCTAssertEqual(saved.notes, original.notes)
            // The form closes once its save settles; closed earlier, the attempt would lock the next form.
            try await host.waitFor { host.presentedController == nil }
            host.close(); try await queue.remove(entry.idempotencyKey)
        } }
    }
}
