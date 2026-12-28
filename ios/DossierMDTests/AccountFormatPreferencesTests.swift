import XCTest
import SwiftUI
import UIKit
@testable import DossierMD

// Twins: web AuthProvider/SettingsPage tests ↔ Android AccountFormatPreferencesTest.kt.
final class AccountFormatPreferencesTests: XCTestCase {
    override func setUp() async throws {
        await MainActor.run {
            OfflineState.shared.now = { Date(timeIntervalSince1970: 1_782_129_600) }
            DateFormatPrefs.clear()
        }
    }
    override func tearDown() async throws {
        await MainActor.run { OfflineState.shared.now = { Date() }; DateFormatPrefs.clear() }
    }
    private let oldMe = #"""
        {"id":"00000000-0000-0000-0000-000000000001","email":"format@example.com",
        "email_status":"unchecked","pending_email":null,"display_name":"Format",
        "is_superuser":false,"is_demo":false,"country":"GB","timezone":"Asia/Kathmandu",
        "temperature_unit":null,"unit_system":null,"location_cell":null,
        "hidden_features":["cycle"],"favorite_hubs":[],"onboarding":{"welcome":"done"},
        "disclaimer_acknowledged_at":null,"units":[]}
        """#

    private func decode(_ json: String) throws -> Me {
        try JSONDecoder().decode(Me.self, from: Data(json.utf8))
    }

    @MainActor func testOldOwnedVaultUsesCountryAutomaticInsteadOfLegacyDefaults() async throws {
        let fixture = VMFixture.make()
        let defaults = UserDefaults.standard
        let previousDate = defaults.string(forKey: "date_style"), previousTime = defaults.string(forKey: "time_style")
        defaults.set("mdy", forKey: "date_style"); defaults.set("h12", forKey: "time_style")
        defer {
            fixture.tearDown(); DateFormatPrefs.clear()
            defaults.set(previousDate, forKey: "date_style"); defaults.set(previousTime, forKey: "time_style")
        }
        let raw = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"Asia/Kathmandu"}"#
        fixture.vault.setActiveScope("user-1", "family-1")
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, String(raw))
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", date_style: "mdy", time_style: "h12"))
        let session = await fixture.repository.loadSessionOffline()
        XCTAssertEqual(session?.me.country, "GB")
        XCTAssertEqual(DateFormatPrefs.dateStyle, "auto")
        XCTAssertEqual(DateFormatPrefs.timeStyle, "auto")
        XCTAssertEqual(fmtDate("2026-06-22"), "22/06/2026")
        XCTAssertEqual(fmtTime("08:05"), "08:05")
    }

    @MainActor func testLiveReadWithoutPreferenceApplicationLeavesConfirmedContextAlone() async throws {
        RecoveryURLProtocol.configure(status: 200)
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset() }
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Tokyo"))
        let before = DateFormatPrefs.context
        _ = try await fixture.repository.loadSession(refreshVault: false, applyPreferences: false)
        XCTAssertEqual(DateFormatPrefs.context, before)
    }

    @MainActor func testRetiredReceiptCannotRewriteConfirmedMeOrVisiblePreferences() async throws {
        let fixture = VMFixture.make()
        defer { fixture.tearDown(); DateFormatPrefs.clear() }
        fixture.seedVault()
        try! fixture.tokens.save(TokenPair(access_token: "A", refresh_token: "A", token_type: "bearer"))
        let generation = fixture.tokens.displayGeneration()
        let me = try decode(String(RecoveryURLProtocol.me("Late A").dropLast()) + #", "country":"US","date_style":"mdy"}"#)
        let confirmed = try XCTUnwrap(fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.json)
        fixture.tokens.clear()
        try! fixture.tokens.save(TokenPair(access_token: "B", refresh_token: "B", token_type: "bearer"))
        fixture.repository.persistDisplayPrefs(me, generation: generation)
        XCTAssertNil(DateFormatPrefs.context.country)
        XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.json, confirmed)
    }

    @MainActor func testMountedDateAndTimeFieldsUpdateAccessibilityWithoutChangingDraft() async throws {
        struct Fields: View {
            @State var draft = "keep draft"
            let changed: () -> Void
            var body: some View {
                VStack {
                    TextField("Draft", text: $draft)
                    DateField("Civil date", value: "2024-02-29") { _ in changed() }
                    TimeField("Wall time", value: "08:05") { _ in changed() }
                }
            }
        }
        DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", timezone: "UTC"))
        var changes = 0
        let host = UIHostingController(rootView: Fields(changed: { changes += 1 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true; DateFormatPrefs.clear() }
        try await waitFor { self.accessible(host.view, label: "Civil date")?.accessibilityValue == "29/02/2024" }
        let draft = try XCTUnwrap(descendant(host.view, UITextField.self))
        draft.becomeFirstResponder()
        DateFormatPrefs.apply(AccountFormatPreferences(country: "US", timezone: "Asia/Tokyo"))
        try await waitFor { self.accessible(host.view, label: "Civil date")?.accessibilityValue == "02/29/2024" }
        XCTAssertEqual(accessible(host.view, label: "Wall time")?.accessibilityValue, "8:05 AM")
        XCTAssertEqual(changes, 0)
        XCTAssertEqual(draft.text, "keep draft")
        XCTAssertTrue(draft.isFirstResponder)
    }

    @MainActor func testSettingsImportUsesTheRealAccountAdapterAndRetainsCandidatesOnFailure() async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let defaults = UserDefaults.standard
        let old = defaults.string(forKey: "dm.date_style")
        defaults.set("mdy", forKey: "dm.date_style")
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        defer {
            vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset()
            if let old { defaults.set(old, forKey: "dm.date_style") } else { defaults.removeObject(forKey: "dm.date_style") }
        }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        // The failed start-up read marked the app offline, which refuses the PATCH before it is sent.
        vm.onAppBackgrounded(); OfflineState.shared.markOnline()
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("No owned session") }
        let host = UIHostingController(rootView: AccountFormatControls(vm: vm, me: session.me))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        vm.loadLegacyFormatPreferences()
        XCTAssertEqual(vm.legacyFormatPreferences?.dateStyle, "mdy")
        XCTAssertFalse(RecoveryURLProtocol.requests().contains { $0.httpMethod == "PATCH" })
        RecoveryURLProtocol.route("/me", .init(status: 422, body: #"{"detail":"invalid style"}"#))
        vm.importFormatStyles(automatic: true)
        try await waitFor { vm.formatSaveReceipt == "Couldn't save. Try again." }
        let request = try XCTUnwrap(RecoveryURLProtocol.requests().last { $0.httpMethod == "PATCH" })
        let data = request.httpBody ?? request.httpBodyStream.map { stream -> Data in
            stream.open(); defer { stream.close() }
            var output = Data(), buffer = [UInt8](repeating: 0, count: 1024)
            while stream.hasBytesAvailable { let count = stream.read(&buffer, maxLength: buffer.count); if count <= 0 { break }; output.append(contentsOf: buffer.prefix(count)) }
            return output
        }
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(data)) as? [String: String])
        XCTAssertEqual(body, ["date_style": "auto", "time_style": "auto"])
        XCTAssertEqual(DateFormatPrefs.dateStyle, "auto")
        XCTAssertEqual(defaults.string(forKey: "dm.date_style"), "mdy")
        XCTAssertEqual(vm.legacyFormatPreferences?.dateStyle, "mdy")
    }

    // Twins: SettingsPage.test.tsx legacy import ordering ↔ AccountFormatPreferencesTest.kt.
    @MainActor func testImportCannotOverwriteNewerDateAndTimePicks() async throws {
        try await formatImportOrdering(importFirst: true)
    }
    @MainActor func testQueuedImportRetainsItsCandidateAfterEarlierPickerSaves() async throws {
        try await formatImportOrdering(importFirst: false)
    }
    @MainActor func testFailedQueuedImportRetainsItsCandidateForRetry() async throws {
        try await formatImportOrdering(importFirst: false, retryImport: true)
    }
    @MainActor private func formatImportOrdering(importFirst: Bool, retryImport: Bool = false) async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, initial)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let gate = RecoveryResponseGate()
        defer { gate.release(); vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset() }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        vm.legacyFormatPreferences = LegacyFormatPreferences(dateStyle: "mdy", timeStyle: "h12")
        func receipt(_ date: String, _ time: String) -> String {
            String(initial.dropLast()) + #", "date_style":""# + date + #"", "time_style":""# + time + #""}"#
        }
        if importFirst {
            RecoveryURLProtocol.route("/me", .init(body: receipt("mdy", "h12"), gate: gate),
                .init(body: receipt("ymd", "h12")), .init(body: receipt("ymd", "h24")))
            vm.importFormatStyles(automatic: false)
        } else if retryImport {
            RecoveryURLProtocol.route("/me", .init(body: receipt("dmy", "auto"), gate: gate),
                .init(body: receipt("ymd", "auto")), .init(status: 503, body: #"{"detail":"unavailable"}"#),
                .init(body: receipt("ymd", "h24")), .init(body: receipt("mdy", "h12")))
            vm.updateDateStyle("dmy")
        } else {
            RecoveryURLProtocol.route("/me", .init(body: receipt("dmy", "auto"), gate: gate),
                .init(body: receipt("ymd", "auto")), .init(body: receipt("mdy", "h12")), .init(body: receipt("mdy", "h24")))
            vm.updateDateStyle("dmy")
        }
        try await waitFor { gate.isPending }
        vm.updateDateStyle("ymd")
        if !importFirst { vm.importFormatStyles(automatic: false) }
        vm.updateTimeStyle("h24")
        XCTAssertEqual(RecoveryURLProtocol.requests().filter { $0.httpMethod == "PATCH" }.count, 1)
        XCTAssertEqual(vm.formatSaveReceipt, "Saving…")
        gate.release()
        try await waitFor { vm.formatControl("time_style").phase == .saved }
        if retryImport {
            XCTAssertNil(vm.legacyFormatPreferences)
            XCTAssertEqual(vm.formatControl("import").phase, .failed)
            vm.formatControl("import").retry()
            try await waitFor { vm.formatControl("import").phase == .saved }
        }
        let patches = try RecoveryURLProtocol.requests().filter { $0.httpMethod == "PATCH" }.map { request -> [String: String] in
            let data = request.httpBody ?? request.httpBodyStream.map { stream -> Data in
                stream.open(); defer { stream.close() }
                var output = Data(), buffer = [UInt8](repeating: 0, count: 1024)
                while stream.hasBytesAvailable { let count = stream.read(&buffer, maxLength: buffer.count); if count <= 0 { break }; output.append(contentsOf: buffer.prefix(count)) }
                return output
            }
            return try XCTUnwrap(JSONSerialization.jsonObject(with: XCTUnwrap(data)) as? [String: String])
        }
        var expected = importFirst
            ? [["date_style": "mdy", "time_style": "h12"], ["date_style": "ymd"], ["time_style": "h24"]]
            : [["date_style": "dmy"], ["date_style": "ymd"], ["date_style": "mdy", "time_style": "h12"], ["time_style": "h24"]]
        if retryImport { expected.append(["date_style": "mdy", "time_style": "h12"]) }
        XCTAssertEqual(patches, expected)
        XCTAssertEqual(vm.selectedDateStyle, importFirst ? "ymd" : "mdy")
        XCTAssertEqual(vm.selectedTimeStyle, retryImport ? "h12" : "h24")
        XCTAssertEqual(DateFormatPrefs.dateStyle, vm.selectedDateStyle)
        XCTAssertEqual(DateFormatPrefs.timeStyle, vm.selectedTimeStyle)
        XCTAssertNil(vm.legacyFormatPreferences)
        XCTAssertEqual(vm.formatControl("import").phase, .saved)
    }

    @MainActor func testOpenTimePickerChangesCycleWithoutMovingItsSelectedWallClock() async throws {
        DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", date_style: "mdy", time_style: "h24"))
        var changes = 0
        let host = UIHostingController(rootView: TimePickerSheet(initial: "08:05", onPick: { _ in changes += 1 }))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true; DateFormatPrefs.clear() }
        try await waitFor { self.descendant(host.view, UIDatePicker.self) != nil }
        let first = try XCTUnwrap(descendant(host.view, UIDatePicker.self))
        let selected = first.date
        DateFormatPrefs.apply(AccountFormatPreferences(country: "GB", date_style: "mdy", time_style: "h12"))
        try await waitFor { self.descendant(host.view, UIDatePicker.self)?.locale?.identifier.contains("US") == true }
        XCTAssertEqual(descendant(host.view, UIDatePicker.self)?.date, selected)
        XCTAssertEqual(changes, 0)
    }
    @MainActor private func descendant<T: UIView>(_ view: UIView, _ type: T.Type) -> T? {
        if let match = view as? T { return match }
        return view.subviews.lazy.compactMap { self.descendant($0, type) }.first
    }

    @MainActor private func accessible(_ root: UIView, label: String) -> NSObject? {
        root.layoutIfNeeded()
        var visited = Set<ObjectIdentifier>()
        func find(_ object: NSObject) -> NSObject? {
            guard visited.insert(ObjectIdentifier(object)).inserted else { return nil }
            if object.accessibilityLabel == label { return object }
            if let view = object as? UIView {
                for child in view.subviews { if let found = find(child) { return found } }
            }
            if let elements = object.accessibilityElements {
                for case let child as NSObject in elements { if let found = find(child) { return found } }
            } else {
                let count = object.accessibilityElementCount()
                if count > 0 && count < 500 {
                    for index in 0..<count {
                        if let child = object.accessibilityElement(at: index) as? NSObject, let found = find(child) { return found }
                    }
                }
            }
            return nil
        }
        return find(root)
    }
    @MainActor private func waitFor(_ condition: () -> Bool) async throws {
        for _ in 0..<1500 { if condition() { return }; try await Task.sleep(nanoseconds: 20_000_000) }
        XCTFail("Account formatting did not settle")
        throw NSError(domain: "AccountFormatPreferencesTests", code: 1)
    }

    @MainActor func testNewerCountryProfileCannotBeRevertedByAnOlderStyleReceipt() async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let gb = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, gb)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        defer { vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset() }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        let receipt = String(gb.dropLast()) + #", "date_style":"mdy"}"#
        let latest = gb.replacingOccurrences(of: #""country":"GB""#, with: #""country":"US""#)
        RecoveryURLProtocol.route("/me", .init(body: receipt, delay: 0.3), .init(body: latest))
        vm.updateDateStyle("mdy")
        try await waitFor { RecoveryURLProtocol.requests().contains { $0.httpMethod == "PATCH" } }
        _ = try await vm.refreshProfile()
        try await waitFor { vm.formatSaveReceipt == "Couldn't save. Try again." }
        XCTAssertEqual(DateFormatPrefs.context.country, "US")
        XCTAssertEqual(DateFormatPrefs.dateStyle, "auto"); XCTAssertEqual(vm.selectedDateStyle, "auto")
        XCTAssertEqual(fmtTime("08:05"), "8:05 AM")
    }

    func testAbsentRuntimeLocaleUsesBritishPolicyAndUtc() {
        let context = resolveFormatContext(AccountFormatPreferences(), DisplayRuntime(locale: "", timezone: "invalid"))
        XCTAssertEqual(context.dateOrder, "dmy"); XCTAssertEqual(context.hourCycle, "h24"); XCTAssertEqual(context.timezone, "UTC")
    }

    func testOldPayloadDecodesWithNullStyles() throws {
        let me = try decode(oldMe)
        XCTAssertNil(me.date_style)
        XCTAssertNil(me.time_style)
        XCTAssertEqual(me.timezone, "Asia/Kathmandu")
        XCTAssertEqual(me.hidden_features, ["cycle"])
        XCTAssertEqual(me.onboarding, ["welcome": "done"])
    }

    func testExplicitNullStylesDecode() throws {
        let me = try decode(String(oldMe.dropLast()) + #", "date_style":null,"time_style":null}"#)
        XCTAssertNil(me.date_style)
        XCTAssertNil(me.time_style)
    }

    func testMissingStylesDecodeIndependently() throws {
        let dateOnly = try decode(String(oldMe.dropLast()) + #", "date_style":"long"}"#)
        XCTAssertEqual(dateOnly.date_style, "long")
        XCTAssertNil(dateOnly.time_style)
        let timeOnly = try decode(String(oldMe.dropLast()) + #", "time_style":"h12"}"#)
        XCTAssertNil(timeOnly.date_style)
        XCTAssertEqual(timeOnly.time_style, "h12")
    }

    func testExplicitStylesRoundTrip() throws {
        for date in ["auto", "dmy", "mdy", "ymd", "long"] {
            for time in ["auto", "h12", "h24"] {
                let json = String(oldMe.dropLast()) + ", \"date_style\":\"\(date)\",\"time_style\":\"\(time)\"}"
                let restored = try JSONDecoder().decode(Me.self, from: JSONEncoder().encode(decode(json)))
                XCTAssertEqual(restored.date_style, date)
                XCTAssertEqual(restored.time_style, time)
                let patch = ProfileUpdate(date_style: date, time_style: time)
                let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: String])
                XCTAssertEqual(body, ["date_style": date, "time_style": time])
            }
        }
    }

    func testOldProfilePatchOmitsStyles() throws {
        let patch = try JSONDecoder().decode(ProfileUpdate.self, from: Data(#"{"unit_system":"imperial"}"#.utf8))
        XCTAssertNil(patch.date_style)
        XCTAssertNil(patch.time_style)
        let body = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(patch)) as? [String: String])
        XCTAssertEqual(body, ["unit_system": "imperial"])
    }

    func testStyleValidationRefusalDoesNotEndSession() {
        let invalid = ApiError.http(status: 422, body: #"{"detail":[{"type":"literal_error","loc":["body","time_style"],"msg":"Input should be 'auto', 'h12' or 'h24'"}]}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)
        XCTAssertFalse(OfflinePolicy.isApiRejection(invalid))
        for status in [401, 403] {
            XCTAssertTrue(OfflinePolicy.isApiRejection(ApiError.http(status: status, body: #"{"detail":"refused"}"#, contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
            XCTAssertFalse(OfflinePolicy.isApiRejection(ApiError.http(status: status, body: "<html>Sign in</html>", contentType: "text/html", requestId: nil, retryAfterSeconds: nil)))
        }
    }
    // TWIN: Android supersededReconciliationRetainsAttemptAndFinishesSaving.
    @MainActor func testSupersededReconciliationRetainsAttemptAndFinishesSaving() async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, initial)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let styleGate = RecoveryResponseGate(), reconciliation = RecoveryResponseGate()
        defer {
            styleGate.release(); reconciliation.release()
            vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset()
        }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        let styled = String(initial.dropLast()) + #", "date_style":"mdy"}"#
        let timezone = initial.replacingOccurrences(of: #""timezone":"UTC""#, with: #""timezone":"Asia/Tokyo""#)
        RecoveryURLProtocol.route("/me", .init(body: styled, gate: styleGate))
        vm.updateDateStyle("mdy")
        try await waitFor { styleGate.isPending }
        RecoveryURLProtocol.route("/me", .init(body: timezone))
        _ = try await vm.saveProfile(ProfileUpdate(timezone: "Asia/Tokyo"))
        XCTAssertTrue(styleGate.isPending)
        RecoveryURLProtocol.route("/me", .init(body: timezone, gate: reconciliation))
        styleGate.release()
        try await waitFor { reconciliation.isPending }
        RecoveryURLProtocol.route("/me", .init(body: initial))
        _ = try await vm.saveProfile(ProfileUpdate(timezone: "UTC"))
        XCTAssertTrue(reconciliation.isPending); XCTAssertEqual(vm.formatSaveReceipt, "Saving…")
        reconciliation.release()
        try await waitFor { vm.formatSaveReceipt == "Couldn't save. Try again." }
        XCTAssertEqual(vm.selectedDateStyle, "auto"); XCTAssertEqual(DateFormatPrefs.dateStyle, "auto")
    }

    func testMalformedOfflineCountriesUseSafeBritishFallback() {
        for country in ["constructor", "__proto__", "us", ""] {
            let context = resolveFormatContext(AccountFormatPreferences(country: country), DisplayRuntime(locale: "en-GB", timezone: "UTC"))
            XCTAssertEqual(context.dateOrder, "dmy"); XCTAssertEqual(context.hourCycle, "h24")
            XCTAssertEqual(fmtDate("2026-06-22", context: context), "22/06/2026")
            XCTAssertEqual(fmtTime("08:05", context: context), "08:05")
        }
    }

    @MainActor func testFailedChoiceRollsBackBesideNamedRetryUntilConfirmed() async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, initial)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        defer { vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset() }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("No session") }
        let host = UIHostingController(rootView: AccountFormatControls(vm: vm, me: session.me))
        let window = UIWindow(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        window.rootViewController = host; window.makeKeyAndVisible()
        defer { window.isHidden = true }
        RecoveryURLProtocol.route("/me", .init(status: 422, body: #"{"detail":"invalid style"}"#))
        vm.updateDateStyle("mdy")
        try await waitFor { vm.formatSaveReceipt == "Couldn't save. Try again." }
        XCTAssertEqual(vm.selectedDateStyle, "auto")
        XCTAssertEqual(DateFormatPrefs.dateStyle, "auto")
        XCTAssertEqual(fmtDate("2026-06-22"), "22/06/2026")
        try await waitFor { self.accessible(host.view, label: "Couldn't save. Try again.") != nil }
        XCTAssertFalse(accessible(host.view, label: "MM/DD/YYYY")?.accessibilityTraits.contains(.selected) == true)
        try await waitFor { self.accessible(host.view, label: "Retry: MM/DD/YYYY") != nil }
        // The canonical WriteErrorText announces this same accessible message on appearance/change.
        RecoveryURLProtocol.route("/me", .init(body: String(initial.dropLast()) + #", "date_style":"mdy"}"#))
        vm.retryFormatStyles()
        try await waitFor { vm.formatSaveReceipt == "Saved" }
        XCTAssertEqual(vm.selectedDateStyle, "mdy"); XCTAssertEqual(DateFormatPrefs.dateStyle, "mdy")
        try await waitFor { self.accessible(host.view, label: "Couldn't save. Try again.") == nil }
        RecoveryURLProtocol.route("/me", .init(status: 422, body: #"{"detail":"invalid style"}"#))
        vm.updateDateStyle("long")
        try await waitFor { vm.formatSaveReceipt == "Couldn't save. Try again." }
        RecoveryURLProtocol.route("/me", .init(body: String(initial.dropLast()) + #", "date_style":"ymd"}"#, delay: 0.2))
        vm.updateDateStyle("ymd")
        XCTAssertEqual(vm.formatSaveReceipt, "Saving…"); XCTAssertEqual(vm.selectedDateStyle, "ymd")
        XCTAssertEqual(DateFormatPrefs.dateStyle, "mdy")
        try await waitFor { vm.formatSaveReceipt == "Saved" }
        XCTAssertEqual(DateFormatPrefs.dateStyle, "ymd")
    }

    // Twins: web AuthProvider issued-save tests ↔ Android AccountFormatPreferencesTest.
    @MainActor func testDelayedTimezoneReceiptCannotReplaceNewerStyleInSessionOrVault() async throws {
        try await profileCompletionOrder(styleFirst: true)
    }
    @MainActor func testTimezoneCompletingFirstDoesNotRetireLaterStyleWhenReconciliationIsOffline() async throws {
        try await profileCompletionOrder(styleFirst: false)
    }
    @MainActor private func profileCompletionOrder(styleFirst: Bool) async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, initial)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let timezoneGate = RecoveryResponseGate(), styleGate = RecoveryResponseGate()
        defer {
            timezoneGate.release(); styleGate.release()
            vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset()
        }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        let timezone = initial.replacingOccurrences(of: #""timezone":"UTC""#, with: #""timezone":"Asia/Tokyo""#)
        let latest = String(timezone.dropLast()) + #", "date_style":"mdy"}"#
        RecoveryURLProtocol.route("/me", .init(body: timezone, gate: timezoneGate), .init(body: latest, gate: styleGate), .init(status: 503))
        var timezoneDone = false
        let slow = Task { defer { timezoneDone = true }; return try await vm.saveProfile(ProfileUpdate(timezone: "Asia/Tokyo")) }
        try await waitFor { timezoneGate.isPending }
        vm.updateDateStyle("mdy")
        try await waitFor { styleGate.isPending }
        if styleFirst {
            styleGate.release()
            try await waitFor { vm.formatSaveReceipt == "Saved" }
            XCTAssertTrue(timezoneGate.isPending); XCTAssertFalse(timezoneDone)
            timezoneGate.release()
            let accepted = try await slow.value
            XCTAssertFalse(accepted)
        } else {
            timezoneGate.release()
            let accepted = try await slow.value
            XCTAssertFalse(accepted); XCTAssertTrue(styleGate.isPending) // existing native latest-issued fence
            styleGate.release()
            try await waitFor { vm.formatSaveReceipt == "Saved" }
        }
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("No session") }
        XCTAssertEqual(session.me.date_style, "mdy"); XCTAssertEqual(DateFormatPrefs.dateStyle, "mdy")
        let stored = try XCTUnwrap(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
        XCTAssertEqual(try decode(stored.json).date_style, "mdy")
    }

    @MainActor func testPendingProfileReceiptPublishesNothingDuringDelayedLogout() async throws {
        RecoveryURLProtocol.reset(); RecoveryURLProtocol.configure(status: 503)
        let fixture = VMFixture.make()
        try! fixture.tokens.save(TokenPair(access_token: "access", refresh_token: "refresh", token_type: "bearer"))
        fixture.seedVault()
        let initial = String(RecoveryURLProtocol.me("Format").dropLast()) + #", "country":"GB","timezone":"UTC"}"#
        fixture.vault.write("user-1", "family-1", VaultDatasets.ME, initial)
        let vm = MainViewModel(repo: fixture.repository, startBackgroundWork: false)
        let saveGate = RecoveryResponseGate(), logoutGate = RecoveryResponseGate()
        defer {
            saveGate.release(); logoutGate.release()
            vm.onAppBackgrounded(); fixture.tearDown(); DateFormatPrefs.clear(); RecoveryURLProtocol.reset()
        }
        try await waitFor { if case .LoggedIn = vm.auth { return true }; return false }
        vm.onAppBackgrounded()
        OfflineState.shared.markOnline()
        let stored = fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.json
        RecoveryURLProtocol.route("/me", .init(body: String(initial.dropLast()) + #", "date_style":"mdy"}"#, gate: saveGate))
        RecoveryURLProtocol.route("/auth/logout", .init(gate: logoutGate))
        var saveDone = false
        let pending = Task { defer { saveDone = true }; return try await vm.saveProfile(ProfileUpdate(date_style: "mdy")) }
        try await waitFor { saveGate.isPending }
        let generation = fixture.tokens.displayGeneration()
        vm.logout()
        try await waitFor { logoutGate.isPending }
        let afterEnding = DateFormatPrefs.context
        XCTAssertEqual(generation, fixture.tokens.displayGeneration()) // still in server wait
        XCTAssertFalse(saveDone)
        saveGate.release()
        let accepted = try await pending.value
        XCTAssertFalse(accepted); XCTAssertTrue(logoutGate.isPending)
        guard case .LoggedIn(let session) = vm.auth else { return XCTFail("logout should still be waiting") }
        XCTAssertNil(session.me.date_style); XCTAssertEqual(session.me.timezone, "UTC")
        XCTAssertEqual(DateFormatPrefs.context, afterEnding)
        XCTAssertEqual(fixture.vault.read("user-1", "family-1", VaultDatasets.ME)?.json, stored)
        logoutGate.release()
        try await waitFor { if case .LoggedOut = vm.auth { return true }; return false }
        XCTAssertNil(fixture.vault.read("user-1", "family-1", VaultDatasets.ME))
    }

}
