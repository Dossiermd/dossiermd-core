import XCTest
@testable import DossierMD

// Twins: web StarterNavigation.test.tsx ↔ Android SettingsSystemReachabilityTest.
final class StarterNavigationTests: XCTestCase {
    @MainActor func testMoreFeaturesAndSettingsShareOneChooserWithoutWriting() async throws {
        let hidden = ["cycle", "journal", "future_key"]
        let h = try await SettingsShellHarness.open(usageCase: "solo", hidden: hidden)
        defer { h.close() }
        try await h.activate("Menu")
        try await h.activate("More features")
        try await h.assertHeading("Choose features")
        try await h.activate("Back to settings")
        try await h.activate("Choose features")
        try await h.assertHeading("Choose features")
        XCTAssertEqual(h.confirmedHidden, hidden)
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
        h.assertSelectedPerson("member-1")
    }

    @MainActor func testEmailInHelpActionOpensNotificationsAndExistingCardWithoutWriting() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu")
        try await h.activate("Help")
        try await h.activate("Forward emails into DossierMD")
        try await h.activate("Settings → Email in")
        try await h.assertHeading("Notifications & reminders")
        try await h.assertText("Email in")
        try await h.assertText(EMAIL_IN_CONSENT_LABEL)
        try await h.assertDisabled(EMAIL_IN_ENABLE_LABEL)
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testReceivingOffKeepsEmailHelpAndExistingInboxReachableWithoutWriting() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], operatorFlags: ["email_in": false])
        defer { h.close() }
        try await h.activate("Menu")
        try await h.activate("Help")
        try await h.activate("Forward emails into DossierMD")
        try await h.activate("Settings → Email in")
        try await h.assertHeading("Notifications & reminders")
        try await h.assertText(EMAIL_IN_UNAVAILABLE_NOTE)
        try await h.assertAbsent(EMAIL_IN_ENABLE_LABEL)
        try await h.activate("Open Inbox")
        try await h.assertText("Nothing to file")
        h.assertSelectedPerson("member-1")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor private func openConnection(_ status: String = "accepted", usage: String = "solo", lookupStatus: Int = 200, missing: Bool = false, lookupGate: RecoveryResponseGate? = nil) async throws -> SettingsShellHarness {
        let h = try await SettingsShellHarness.open(usageCase: usage, hidden: ["connections"])
        RecoveryURLProtocol.route("/shares/overview", .init(body:
            #"{"items":[{"id":"con-1","kind":"connection","title":"Other family","status":"active","created_at":"2026-10-19T12:00:00Z"}],"report_schedules":[]}"#))
        RecoveryURLProtocol.route("/connections", .init(status: lookupStatus, body: missing ? "[]" : connection(status), gate: lookupGate))
        do {
            try await h.activate("Menu")
            try await h.activate("Settings")
            try await h.activate("Family & access")
            try await h.activate("Sharing & access")
            try await h.activate("Revoke")
            return h
        } catch { h.close(); throw error }
    }
    private func connection(_ status: String) -> String {
        #"[{"id":"con-1","status":"\#(status)","direction":"outgoing","other_family_id":"other-1","other_family_name":"Other family"}]"#
    }

    @MainActor func testDelayedConnectionLookupThenNotificationsAndBackCanRevokeAgain() async throws {
        let gate = RecoveryResponseGate()
        let h = try await openConnection(lookupGate: gate)
        defer { gate.release(); h.close() }
        try await waitUntil { gate.isPending }
        try await h.assertDisabled("Revoke")
        try await h.activate("Notifications")
        try await h.assertHeading("Notifications")
        gate.release()
        RecoveryURLProtocol.route("/connections", .init(body: connection("accepted")))
        // Notifications is a top-level page: it replaces the settings stack, so the way back is
        // the menu again.
        for step in ["Menu", "Settings", "Family & access", "Sharing & access"] { try await h.activate(step) }
        try await h.assertEnabled("Revoke")
        try await h.assertAbsent("Disconnect from Other family?")
        try await h.activate("Revoke")
        try await h.assertText("Disconnect from Other family?")
        XCTAssertEqual(RecoveryURLProtocol.count("/connections"), 2)
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    // Twins: Android SharingScheduleTest ↔ web DisconnectDialog.test.tsx.
    @MainActor func testLostDisconnectAndPendingCancellationResponsesRetireConfirmationAndRefresh() async throws {
        for status in ["accepted", "pending"] {
            for (failure, goOffline) in [(URLError.Code.timedOut, false), (.networkConnectionLost, false),
                                         (.timedOut, true), (.networkConnectionLost, true)] {
                let h = try await openConnection(status)
                let gate = RecoveryResponseGate()
                defer { gate.release(); h.close() }
                let title = status == "pending" ? "Cancel this connection request?" : "Disconnect from Other family?"
                try await h.assertText(title)
                let reads = RecoveryURLProtocol.count("/shares/overview")
                RecoveryURLProtocol.route("/revoke", .init(failure: failure, gate: gate))
                try await h.activate(status == "pending" ? "Cancel request" : "Keep & disconnect")
                try await waitUntil { gate.isPending }
                // The server committed; only the response is lost. The next read is authoritative.
                RecoveryURLProtocol.route("/shares/overview", .init(body: #"{"items":[],"report_schedules":[]}"#))
                if goOffline { OfflineState.shared.markOffline(nil) }
                gate.release()
                try await h.assertAbsent(title)
                try await h.assertText(UNCONFIRMED_WRITE_MESSAGE)
                if goOffline {
                    XCTAssertTrue(OfflineState.shared.offline)
                    XCTAssertEqual(h.requests.filter { $0.httpMethod == "POST" }.count, 1)
                    let offlineReads = RecoveryURLProtocol.count("/shares/overview")
                    OfflineState.shared.markOnline()
                    try await waitUntil { RecoveryURLProtocol.count("/shares/overview") > offlineReads }
                }
                try await waitUntil { RecoveryURLProtocol.count("/shares/overview") > reads }
                try await h.assertAbsent(title)
                try await h.assertText("You're not sharing anything externally right now.")
                XCTAssertEqual(h.requests.filter { $0.httpMethod == "POST" }.count, 1)
            }
        }
    }

    @MainActor func testSoloAndDowngradeKeepAccessReview() async throws {
        for usage in ["solo", "family", "loading", "people-downgrade", "logins-downgrade"] {
            let h = try await openConnection(usage: usage)
            defer { h.close() }
            try await h.assertText("Disconnect from Other family?")
            try await h.assertText("Keep their people in my tree")
            try await h.activate("Remove from my tree")
            try await h.assertText("Also revoke records you shared with Other family")
            try await h.activate("Cancel")
            try await h.assertAbsent("Disconnect from Other family?")
            XCTAssertTrue(h.requests.contains { $0.httpMethod == "GET" && $0.url?.path == "/units/family-1/connections" })
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
            h.assertSelectedPerson("member-1")
        }
    }

    @MainActor func testPendingRequestThatBecameAcceptedIsNotEnded() async throws {
        let h = try await openConnection("pending")
        defer { h.close() }
        try await h.assertText("Cancel this connection request?")
        let reads = RecoveryURLProtocol.count("/shares/overview")
        RecoveryURLProtocol.route("/revoke", .init(status: 409,
            body: #"{"detail":{"code":"connection_changed","message":"This connection changed. Review it again."}}"#))
        try await h.activate("Cancel request")
        try await h.assertAbsent("Cancel this connection request?")
        try await h.assertText("This connection changed. Review it again.")
        try await waitUntil { RecoveryURLProtocol.count("/shares/overview") > reads }
        let posts = h.requests.filter { $0.httpMethod == "POST" }
        XCTAssertEqual(posts.count, 1)
        XCTAssertEqual(try query(posts[0])["expected_status"], "pending")
    }

    @MainActor func testConfirmingWhileOfflineSaysNothingWasSent() async throws {
        let h = try await openConnection("pending")
        defer { h.close(); OfflineState.shared.markOnline() }
        try await h.assertText("Cancel this connection request?")
        OfflineState.shared.markOffline(nil)
        try await h.activate("Cancel request")
        try await h.assertText(OFFLINE_WRITE_MESSAGE)
        try await h.assertText("Cancel this connection request?")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    private func query(_ request: URLRequest) throws -> [String: String] {
        let items = URLComponents(url: try XCTUnwrap(request.url), resolvingAgainstBaseURL: false)?.queryItems ?? []
        return Dictionary(uniqueKeysWithValues: items.map { ($0.name, $0.value ?? "") })
    }

    @MainActor func testTheTreeAndRecordChoicesAreSentSeparatelyForTheOpenFamily() async throws {
        executionTimeAllowance = 300
        for remove in [false, true] {
            for revoke in [false, true] {
                let h = try await openConnection()
                defer { h.close() }
                try await h.assertText("Disconnect from Other family?")
                RecoveryURLProtocol.route("/revoke", .init(body: String(connection("revoked").dropFirst().dropLast())))
                if remove { try await h.activate("Remove from my tree") }
                if revoke { try await h.activate("Also revoke records you shared with Other family") }
                try await h.activate(remove ? "Disconnect" : "Keep & disconnect")
                try await waitUntil { h.requests.contains { $0.httpMethod == "POST" } }
                let request = try XCTUnwrap(h.requests.first { $0.httpMethod == "POST" })
                XCTAssertEqual(request.url?.path, "/connections/con-1/revoke")
                XCTAssertEqual(try query(request), ["family_id": "family-1", "expected_status": "accepted",
                                                    "mode": remove ? "remove" : "preserve", "revoke_shares": revoke ? "true" : "false"])
            }
        }
    }
    @MainActor func testMedicalHistoryKeepsAnAllergiesReadPathForViewers() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], role: "viewer")
        defer { h.close() }
        try await h.activate("Menu")
        try await h.activate("Medical history")
        try await h.activate("Open allergies page")
        try await h.assertHeading("Allergies & intolerances")
        h.assertSelectedPerson("member-1")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testYourDataKeepsImportAndIntegrationEntryPoints() async throws {
        for (destination, detail) in [("Import data", "Files and exports from other apps"), ("Integrations", "Connected apps and devices")] {
            let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
            defer { h.close() }
            try await h.activate("Menu")
            try await h.activate("Your data")
            try await h.activate("\(destination), \(detail)")
            try await h.assertHeading(destination)
            h.assertSelectedPerson("member-1")
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
        }
    }

    @MainActor func testMissingAndRejectedConnectionsNeverFallThroughToRemove() async throws {
        for missing in [false, true] {
            let h = try await openConnection("rejected", missing: missing)
            defer { h.close() }
            try await h.assertText("This connection is no longer active.")
            try await h.assertAbsent("Keep & disconnect")
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
        }
    }
    @MainActor func testRefusedLookupRetiresProtectedConnection() async throws {
        let h = try await openConnection(lookupStatus: 403)
        defer { h.close() }
        try await h.assertAbsent("Other family")
        try await h.assertAbsent("Keep & disconnect")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    @MainActor func testPendingCancellationSendsTheStatusOnScreen() async throws {
        let h = try await openConnection("pending")
        defer { h.close() }
        try await h.assertText("Cancel this connection request?")
        RecoveryURLProtocol.route("/revoke", .init(body: String(connection("revoked").dropFirst().dropLast())))
        try await h.activate("Cancel request")
        try await waitUntil { h.requests.contains { $0.httpMethod == "POST" } }
        let request = try XCTUnwrap(h.requests.first { $0.httpMethod == "POST" })
        XCTAssertEqual(try query(request), ["family_id": "family-1", "expected_status": "pending",
                                            "mode": "remove", "revoke_shares": "false"])
        XCTAssertEqual(h.requests.filter { $0.httpMethod == "GET" && $0.url?.path == "/units/family-1/connections" }.count, 1)
    }

    @MainActor func testHelpKeepsOperatorGatedContactSupport() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu")
        try await h.activate("Help")
        try await h.activate("Contact support")
        try await h.assertHeading("Support")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testEveryPrePackageFeatureIsReachable() async throws {
        // One fresh shell per case: the loop as a whole outlasts the default minute.
        executionTimeAllowance = 600
        let url = try XCTUnwrap(Bundle(for: Self.self).url(forResource: "settings_navigation_v1", withExtension: "json"))
        let fixture = try XCTUnwrap(JSONSerialization.jsonObject(with: Data(contentsOf: url)) as? [String: Any])
        let rows = try XCTUnwrap(fixture["leaves"] as? [[String: Any]])
        for row in rows where row["ios"] is String {
            let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
            defer { h.close() }
            let steps = try XCTUnwrap(row["ios_steps"] as? [String], "Journey for \(row["id"] ?? "")")
            for step in steps {
                try await h.activate(step)
                // The menu has its own "Your data": wait until Settings has replaced it.
                if step == "Settings" { try await h.assertText("Appearance"); try await h.assertAbsent("Help") }
            }
            try await h.assertText(try XCTUnwrap(row["ios_text"] as? String))
            h.assertSelectedPerson("member-1")
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" }, "Navigation must not write: \(row["id"] ?? "")")
        }
    }

    @MainActor func testLookupFailureDoesNotClaimAnUnconfirmedWrite() async throws {
        let h = try await openConnection(lookupStatus: 503)
        defer { h.close() }
        try await h.assertText("Couldn't load this connection. Try again.")
        try await h.assertAbsent("Keep & disconnect")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testShellMountAndSectionNavigationNeverPatchHiddenList() async throws {
        for usage in ["solo", "family", "loading", "people-downgrade", "logins-downgrade"] {
            let hidden = ["cycle", "journal", "future_key"]
            let h = try await SettingsShellHarness.open(usageCase: usage, hidden: hidden)
            defer { h.close() }
            try await h.activate("Menu"); try await h.activate("Settings")
            for section in SETTINGS_SECTIONS {
                try await h.activate(section.label)
                try await h.assertHeading(section.label)
                try await h.activate("Back to settings")
            }
            XCTAssertEqual(h.confirmedHidden, hidden)
            XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
            h.assertSelectedPerson("member-1")
        }
    }
    @MainActor func testViewerCanChooseMenuThenReachTheEnabledTracker() async throws {
        try await chooseThenOpen("family", role: "viewer")
    }
    @MainActor func testChooserReopensTheTrackerForEveryUsageCase() async throws {
        // One fresh shell per case: the loop as a whole outlasts the default minute.
        executionTimeAllowance = 600
        for usage in ["solo", "family", "loading", "people-downgrade", "logins-downgrade"] {
            try await chooseThenOpen(usage, role: "owner")
        }
    }
    @MainActor private func chooseThenOpen(_ usage: String, role: String) async throws {
        let h = try await SettingsShellHarness.open(usageCase: usage, hidden: ["journal", "future_key"], role: role)
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("More features")
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing fixture session") }
        var confirmed = session.me
        confirmed.hidden_features = ["future_key"]
        // The save reads the profile fresh before it patches: the server still hides the page
        // until the PATCH, which answers (and every read after it sees) the new list. A background
        // read of the profile can come first, so the change follows the PATCH, not a read count.
        RecoveryURLProtocol.routeOncePatched("/me",
            .init(body: String(decoding: try JSONEncoder().encode(confirmed), as: UTF8.self)))
        try await h.activate("Journal")
        try await waitUntil { h.confirmedHidden == ["future_key"] }
        try await h.activate("Menu"); try await h.activate("Journal")
        try await h.assertHeading("Journal")
        XCTAssertEqual(h.recordedMethods.filter { $0 == "PATCH" }.count, 1)
        XCTAssertTrue(h.recordedMethods.allSatisfy { ["GET", "PATCH"].contains($0) })
        h.assertSelectedPerson("member-1")
    }

    @MainActor func testOperatorOffCannotBeReenabled() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [], operatorFlags: ["journal": false, "support": false])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("More features")
        try await h.assertHeading("Choose features")
        try await h.assertAbsent("Journal")
        try await h.activate("Menu"); try await h.activate("Help")
        try await h.assertHeading("Help center")
        try await h.assertAbsent("Contact support")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }
    @MainActor func testSearchUsesTheSamePrimaryProjection() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        try await h.activate("Menu"); try await h.activate("Search")
        try await h.assertAbsent("Allergies")
        try await h.assertAbsent("Activity log")
        try await h.activate("More features")
        try await h.assertHeading("Choose features")
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testPersonallyHiddenDeepLinkKeepsTheRecoveryPanel() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: ["journal", "future_key"])
        defer { h.close() }
        // A deep-link check is separate from the inventory's visible journeys.
        PendingNav.shared.route = "journal"
        try await h.activate("Manage features")
        try await h.assertHeading("Choose features")
        XCTAssertEqual(h.confirmedHidden, ["journal", "future_key"])
        XCTAssertTrue(h.recordedMethods.allSatisfy { $0 == "GET" })
    }

    @MainActor func testFavouriteHubsAndDeepLinksSurvive() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        guard case .LoggedIn(let session) = h.vm.auth else { return XCTFail("Missing fixture session") }
        var me = session.me
        me.favorite_hubs = ["hub-fixture"]
        RecoveryURLProtocol.route("/me", .init(body: String(decoding: try JSONEncoder().encode(me), as: UTF8.self)))
        let hub = #"{"id":"hub-fixture","member_id":"member-1","title":"Fictional care hub","default_window":{"preset":"90d"},"tiles":[]}"#
        RecoveryURLProtocol.route("/hubs", .init(body: "[\(hub)]"))
        RecoveryURLProtocol.route("/hubs/hub-fixture", .init(body: hub))
        RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"user_id":"user-1"}"#))
        RecoveryURLProtocol.route("/hub-data", .init(body: #"{"window":{"start":"2026-07-21T00:00:00Z","end":"2026-10-19T12:00:00Z"},"tz":"Europe/London","generated_at":"2026-10-19T12:00:00Z","tiles":[]}"#))
        _ = try await h.vm.refreshProfile()
        try await h.activate("Menu"); try await h.activate("Me")
        try await h.activate("Fictional care hub")
        try await h.assertHeading("Fictional care hub")
        h.assertSelectedPerson("member-1")
        XCTAssertTrue(h.requests.contains { $0.httpMethod == "GET" && $0.url?.path.hasSuffix("/hubs/hub-fixture") == true })
        // Hub-data is an existing POST read; navigation must not mutate a profile or record.
        XCTAssertTrue(h.requests.allSatisfy { $0.httpMethod == "GET" ||
            ($0.httpMethod == "POST" && $0.url?.path.hasSuffix("/hub-data") == true) })
        h.go("allergies/member-1")
        try await h.assertHeading("Allergies & intolerances")
        h.assertSelectedPerson("member-1")
    }

}
