import Foundation
import XCTest
@testable import DossierMD

/// Email in — navigation, deep links and the menu registry. Twins: web lib/nav.ts +
/// lib/features.ts + components/NotificationsBell.tsx; Android ui/AppRoot.kt +
/// ui/PersonNavigation.kt.
@MainActor
final class InboxNavigationTests: XCTestCase {
    private func notification(kind: String, inboundMessageId: String?) throws -> NotificationOut {
        var json: [String: Any] = ["id": "n1", "kind": kind, "member_id": "member-1"]
        if let inboundMessageId { json["inbound_message_id"] = inboundMessageId }
        return try JSONDecoder().decode(
            NotificationOut.self,
            from: JSONSerialization.data(withJSONObject: json)
        )
    }

    func testInboxNotificationsOpenTheItemNotThePerson() throws {
        XCTAssertEqual(destinationFor(try notification(kind: "inbox", inboundMessageId: "item-1")), "inbox/item-1")
        XCTAssertEqual(destinationFor(try notification(kind: "inbox_held", inboundMessageId: "item-2")), "inbox/item-2")
        XCTAssertEqual(destinationFor(try notification(kind: "inbox", inboundMessageId: nil)), "inbox")
        XCTAssertEqual(destinationFor(try notification(kind: "inbox_held", inboundMessageId: "")), "inbox")
        XCTAssertEqual(
            notificationUserInfo(try notification(kind: "inbox", inboundMessageId: "item-1"), familyId: "f1")["route"],
            "inbox/item-1"
        )
    }

    func testPendingRouteAllowlistAcceptsInboxRoutesOnly() {
        XCTAssertTrue(isAllowedPendingRoute("inbox"))
        XCTAssertTrue(isAllowedPendingRoute("inbox/7f9c2c1e-0b1a-4d8e-9a55-2f0d7c3b1a10"))
        XCTAssertTrue(isAllowedPendingRoute("inbox/item-1?next=settings"))
        XCTAssertEqual(pendingNavDestination("inbox/item-1?next=settings"), "inbox/item-1")
        XCTAssertFalse(isAllowedPendingRoute("inbox/item-1/file"))
        XCTAssertFalse(isAllowedPendingRoute("inbox/..%2Fsettings"))
        XCTAssertTrue(isAllowedPendingRoute("inbox/item-1?"))
        XCTAssertEqual(pendingNavDestination("inbox/item-1?"), "inbox/item-1")
        XCTAssertFalse(isAllowedPendingRoute("inbox//item-1"))
        XCTAssertFalse(isAllowedPendingRoute("inbox/"))
    }

    func testInboxSitsBesideDocumentsInTheRecordsGroup() {
        let records = navGroups.first { $0.title == "Records" }
        XCTAssertEqual(records?.dests.prefix(2).map(\.route), ["documents", "inbox"])
        XCTAssertEqual(Dest.Inbox.label, "Inbox")
        XCTAssertEqual(Dest.Inbox.flag, "email_in")
        XCTAssertEqual(flagByRoute["inbox"], "email_in")
        let hideable = HIDEABLE_FEATURES.first { $0.key == "email_in" }
        XCTAssertEqual(hideable?.label, "Inbox")
        XCTAssertEqual(hideable?.group, "Records")
    }

    func testDocumentsRouteSuppliesTheInboxCallbackOnlyToDocuments() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        let documents = source.components(separatedBy: "case \"documents\":").last?
            .components(separatedBy: "case \"collection\":").first ?? ""
        XCTAssertTrue(documents.contains("onOpenInbox:"))
        let assistant = source.components(separatedBy: "case \"assistant\":").last?
            .components(separatedBy: "case \"measurements\":").first ?? ""
        XCTAssertFalse(assistant.contains("onOpenInbox:"))
    }

    func testSettingsOpensOwnedInboxHistoryWithoutReceivingGate() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        let inbox = source.components(separatedBy: "case \"inbox\":").last?.components(separatedBy: "case \"history\":").first ?? ""
        XCTAssertTrue(inbox.contains("InboxItemScreen("))
        XCTAssertTrue(inbox.contains("InboxScreen("))
        XCTAssertFalse(inbox.contains("RequireFlag("))
        let settings = source.components(separatedBy: "case \"settings\":").last?.components(separatedBy: "case \"security\":").first ?? ""
        XCTAssertTrue(settings.contains("onOpenInbox:"))
    }

    /// Every declared feature route is gated by its own flag, plain and with a person, whatever
    /// opens it. Twin: Android ShellNavigationTest "every declared feature route resolves through
    /// the centralized guard".
    func testEveryDeclaredFeatureRouteResolvesThroughTheCentralGuard() {
        for (route, flag) in flagByRoute where route != "inbox" {
            XCTAssertEqual(routeGateFlag(route), flag, route)
            XCTAssertEqual(routeGateFlag("\(route)/member-1"), flag, "\(route)/member-1")
            XCTAssertEqual(routeGateFlag("\(route)?member=member-1"), flag, "\(route)?member=member-1")
        }
    }

    /// The pages reached from inside a feature close with it. Twin: Android ShellNavigationTest
    /// "feature guard resolves top level query member and drill down routes".
    func testDrillDownRoutesInheritTheirFeaturesFlag() {
        let expected: [(String, String?)] = [
            ("document/doc-1", "documents"), ("collection/col-1", "documents"),
            ("extract", "documents"), ("extract/doc-1", "documents"),
            ("condition/rec-1", "condition_hubs"), ("hubs/hub-1", "condition_hubs"),
            ("support/ticket-1", "support"), ("ai-assistants", "mcp_connector"),
            ("measurement-data", "measurements"),
            ("exercise/strength", "exercise"), ("exercise/classes", "exercise_classes"),
            ("cycle/member-1", "cycle"), ("cycle/member-1/intimacy", "intimacy_log"),
            ("intimacy/member-1", "intimacy_log"),
            ("history", "family_history"), ("history/person/member-1?subject=member-2", "family_history"),
            // Owned Inbox history stays reachable while receiving is off.
            ("inbox", nil), ("inbox/item-1", nil),
            ("me", nil), ("person/member-1", nil), ("settings", nil), ("api-keys", nil),
            ("measurements", nil), ("record/rec-1", nil),
        ]
        for (route, flag) in expected { XCTAssertEqual(routeGateFlag(route), flag, route) }
        XCTAssertNil(flagByRoute["ai-assistants"], "its help article stays visible with the feature off")
    }

    /// One guard around the whole route switch: a page that wraps its own copy can disagree with it.
    func testTheRouteSwitchHasExactlyOneGuard() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(contentsOf: root.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8)
        XCTAssertEqual(source.components(separatedBy: "RequireFlag(flag, session: session").count, 2)
        XCTAssertFalse(source.contains("RequireFlag(\""))
        // An open upload sheet closes with the family it was opened in.
        let documents = source.components(separatedBy: "case \"documents\":").last?
            .components(separatedBy: "case \"record\":").first ?? ""
        XCTAssertTrue(documents.contains(#".id("\(session.me.id)|\(session.activeFamilyId)")"#))
    }

    /// RequireFlag must honor both readiness and fail-closed defaults through Session.operatorFlag.
    /// Twins: web RequireFlag test, Android PersonNavigationTest. Owned Inbox history is exempt above.
    func testRequireFlagResolvesThroughSessionOperatorFlag() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let source = try String(
            contentsOf: root.appendingPathComponent("DossierMD/App/RouteBuilder.swift"), encoding: .utf8
        )
        let guardBody = source.components(separatedBy: "struct RequireFlag<Content: View>: View {").last ?? ""
        XCTAssertTrue(guardBody.contains("session.operatorFlag(flag)"))
        XCTAssertFalse(guardBody.contains("session.featureFlags[flag] ?? true"))
    }
}

/// Filing regressions exercise the actual builder used by InboxItemScreen. Fake data only.
@MainActor
final class InboxFilingScreenTests: XCTestCase {
    private func decode<T: Decodable>(_ type: T.Type, _ json: String) throws -> T {
        try JSONDecoder().decode(type, from: Data(json.utf8))
    }

    private func detail() throws -> InboxItemDetailOut {
        try decode(InboxItemDetailOut.self, """
        {"id":"item-1","status":"ready","received_at":"2026-10-01T12:00:00Z",
         "expires_at":"2026-10-31T12:00:00Z",
         "parts":[
          {"part_id":"1","filename":"fake.pdf","content_type":"application/pdf","kind":"attachment","password_needed":true},
          {"part_id":"2","filename":"blocked.pdf","content_type":"application/pdf","kind":"attachment","infected":true},
          {"part_id":"3","filename":"fake.ics","content_type":"text/calendar","kind":"ics"}],
         "proposals":[{"proposal_id":"p1","kind":"new","date":"2026-10-14","time":"09:00","title":"Appointment","location":"Room"}]}
        """)
    }

    func testPrivateProposalsSkipAndRestoreChoicesWithoutAppointmentOnlyFiling() throws {
        var d = try detail()
        d.parts = []
        d.proposals[0].kind = "reschedule"
        d.proposals[0].match_event_id = "e1"
        let actions = ["p1": "update"]
        let edit = EventCreate(member_id: "m1", scheduled_for: "2026-10-15", title: "Edited")
        let privateRequest = buildFileRequest(d, memberId: "m1", keepEmail: false, keepPrivate: true,
                                             actions: actions, edits: ["p1": edit])
        XCTAssertEqual(privateRequest.appointments.map(\.action), ["skip"])
        XCTAssertNil(privateRequest.appointments[0].event_id)
        XCTAssertNil(privateRequest.appointments[0].title)
        XCTAssertFalse(canFile(privateRequest))
        let restored = buildFileRequest(d, memberId: "m1", keepEmail: false, keepPrivate: false,
                                        actions: actions, edits: ["p1": edit])
        XCTAssertEqual(restored.appointments.map(\.action), ["update"])
        XCTAssertEqual(restored.appointments[0].title, "Edited")
        XCTAssertTrue(canFile(restored))
        d.is_private = true
        XCTAssertEqual(buildFileRequest(d, memberId: "m1", keepPrivate: false, actions: actions).appointments.map(\.action), ["skip"])
    }

    func testFilingExcludesUnsafePartsAndSendsTheUnlockPassword() throws {
        let request = buildFileRequest(try detail(), memberId: "m1", keepEmail: false,
                                      passwords: ["1": "fake-password", "2": "ignored"])
        XCTAssertEqual(request.parts.map(\.part_id), ["1"])
        XCTAssertEqual(request.parts.first?.password, "fake-password")
        let excluded = buildFileRequest(try detail(), memberId: "m1", included: ["1": false],
                                       passwords: ["1": "fake-password"])
        XCTAssertNil(excluded.parts.first?.password)
    }

    func testPrivateCalendarAttachmentIsIncludedByDefaultAndCanBeExcluded() throws {
        var d = try detail()
        d.is_private = true
        d.parts = d.parts.filter { $0.kind == "ics" }
        d.proposals = []
        let included = buildFileRequest(d, memberId: "m1", keepEmail: false)
        XCTAssertEqual(included.parts.map(\.part_id), ["3"])
        XCTAssertEqual(included.parts.first?.include, true)
        XCTAssertEqual(included.private, true)
        XCTAssertTrue(canFile(included))

        let excluded = buildFileRequest(d, memberId: "m1", keepEmail: false, included: ["3": false])
        XCTAssertEqual(excluded.parts.map(\.part_id), ["3"])
        XCTAssertEqual(excluded.parts.first?.include, false)
        XCTAssertFalse(canFile(excluded))
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(excluded)) as? [String: Any])
        let parts = try XCTUnwrap(json["parts"] as? [[String: Any]])
        XCTAssertEqual(parts.first?["include"] as? Bool, false)
    }

    func testNonPrivateAndInfectedCalendarsAreNotFileableAttachments() throws {
        var d = try detail()
        d.parts = d.parts.filter { $0.kind == "ics" }
        d.proposals = []
        let publicItem = buildFileRequest(d, memberId: "m1", keepEmail: false, keepPrivate: true)
        XCTAssertTrue(publicItem.parts.isEmpty)
        XCTAssertFalse(canFile(publicItem))
        d.is_private = true
        d.parts[0].infected = true
        let infected = buildFileRequest(d, memberId: "m1", keepEmail: false)
        XCTAssertTrue(infected.parts.isEmpty)
        XCTAssertFalse(canFile(infected))
    }

    func testPrivateCalendarsStayFileableButCannotBePreviewed() throws {
        var d = try detail()
        d.is_private = true
        XCTAssertEqual(fileableParts(d.parts, isPrivate: d.is_private).map(\.part_id), ["1", "3"])
        XCTAssertTrue(canPreviewPart(d.parts[0]))
        XCTAssertFalse(canPreviewPart(d.parts[1])) // Infected attachment.
        XCTAssertFalse(canPreviewPart(d.parts[2])) // Private ICS has no preview endpoint.
        var dropped = d.parts[2]
        dropped.kind = "dropped"
        XCTAssertFalse(canPreviewPart(dropped))
        d.parts = [d.parts[2]]
        d.proposals = []
        let included = buildFileRequest(d, memberId: "m1", keepEmail: false)
        XCTAssertEqual(included.parts.first?.include, true)
        XCTAssertTrue(canFile(included))
        XCTAssertFalse(canFile(buildFileRequest(d, memberId: "m1", keepEmail: false, included: ["3": false])))
    }

    func testPreviewButtonAndOpenGuardUseTheAttachmentOnlyBoundary() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let screen = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/InboxScreen.swift"), encoding: .utf8)
        let row = screen.components(separatedBy: "private func attachmentRow(").last?
            .components(separatedBy: "private func proposalRow(").first ?? ""
        let preview = row.components(separatedBy: "if canPreviewPart(p) {").last ?? ""
        XCTAssertTrue(row.contains("if canPreviewPart(p) {"))
        XCTAssertTrue(preview.contains("Image(systemName: \"eye\")"))
        let guardBody = screen.components(separatedBy: "private func openPart(").last ?? ""
        XCTAssertTrue(guardBody.contains("detail.value?.status == \"ready\", canPreviewPart(p)"))
        XCTAssertFalse(guardBody.contains("fileableParts("))
    }

    func testProposalDisplayAndDraftRetainOwnZoneAcrossAnAccountDateRollover() throws {
        var p = try detail().proposals[0]
        p.time = "23:30"
        p.tz = "America/New_York"
        // London would be on the following date if this New York wall clock were converted.
        let draft = draftFor(p, memberId: "m1", edit: nil)
        XCTAssertEqual(draft.scheduled_for, "2026-10-14")
        XCTAssertEqual(draft.scheduled_time, "23:30")
        XCTAssertEqual(proposalScheduleLabel(p, edit: nil, accountTz: "Europe/London"),
                       [fmtDate("2026-10-14"), fmtTime("23:30"), "New York time"].joined(separator: " · "))
        XCTAssertEqual(proposalScheduleLabel(p, edit: nil, accountTz: p.tz),
                       [fmtDate("2026-10-14"), fmtTime("23:30")].joined(separator: " · "))
        let edited = EventCreate(member_id: "m1", scheduled_for: "2026-10-15",
                                 scheduled_time: "23:45", title: "Edited")
        let reopened = draftFor(p, memberId: "m2", edit: edited)
        XCTAssertEqual(reopened.scheduled_for, "2026-10-15")
        XCTAssertEqual(reopened.scheduled_time, "23:45")
        XCTAssertEqual(proposalScheduleLabel(p, edit: reopened, accountTz: "Europe/London"),
                       [fmtDate("2026-10-15"), fmtTime("23:45"), "New York time"].joined(separator: " · "))
        var d = try detail()
        d.proposals = [p]
        let request = buildFileRequest(d, memberId: "m2", edits: [p.proposal_id: reopened])
        XCTAssertEqual(request.appointments[0].date, "2026-10-15")
        XCTAssertEqual(request.appointments[0].time, "23:45")
        let cleared = EventCreate(member_id: "m2", scheduled_for: p.date, title: "Edited")
        XCTAssertEqual(proposalScheduleLabel(p, edit: cleared, accountTz: "Europe/London"),
                       [fmtDate(p.date), "New York time"].joined(separator: " · "))
    }

    func testProposalZoneNoteReachesTheDraftTimeFieldAndPrivateToggleIsLocked() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let screen = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/InboxScreen.swift"), encoding: .utf8)
        XCTAssertTrue(screen.contains("proposalScheduleLabel(p, edit: edit, accountTz: displayZone().identifier)"))
        XCTAssertTrue(screen.contains("draftTimeZoneNote: proposalZoneNote(p.tz, displayZone().identifier)"))
        XCTAssertTrue(screen.contains("checked: keepPrivate || d.is_private, enabled: !d.is_private"))
        let form = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/WriteDialogs.swift"), encoding: .utf8)
        let afterTime = form.components(separatedBy: "TimeField(\"Time (optional)\"").last?
            .components(separatedBy: "Field(\"Location (optional)\"").first ?? ""
        XCTAssertTrue(afterTime.contains("proposalZoneNote(existing?.timezone, displayZone().identifier) : draftTimeZoneNote {"))
        XCTAssertTrue(afterTime.contains("MutedText(zoneNote)"))
        XCTAssertTrue(screen.contains("let attachments = fileableParts(d.parts, isPrivate: d.is_private)"))
        XCTAssertTrue(screen.contains("for p in fileableParts(d.parts, isPrivate: d.is_private)"))
    }

    func testNothingSelectedCannotBeFiledButAppointmentsAloneCan() throws {
        let d = try detail()
        XCTAssertFalse(canFile(buildFileRequest(d, memberId: "m1", keepEmail: false,
                                               included: ["1": false], actions: ["p1": "skip"])))
        XCTAssertTrue(canFile(buildFileRequest(d, memberId: "m1", keepEmail: false,
                                              included: ["1": false])))
        XCTAssertTrue(canFile(buildFileRequest(d, memberId: "m1", keepEmail: false,
                                              actions: ["p1": "skip"])))
        XCTAssertTrue(canFile(buildFileRequest(d, memberId: "m1", included: ["1": false],
                                              actions: ["p1": "skip"])))
    }

    func testClearedDraftFieldsStayNilWhenReopenedAndEncodeAsNull() throws {
        let d = try detail()
        let edit = EventCreate(member_id: "m1", scheduled_for: "2026-10-15", title: "Edited")
        let reopened = draftFor(d.proposals[0], memberId: "m2", edit: edit)
        XCTAssertEqual(reopened.member_id, "m2")
        XCTAssertNil(reopened.scheduled_time)
        XCTAssertNil(reopened.location)
        let request = buildFileRequest(d, memberId: "m2", edits: ["p1": reopened])
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        let appointments = try XCTUnwrap(json["appointments"] as? [[String: Any]])
        XCTAssertTrue(appointments[0]["time"] is NSNull)
        XCTAssertTrue(appointments[0]["location"] is NSNull)
        XCTAssertEqual(appointments[0]["date"] as? String, "2026-10-15")
        let unedited = buildFileRequest(d, memberId: "m2")
        XCTAssertTrue(unedited.appointments[0].clear.isEmpty)
    }

    func testPrivateMailCannotBeMadePublicAndOnlyMatchedActionsTargetAnEvent() throws {
        var d = try detail()
        d.proposals[0].kind = "reschedule"
        d.proposals[0].match_event_id = "event-1"
        // Only an update or a cancel targets the matched event. (On a #private item every proposal
        // is skipped instead — testPrivateProposalsSkipAndRestore… pins that.)
        let update = buildFileRequest(d, memberId: "m1")
        XCTAssertEqual(update.appointments[0].action, "update")
        XCTAssertEqual(update.appointments[0].event_id, "event-1")
        let add = buildFileRequest(d, memberId: "m1", actions: ["p1": "add"])
        XCTAssertNil(add.appointments[0].event_id)
        let cancel = buildFileRequest(d, memberId: "m1", actions: ["p1": "cancel"])
        XCTAssertEqual(cancel.appointments[0].event_id, "event-1")
        d.proposals[0].kind = "cancel_series"
        let series = buildFileRequest(d, memberId: "m1")
        XCTAssertEqual(series.appointments[0].action, "cancel_series")
        XCTAssertEqual(series.appointments[0].event_id, "event-1")
        // Read again without a match: the choice is no longer offered.
        d.proposals[0].match_event_id = nil
        let gone = buildFileRequest(d, memberId: "m1", actions: ["p1": "cancel_series"])
        XCTAssertEqual(gone.appointments[0].action, "skip")
        // A #private item stays private, whatever the toggle says.
        d.is_private = true
        XCTAssertEqual(buildFileRequest(d, memberId: "m1").private, true)
        XCTAssertEqual(buildFileRequest(d, memberId: "m1", keepPrivate: false).private, true)
    }

    func testFileToDefaultsToTheCallersRosterPersonAndNeverTheFirstPerson() throws {
        let roster = try decode([MemberDto].self, """
        [{"id":"other","family_id":"f1","display_name":"Other","is_self":true,"user_id":"u2","journal_visibility":"private"},
         {"id":"own","family_id":"f1","display_name":"Own","user_id":"u1","journal_visibility":"private"}]
        """)
        XCTAssertEqual(defaultFileMemberId(suggested: nil, members: roster, userId: "u1"), "own")
        XCTAssertEqual(defaultFileMemberId(suggested: "other", members: roster, userId: "u1"), "other")
        XCTAssertEqual(defaultFileMemberId(suggested: "missing", members: roster, userId: "u3"), "")
    }

    func testOnlyTyped404IsMissingAndLostWritesAreUnconfirmed() {
        XCTAssertTrue(isInboxItemMissing(ApiError.http(status: 404, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertFalse(isInboxItemMissing(URLError(.notConnectedToInternet)))
        XCTAssertFalse(isInboxItemMissing(ApiError.http(status: 503, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)))
        XCTAssertEqual(inboxWriteFailureMessage(URLError(.timedOut)), UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(inboxWriteFailureMessage(URLError(.networkConnectionLost)), UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(inboxWriteFailureMessage(ApiError.http(status: 503, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)), UNCONFIRMED_WRITE_MESSAGE)
        XCTAssertEqual(inboxWriteFailureMessage(ApiError.http(status: 422,
            body: "{\"detail\":\"password_incorrect\"}", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)),
            "Incorrect password — please try again.")
    }

    func testDefaultPrivateFamilyFilesPrivatelyUntilAnExplicitChoice() throws {
        let d = try detail()
        let request = buildFileRequest(d, memberId: "m1", defaultPrivate: true)
        XCTAssertEqual(request.private, true)
        let json = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
        XCTAssertEqual(json["private"] as? Bool, true)
        XCTAssertEqual(buildFileRequest(d, memberId: "m1", keepPrivate: false, defaultPrivate: true).private, false)
        XCTAssertEqual(buildFileRequest(d, memberId: "m1", keepPrivate: true, defaultPrivate: false).private, true)
        // An "off" nobody chose is left to the server.
        let unchosen = buildFileRequest(d, memberId: "m1", defaultPrivate: false)
        let sent = try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(unchosen)) as? [String: Any])
        XCTAssertNil(sent["private"])
        var locked = d
        locked.is_private = true
        XCTAssertEqual(buildFileRequest(locked, memberId: "m1", keepPrivate: false, defaultPrivate: false).private, true)
    }

    func testFilingWaitsForPrivacyPreferenceEvenWithAnExplicitChoice() throws {
        let request = buildFileRequest(try detail(), memberId: "m1", keepPrivate: false)
        XCTAssertFalse(canFile(request, defaultPrivate: nil))
        XCTAssertTrue(canFile(request, defaultPrivate: true))
        XCTAssertTrue(canFile(request, defaultPrivate: false))
    }

    func testResponseMimeCannotBePromotedByDeclaredTypeOrFilename() throws {
        var p = try detail().parts[0]
        p.content_type = "text/html"
        for filename in ["fixture.html", "fixture.txt", "fixture.pdf", "fixture.dcm", "fixture.dicom", "fixture.cdax", "fixture.eml", "fixture.xml"] {
            p.filename = filename
            XCTAssertNil(inboxPreviewDocument(p, itemId: "item-1", contentType: "application/octet-stream"))
            XCTAssertNil(inboxPreviewDocument(p, itemId: "item-1", contentType: nil))
        }
        p.filename = "fixture.dcm"
        // The canonical preview must not take its DICOM filename branch for a PDF response.
        XCTAssertNil(inboxPreviewDocument(p, itemId: "item-1", contentType: "application/pdf"))
        p.filename = "fixture.pdf"
        let pdf = try XCTUnwrap(inboxPreviewDocument(p, itemId: "item-1", contentType: "application/pdf; charset=utf-8"))
        XCTAssertEqual(pdf.content_type, "application/pdf")
        XCTAssertEqual(pdf.filename, "fixture.pdf")
        // The Inbox's own policy approved it (DocumentPreviewCard `inboundApproved`); the placeholder
        // never carries an invented scan verdict.
        XCTAssertNil(pdf.scan_status)
        XCTAssertFalse(pdf.isDicom())
        XCTAssertFalse(pdf.isCda())
        XCTAssertFalse(pdf.isEmail())
        p.filename = "fixture.txt"
        XCTAssertEqual(inboxPreviewDocument(p, itemId: "item-1", contentType: "text/plain")?.content_type, "text/plain")
    }

    func testInboxPreviewCarriesTheGenerationCapturedBeforeDownload() throws {
        var part = try detail().parts[0]
        part.filename = "fixture.bin"
        let generation = LocalPHI.documentsGeneration
        let download = ApiService.InboxPartDownload(bytes: Data("fixture".utf8), contentType: "application/octet-stream")
        LocalPHI.clearAll()
        var observed: UInt64?
        _ = prepareInboxPartPreview(part, itemId: "item-1", download: download, generation: generation,
                                    cache: { _, _, passed in observed = passed; throw CancellationError() })
        XCTAssertEqual(observed, generation)
        XCTAssertNotEqual(observed, LocalPHI.documentsGeneration)
    }

    func testUnsupportedPartCacheWriteFailureOffersThePreviewErrorAndCanRetry() throws {
        var part = try detail().parts[0]
        part.filename = "fixture.txt"
        part.content_type = "text/html"
        let download = ApiService.InboxPartDownload(bytes: Data("fixture bytes".utf8), contentType: "application/octet-stream")
        for code in [CocoaError.Code.fileWriteNoPermission, .fileWriteFileExists] {
            let failed = prepareInboxPartPreview(part, itemId: "item-1", download: download, cache: { _, _, _ in
                throw CocoaError(code)
            })
            guard case .failed(let message) = failed else {
                return XCTFail("A failed cache write must expose a retryable preview error, never an unsupported dead end")
            }
            XCTAssertEqual(message, "Couldn't load a preview — retry or open the file below.")
        }
        // Retry exercises the same preparation path with a successful cache write.
        let expected = try DecryptedFile(name: "fixture.txt", bytes: Data(), generation: LocalPHI.documentsGeneration)
        let retried = prepareInboxPartPreview(part, itemId: "item-1", download: download, cache: { doc, bytes, _ in
            XCTAssertEqual(doc.filename, "fixture.txt")
            XCTAssertEqual(bytes, Data("fixture bytes".utf8))
            return expected
        })
        guard case .share(let file) = retried else { return XCTFail("A successful retry must restore download/share") }
        XCTAssertTrue(file === expected)
    }

    // A shared original is named by an opaque UUID and the classifier's suffix, never by
    // its uploaded name (FileSavePathsTests pins the same rule for documents).
    func testUnsupportedPartSharesUnderAnOpaqueSafeName() throws {
        var part = try detail().parts[0]
        part.filename = "fixture report.txt"
        part.content_type = "text/html"
        let download = ApiService.InboxPartDownload(bytes: Data("fixture bytes".utf8), contentType: "application/octet-stream")
        let prepared = prepareInboxPartPreview(part, itemId: "item-1", download: download)
        guard case .share(let file) = prepared else { return XCTFail("A downgraded part must use the download/share fallback") }
        XCTAssertEqual(file.url.pathExtension, "bin")
        XCTAssertNotNil(UUID(uuidString: file.url.deletingPathExtension().lastPathComponent))
        XCTAssertEqual(try Data(contentsOf: file.url), Data("fixture bytes".utf8))
    }

    /// Closing the preview, leaving the page and "Retry preview" all put `previewLoad` back to loading.
    func testTheOriginalGoesWhenItsInboxPreviewCloses() throws {
        var part = try detail().parts[0]
        part.filename = "fixture.bin"
        let download = ApiService.InboxPartDownload(bytes: Data("fixture".utf8), contentType: "application/octet-stream")
        var state = InboxItemState()
        state.previewLoad = prepareInboxPartPreview(part, itemId: "item-1", download: download)
        func original() -> URL? {
            guard case .share(let file) = state.previewLoad else { return nil }
            return file.url
        }
        let url = try XCTUnwrap(original())
        XCTAssertTrue(FileManager.default.fileExists(atPath: url.path))
        state.previewLoad = .loading
        XCTAssertFalse(FileManager.default.fileExists(atPath: url.path))
    }

    func testCanonicalDicomFallbackCachesUnderTheOpaqueSafeName() throws {
        var part = try detail().parts[0]
        part.filename = "fixture scan.dcm"
        part.content_type = "text/html"
        let download = ApiService.InboxPartDownload(bytes: Data("fixture bytes".utf8), contentType: "application/dicom")
        let prepared = prepareInboxPartPreview(part, itemId: "item-1", download: download, cache: { _, _, _ in
            XCTFail("Inline preparation must let the canonical renderer own decoding and its fallback")
            throw CocoaError(.fileWriteNoPermission)
        })
        guard case .inline(let doc, let bytes) = prepared else { return XCTFail("Validated DICOM must use the canonical renderer") }
        XCTAssertEqual(doc.content_type, "application/dicom")
        XCTAssertEqual(doc.filename, "fixture scan.dcm")
        XCTAssertTrue(doc.isDicom())
        // DocumentPreviewCard's allowDicom=false branch calls this same cache writer with doc.
        let file = try writeDocumentToCache(doc: doc, bytes: bytes)
        // These bytes are not a DICOM signature, so the cache copy is an opaque `.bin`.
        XCTAssertEqual(file.url.lastPathComponent, "\(doc.id).bin")
        XCTAssertEqual(try Data(contentsOf: file.url), Data("fixture bytes".utf8))
    }

    func testMismatchedFilenameDownloadsWithoutChangingTheValidatedRendererType() throws {
        var part = try detail().parts[0]
        let download = ApiService.InboxPartDownload(bytes: Data("fixture bytes".utf8), contentType: "application/pdf")
        for filename in ["fixture.dcm", "fixture.dicom", "fixture.cdax", "fixture.eml", "fixture.txt"] {
            part.filename = filename
            let expected = try DecryptedFile(name: filename, bytes: Data(), generation: LocalPHI.documentsGeneration)
            let prepared = prepareInboxPartPreview(part, itemId: "item-1", download: download, cache: { doc, _, _ in
                XCTAssertEqual(doc.filename, filename)
                XCTAssertEqual(doc.content_type, "application/pdf")
                return expected
            })
            guard case .share(let file) = prepared else { return XCTFail("A filename must never redirect PDF bytes into another parser") }
            XCTAssertTrue(file === expected)
        }
    }

    func testConfirmedAbsenceRetiresEverySheetAndChoiceAndCancelsPreview() async throws {
        var state = InboxItemState()
        state.seededFor = "item-1|ready"
        state.memberId = "m1"
        state.memberTouched = true
        state.keepEmail = false
        state.privateChoice = true
        state.included = ["1": false]
        state.partTypes = ["1": "lab_report"]
        state.actions = ["p1": "skip"]
        state.edits = ["p1": EventCreate(member_id: "m1", scheduled_for: "2026-10-15", title: "Fixture")]
        state.passwords = ["1": "fake-password"]
        state.editing = try detail().proposals[0]
        state.previewPart = try detail().parts[0]
        state.confirmDiscard = true
        state.records = [claimDraft()]
        state.recordSheet = .picker(.claim)
        let cancelled = expectation(description: "the pending preview read was cancelled")
        state.previewTask = Task {
            do { try await Task.sleep(nanoseconds: 60_000_000_000) }
            catch { cancelled.fulfill() }
        }
        await Task.yield()
        let preview = try XCTUnwrap(state.previewTask)
        XCTAssertTrue(state.retire(ifMissing: ApiError.http(status: 404, body: "", contentType: "application/json", requestId: nil, retryAfterSeconds: nil)))
        XCTAssertTrue(preview.isCancelled)
        XCTAssertNil(state.previewTask)
        XCTAssertNil(state.previewPart)
        XCTAssertNil(state.editing)
        XCTAssertFalse(state.confirmDiscard)
        XCTAssertNil(state.seededFor)
        XCTAssertEqual(state.memberId, "")
        XCTAssertFalse(state.memberTouched)
        XCTAssertTrue(state.keepEmail)
        XCTAssertNil(state.privateChoice)
        XCTAssertTrue(state.included.isEmpty)
        XCTAssertTrue(state.partTypes.isEmpty)
        XCTAssertTrue(state.actions.isEmpty)
        XCTAssertTrue(state.edits.isEmpty)
        XCTAssertTrue(state.passwords.isEmpty)
        XCTAssertTrue(state.records.isEmpty, "a gone item drops its record drafts")
        XCTAssertNil(state.recordSheet)
        await fulfillment(of: [cancelled], timeout: 30)
    }

    func testRetryableOutagesKeepSheetsPasswordsAndFilingChoices() throws {
        var state = InboxItemState()
        state.editing = try detail().proposals[0]
        state.previewPart = try detail().parts[0]
        state.confirmDiscard = true
        state.keepEmail = false
        state.privateChoice = false
        state.passwords = ["1": "fake-password"]
        state.actions = ["p1": "skip"]
        state.records = [claimDraft()]
        state.recordSheet = .picker(.expense)
        let pending = Task { _ = try? await Task.sleep(nanoseconds: 60_000_000_000) }
        defer { pending.cancel() }
        state.previewTask = pending
        let failures: [Error] = [URLError(.notConnectedToInternet), ApiError.http(status: 503, body: "", contentType: nil, requestId: nil, retryAfterSeconds: nil)]
        for failure in failures {
            XCTAssertFalse(state.retire(ifMissing: failure))
            XCTAssertNotNil(state.editing)
            XCTAssertNotNil(state.previewPart)
            XCTAssertTrue(state.confirmDiscard)
            XCTAssertFalse(state.keepEmail)
            XCTAssertEqual(state.privateChoice, false)
            XCTAssertEqual(state.passwords["1"], "fake-password")
            XCTAssertEqual(state.actions["p1"], "skip")
            XCTAssertEqual(state.records, [claimDraft()])
            XCTAssertNotNil(state.recordSheet)
            XCTAssertNotNil(state.previewTask)
            XCTAssertFalse(pending.isCancelled)
        }
    }

    // --- "Add to your records": the request the drafts make. Twins: web inbox.test.ts
    // buildFileRequest/nothingToFile ↔ Android InboxFilingTest.kt buildFileRequest/canFile.

    private let fixtureClaim = InsuranceClaimCreate(provider: "Fixture clinic", status: "submitted", billed_amount: 240)
    private let fixtureExpense = MedicalExpenseCreate(expense_date: "2026-10-01", category: "prescription", amount: 12.5,
                                                      paid_to: "Fixture pharmacy")
    private let fixtureMedication = SupplementCreate(member_id: "m1", kind: "medication", name: "Fixture medication",
                                                     dose: 500, dose_unit: "mg")
    private let fixtureAppointment = InboxFileNewAppointment(date: "2026-10-20", time: "09:30", title: "Fixture visit")
    private let claimOut = InsuranceClaimOut(id: "c1", member_id: "m1", provider: "Fixture clinic", status: "submitted",
                                             billed_amount: 240)
    private let expenseOut = MedicalExpenseOut(id: "x1", expense_date: "2026-09-01", category: "copay", amount: 20,
                                               reimbursable: false, reimbursed_amount: nil, policy_id: nil)

    private func medicationOut() -> SupplementOut {
        var s = SupplementOut(id: "s1", member_id: "m1", name: "Fixture medication")
        s.kind = "medication"
        s.dose = 500
        s.dose_unit = "mg"
        return s
    }

    private func claimDraft(file: String? = nil) -> RecordDraft {
        .newClaim(key: "k-claim", body: fixtureClaim, file: file)
    }

    private func everyKindOfDraft() -> [RecordDraft] {
        [
            .newAppointment(key: "a", body: fixtureAppointment),
            claimDraft(),
            .claimUpdate(key: "c", target: claimOut, changes: ["status": .string("paid")]),
            .newExpense(key: "d", body: fixtureExpense),
            .expenseUpdate(key: "e", target: expenseOut, changes: ["amount": .number(25)]),
            .newMedication(key: "f", body: fixtureMedication),
            .medicationChange(key: "g", target: medicationOut(), changes: ["dose": .number(1000)]),
        ]
    }

    private func wire(_ request: InboxFileRequest) throws -> [String: Any] {
        try XCTUnwrap(JSONSerialization.jsonObject(with: JSONEncoder().encode(request)) as? [String: Any])
    }

    func testAPrivateFilingSendsNoRecordsButKeepsTheDraftsForLater() throws {
        let d = try detail()
        let drafts = everyKindOfDraft()
        let json = try wire(buildFileRequest(d, memberId: "m1", keepPrivate: true, records: drafts))
        for list in ["new_appointments", "claims", "expenses", "medications"] {
            XCTAssertEqual((json[list] as? [Any])?.count, 0, "a private filing sends \(list) as []")
        }
        // The same drafts go out once private is switched off again.
        let open = buildFileRequest(d, memberId: "m1", keepPrivate: false, records: drafts)
        XCTAssertEqual(open.new_appointments, [fixtureAppointment])
        XCTAssertEqual(open.claims.count, 2)
        XCTAssertEqual(open.expenses.count, 2)
        XCTAssertEqual(open.medications.count, 2)
        // A #private item, or a family filing privately by default, sends none either.
        var locked = d
        locked.is_private = true
        XCTAssertTrue(buildFileRequest(locked, memberId: "m1", keepPrivate: false, records: drafts).claims.isEmpty)
        XCTAssertTrue(buildFileRequest(d, memberId: "m1", defaultPrivate: true, records: drafts).medications.isEmpty)
    }

    func testEachRecordGoesInItsOwnListAndAnUpdateNamesTheRecordItChanges() throws {
        let request = buildFileRequest(try detail(), memberId: "m1", records: everyKindOfDraft())
        XCTAssertEqual(request.new_appointments, [fixtureAppointment])
        XCTAssertEqual(request.claims.map(\.claim_id), [nil, "c1"])
        XCTAssertEqual(request.claims[0].create?.provider, "Fixture clinic")
        XCTAssertNil(request.claims[0].update)
        XCTAssertEqual(request.claims[1].update?["status"], .string("paid"))
        XCTAssertNil(request.claims[1].create)
        XCTAssertEqual(request.expenses.map(\.expense_id), [nil, "x1"])
        XCTAssertEqual(request.expenses[1].update?["amount"], .number(25))
        XCTAssertEqual(request.medications.map(\.supplement_id), [nil, "s1"])
        XCTAssertEqual(request.medications[1].update, ["dose": .number(1000)])
    }

    func testALinkedFileThatIsNoLongerFiledFallsBackAndNeverGoesStale() throws {
        let d = try detail() // part 1 is the one fileable attachment; part 2 is infected
        func claimFile(_ choice: String?, keepEmail: Bool = true, included: [String: Bool] = [:]) -> String? {
            buildFileRequest(d, memberId: "m1", keepEmail: keepEmail, included: included,
                             records: [claimDraft(file: choice)]).claims[0].file
        }
        XCTAssertEqual(claimFile("1"), "1")
        // Untick the attachment the claim links: it links the kept email instead…
        XCTAssertEqual(claimFile("1", included: ["1": false]), "email")
        // …and nothing once the email isn't kept either.
        XCTAssertNil(claimFile("1", keepEmail: false, included: ["1": false]))
        // The email, once it isn't kept, falls back to the attachment.
        XCTAssertEqual(claimFile("email", keepEmail: false), "1")
        // No choice yet takes the default; an explicit "No file" sends none; an unfiled part never goes.
        XCTAssertEqual(claimFile(nil), "1")
        XCTAssertNil(claimFile(NO_FILE))
        XCTAssertEqual(claimFile("2"), "1")
        let expense = RecordDraft.expenseUpdate(key: "e", target: expenseOut, changes: ["amount": .number(25)], file: "1")
        XCTAssertEqual(buildFileRequest(d, memberId: "m1", included: ["1": false], records: [expense]).expenses[0].file, "email")
    }

    func testAMedicationIsForTheCurrentFileToPerson() throws {
        // Drafted while "File to" was m1 (and as a supplement); "File to" then moved to m2.
        var body = fixtureMedication
        body.kind = "supplement"
        let request = buildFileRequest(try detail(), memberId: "m2", records: [.newMedication(key: "f", body: body)])
        XCTAssertEqual(request.medications[0].create?.member_id, "m2")
        XCTAssertEqual(request.medications[0].create?.kind, "medication")
        XCTAssertEqual(request.medications[0].create?.name, "Fixture medication")
        XCTAssertNil(request.medications[0].supplement_id)
        XCTAssertNil(request.medications[0].update)
    }

    func testRecordsAloneCanBeFiled() throws {
        let d = try detail()
        func request(_ records: [RecordDraft], keepPrivate: Bool? = nil) -> InboxFileRequest {
            buildFileRequest(d, memberId: "m1", keepEmail: false, keepPrivate: keepPrivate,
                             included: ["1": false], actions: ["p1": "skip"], records: records)
        }
        XCTAssertFalse(canFile(request([])))
        for draft in everyKindOfDraft() {
            XCTAssertTrue(canFile(request([draft])), "a \(draft.kind.rawValue)/\(draft.op.rawValue) alone is something to file")
        }
        // Filing still waits for the family's privacy preference, and a private filing drops the records.
        XCTAssertFalse(canFile(request([claimDraft()]), defaultPrivate: nil))
        XCTAssertFalse(canFile(request(everyKindOfDraft(), keepPrivate: true)))
    }

    func testClaimAndExpenseBodiesNeverNameAPersonOrADocument() throws {
        var claim = fixtureClaim
        claim.member_id = "m1"
        claim.document_id = "d0"
        var expense = fixtureExpense
        expense.member_id = "m1"
        expense.document_id = "d0"
        // An update's change set comes from the editor's body, which may name both: neither goes.
        var paid = claim
        paid.status = "paid"
        var more = expense
        more.amount = 25
        let json = try wire(buildFileRequest(try detail(), memberId: "m1", records: [
            .newClaim(key: "b", body: claim),
            .claimUpdate(key: "c", target: claimOut, changes: claimChanges(claimOut, paid), file: "email"),
            .newExpense(key: "d", body: expense),
            .expenseUpdate(key: "e", target: expenseOut, changes: expenseChanges(expenseOut, more), file: NO_FILE),
        ]))
        for list in ["claims", "expenses"] {
            let entries = try XCTUnwrap(json[list] as? [[String: Any]])
            XCTAssertEqual(entries.count, 2, list)
            for entry in entries {
                let body = try XCTUnwrap((entry["create"] ?? entry["update"]) as? [String: Any])
                // Omitted, not null: the server refuses an update carrying either key at all.
                XCTAssertFalse(body.keys.contains("member_id"), "\(list): the server sets the filing person")
                XCTAssertFalse(body.keys.contains("document_id"), "\(list): the link rides `file`, never document_id")
            }
        }
        let claims = try XCTUnwrap(json["claims"] as? [[String: Any]])
        XCTAssertFalse(claims[0].keys.contains("claim_id"))
        XCTAssertEqual(claims[1]["file"] as? String, "email")
        let expenses = try XCTUnwrap(json["expenses"] as? [[String: Any]])
        XCTAssertFalse(expenses[1].keys.contains("file"), "\"No file\" on an update keeps the record's current link")
    }

    func testAMedicationChangeKeepsItsClearsAndNothingElseGainsANull() throws {
        let change: [String: JSONValue] = ["name": .string("Fixture medication XR"), "dose": .number(1000), "brand": .null]
        let json = try wire(buildFileRequest(try detail(), memberId: "m1", records: [
            .medicationChange(key: "g", target: medicationOut(), changes: change),
            .newMedication(key: "f", body: fixtureMedication),
            .newClaim(key: "b", body: fixtureClaim, file: NO_FILE),
        ]))
        let medications = try XCTUnwrap(json["medications"] as? [[String: Any]])
        let update = try XCTUnwrap(medications[0]["update"] as? [String: Any])
        XCTAssertEqual(medications[0]["supplement_id"] as? String, "s1")
        XCTAssertTrue(update["brand"] is NSNull, "an emptied field still clears, as PATCH")
        XCTAssertEqual(update["dose"] as? Double, 1000)
        XCTAssertFalse(update.keys.contains("notes"))
        XCTAssertFalse(medications[1].keys.contains("supplement_id"))
        XCTAssertFalse(try XCTUnwrap(medications[1]["create"] as? [String: Any]).keys.contains("brand"))
        let claim = try XCTUnwrap((json["claims"] as? [[String: Any]])?.first)
        XCTAssertFalse(claim.keys.contains("claim_id"))
        XCTAssertFalse(claim.keys.contains("file"))
    }

    func testDraftFileChoiceIsReplacedOnlyOnClaimsAndExpenses() {
        let claim = claimDraft().withFile("1")
        XCTAssertEqual(claim.file, "1")
        XCTAssertEqual(claim.key, "k-claim")
        XCTAssertEqual(claim.withFile(NO_FILE).file, NO_FILE)
        let appointment = RecordDraft.newAppointment(key: "a", body: fixtureAppointment)
        XCTAssertEqual(appointment.withFile("1"), appointment)
        XCTAssertNil(appointment.file)
        XCTAssertEqual(everyKindOfDraft().map { "\($0.kind.rawValue)/\($0.op.rawValue)" }, [
            "appointment/create", "claim/create", "claim/update", "expense/create",
            "expense/update", "medication/create", "medication/update",
        ])
    }

    func testAnUpdateDraftReopensOnTheRecordWithTheSavedChangeLaidOverIt() {
        var target = claimOut
        target.notes = "Old note"
        target.policy_id = "p1"
        // A field the change leaves out keeps the record's value; a cleared one (null) empties.
        var expected = target
        expected.status = "paid"
        expected.notes = nil
        XCTAssertEqual(overlaid(target, ["status": .string("paid"), "notes": .null]), expected)
        var expense = expenseOut
        expense.policy_id = "p1"
        var changed = expense
        changed.expense_date = "2026-10-02"
        changed.amount = 25
        changed.paid_to = "Fixture pharmacy"
        changed.reimbursable = true
        XCTAssertEqual(overlaid(expense, ["expense_date": .string("2026-10-02"), "amount": .number(25),
                                          "paid_to": .string("Fixture pharmacy"), "reimbursable": .bool(true)]), changed)
        var med = medicationOut()
        med.brand = "Fixture brand"
        med.notes = "Fixture note"
        var reopened = med
        reopened.dose = 1000
        reopened.brand = nil
        XCTAssertEqual(overlaid(med, ["dose": .number(1000), "brand": .null]), reopened,
                       "a cleared field reopens empty; one left out keeps its value")
    }

    func testANewExpenseIsDatedOnTheEmailsDayInTheAccountZone() throws {
        let auckland = try XCTUnwrap(TimeZone(identifier: "Pacific/Auckland"))
        let newYork = try XCTUnwrap(TimeZone(identifier: "America/New_York"))
        XCTAssertEqual(inboxEmailDate(sentAt: "2026-10-01T23:30:00Z", receivedAt: "2026-10-03T09:00:00Z", zone: auckland), "2026-10-02")
        XCTAssertEqual(inboxEmailDate(sentAt: "2026-10-01T23:30:00Z", receivedAt: nil, zone: newYork), "2026-10-01")
        XCTAssertEqual(inboxEmailDate(sentAt: nil, receivedAt: "2026-10-03T09:00:00Z", zone: auckland), "2026-10-03")
        XCTAssertEqual(inboxEmailDate(sentAt: "not a date", receivedAt: "2026-10-03T09:00:00Z", zone: auckland), "2026-10-03")
        XCTAssertEqual(inboxEmailDate(sentAt: "2026-10-01T23:30:00", receivedAt: nil, zone: auckland), "2026-10-02") // zoneless = UTC
        XCTAssertNil(inboxEmailDate(sentAt: nil, receivedAt: nil, zone: auckland))
    }

    func testADraftCardSumsTheRecordUpAndAnUpdateLeadsWithTheRecordItChanges() {
        XCTAssertEqual(recordDraftSummary(.newAppointment(key: "a", body: fixtureAppointment)),
                       "\(fmtDate("2026-10-20")) · \(fmtTime("09:30")) · Fixture visit")
        XCTAssertEqual(recordDraftSummary(.newClaim(key: "b", body: fixtureClaim)),
                       "Fixture clinic · Submitted · \(formatMoney(240, nil))")
        XCTAssertEqual(recordDraftSummary(.newClaim(key: "b", body: InsuranceClaimCreate(provider: " ", status: "submitted"))),
                       "Submitted")
        XCTAssertEqual(recordDraftSummary(.newExpense(key: "d", body: fixtureExpense)),
                       "Fixture pharmacy · Prescription · \(formatMoney(12.5, nil))")
        XCTAssertEqual(recordDraftSummary(.newMedication(key: "f", body: fixtureMedication)), "Fixture medication · 500 mg")
        // An update: the record's own label, then only what changes.
        XCTAssertEqual(recordDraftSummary(.claimUpdate(key: "c", target: claimOut, changes: ["status": .string("paid")])),
                       "Fixture clinic · Paid")
        XCTAssertEqual(recordDraftSummary(.expenseUpdate(key: "e", target: expenseOut, changes: ["amount": .number(25)])),
                       "\(formatMoney(20, nil)) · \(formatMoney(25, nil))")
        XCTAssertEqual(recordDraftSummary(.medicationChange(key: "g", target: medicationOut(), changes: ["dose": .number(1000)])),
                       "Fixture medication · 1000 mg")
        XCTAssertEqual(recordDraftSummary(.medicationChange(key: "g", target: medicationOut(),
                                                            changes: ["notes": .string("With food")])),
                       "Fixture medication")
        var unnamed = claimOut
        unnamed.provider = nil
        XCTAssertEqual(recordDraftSummary(.claimUpdate(key: "c", target: unnamed, changes: ["status": .string("denied")])),
                       "Claim · Denied")
    }

    // --- Filing polish. Twins: Android InboxFilingTest.kt ↔ web
    // RecordDrafts.test.tsx.

    func testARenamedMedicationShowsItsNewNameAfterTheOldOneThenTheChangedDose() {
        XCTAssertEqual(recordDraftSummary(.medicationChange(key: "g", target: medicationOut(),
                                                            changes: ["name": .string("Fixture medication XR"), "dose": .number(1000)])),
                       "Fixture medication · Fixture medication XR · 1000 mg")
        XCTAssertEqual(recordDraftSummary(.medicationChange(key: "g", target: medicationOut(),
                                                            changes: ["name": .string("Fixture medication XR")])),
                       "Fixture medication · Fixture medication XR")
        // An unchanged name is not repeated.
        XCTAssertEqual(recordDraftSummary(.medicationChange(key: "g", target: medicationOut(),
                                                            changes: ["name": .string("Fixture medication"), "dose": .number(1000)])),
                       "Fixture medication · 1000 mg")
    }

    func testAnUpdateFitsThePersonItIsFiledToOnlyWhenItsRecordIsTheirsOrTheFamilys() {
        var familyClaim = claimOut
        familyClaim.member_id = nil
        var ownExpense = expenseOut
        ownExpense.member_id = "m1"
        let familyExpense = expenseOut // member_id nil: the whole family's
        // A new record is made for whoever "File to" names when it is filed.
        for draft in everyKindOfDraft() where draft.op == .create {
            XCTAssertTrue(draftFits(draft, "m2"), "\(draft.kind.rawValue) create")
        }
        let paid: [String: JSONValue] = ["status": .string("paid")]
        let amount: [String: JSONValue] = ["amount": .number(25)]
        let dose: [String: JSONValue] = ["dose": .number(1000)]
        XCTAssertTrue(draftFits(.claimUpdate(key: "c", target: claimOut, changes: paid), "m1"))
        XCTAssertFalse(draftFits(.claimUpdate(key: "c", target: claimOut, changes: paid), "m2"))
        XCTAssertTrue(draftFits(.claimUpdate(key: "c", target: familyClaim, changes: paid), "m2"))
        XCTAssertTrue(draftFits(.expenseUpdate(key: "e", target: ownExpense, changes: amount), "m1"))
        XCTAssertFalse(draftFits(.expenseUpdate(key: "e", target: ownExpense, changes: amount), "m2"))
        XCTAssertTrue(draftFits(.expenseUpdate(key: "e", target: familyExpense, changes: amount), "m2"))
        XCTAssertTrue(draftFits(.medicationChange(key: "g", target: medicationOut(), changes: dose), "m1"))
        XCTAssertFalse(draftFits(.medicationChange(key: "g", target: medicationOut(), changes: dose), "m2"))
    }

    func testNoNewFileOnAnUpdateOfALinkedRecordKeepsItAndSaysSo() throws {
        var linkedClaim = claimOut
        linkedClaim.document_id = "doc-1"
        var linkedExpense = expenseOut
        linkedExpense.document_id = "doc-2"
        var blankLink = expenseOut
        blankLink.document_id = ""
        var claimWithDocument = fixtureClaim
        claimWithDocument.document_id = "doc-1"
        func label(_ d: RecordDraft) -> String { noFileLabel(d.op == .update, d.hasCurrentFile) }
        let paid: [String: JSONValue] = ["status": .string("paid")]
        let amount: [String: JSONValue] = ["amount": .number(25)]
        XCTAssertEqual(label(.claimUpdate(key: "c", target: linkedClaim, changes: paid)), "Keep current file")
        XCTAssertEqual(label(.expenseUpdate(key: "e", target: linkedExpense, changes: amount)), "Keep current file")
        XCTAssertEqual(label(.claimUpdate(key: "c", target: claimOut, changes: paid)), "No file")
        XCTAssertEqual(label(.expenseUpdate(key: "e", target: blankLink, changes: amount)), "No file")
        XCTAssertEqual(label(.newClaim(key: "b", body: claimWithDocument)), "No file")
        XCTAssertEqual(label(.newExpense(key: "d", body: fixtureExpense)), "No file")
        // And "no new file" on an update is left off the wire: the server keeps the link.
        let json = try wire(buildFileRequest(try detail(), memberId: "m1", records: [
            .claimUpdate(key: "c", target: linkedClaim, changes: paid, file: NO_FILE),
        ]))
        let claim = try XCTUnwrap((json["claims"] as? [[String: Any]])?.first)
        XCTAssertFalse(claim.keys.contains("file"))
    }

    func testPickerRowsReadAsTheirOwnPagesRows() {
        var claim = claimOut
        claim.service_date = "2026-09-30"
        claim.claim_number = "CLM-7"
        let full = claimPickRow(claim)
        XCTAssertEqual(full.title, "Fixture clinic")
        XCTAssertEqual(full.subtitle, ["Submitted", fmtDate("2026-09-30"), "#CLM-7", "Billed \(formatMoney(240, nil))"]
            .joined(separator: " · "))
        // An emptied number or date is skipped — never a bare "#".
        var emptied = claim
        emptied.service_date = " "
        emptied.claim_number = ""
        emptied.provider = ""
        let bare = claimPickRow(emptied)
        XCTAssertEqual(bare.title, "Claim")
        XCTAssertEqual(bare.subtitle, "Submitted · Billed \(formatMoney(240, nil))")
        var expense = expenseOut
        expense.paid_to = "Fixture pharmacy"
        let row = expensePickRow(expense)
        XCTAssertEqual(row.title, formatMoney(20, nil))
        XCTAssertEqual(row.subtitle, "Copay · \(fmtDate("2026-09-01")) · Fixture pharmacy")
    }

    func testTheRecordAndProposalEditorsCloseOnceTheFilingIsPrivate() throws {
        var state = InboxItemState()
        state.recordSheet = .picker(.claim)
        state.editing = try detail().proposals[0]
        state.records = [claimDraft()]
        state.closeEditorsIfPrivate(false)
        XCTAssertNotNil(state.recordSheet)
        XCTAssertNotNil(state.editing)
        // However it became private — the toggle, the family's default arriving, the item itself.
        state.closeEditorsIfPrivate(true)
        XCTAssertNil(state.recordSheet)
        XCTAssertNil(state.editing)
        XCTAssertEqual(state.records, [claimDraft()], "the drafts wait for private to go off")
    }

    func testAnInsuranceEditorsListsAreKnownOnceEveryReadItNeedsHasLanded() {
        let policy = InsurancePolicyOut(id: "p1", insurer: "Fixture Health")
        let policies: LoadState<[InsurancePolicyOut]> = .loaded([policy])
        // A claim editor needs the policies alone; an expense editor the claims too.
        XCTAssertEqual(insuranceChoiceLists(policies, nil).value, InsuranceChoiceLists(policies: [policy], claims: []))
        XCTAssertNil(insuranceChoiceLists(policies, .loading).value)
        XCTAssertEqual(insuranceChoiceLists(policies, .loaded([claimOut])).value,
                       InsuranceChoiceLists(policies: [policy], claims: [claimOut]))
        // A failure outranks a read still pending: the answer is not coming (Android zipKnown).
        XCTAssertEqual(insuranceChoiceLists(.loading, .failed("fixture outage")).error, "fixture outage")
        XCTAssertEqual(insuranceChoiceLists(.failed("fixture outage"), .loading).error, "fixture outage")
        XCTAssertTrue(insuranceChoiceLists(.loading, nil).isLoading)
    }

    func testDeviceZoneIsEffectiveForProposalCardAndDraftNote() throws {
        let previous = DateFormatPrefs.timeZone
        defer { DateFormatPrefs.timeZone = previous }
        DateFormatPrefs.timeZone = nil
        var p = try detail().proposals[0]
        p.tz = displayZone().identifier == "America/New_York" ? "Europe/London" : "America/New_York"
        XCTAssertNotNil(proposalZoneNote(p.tz, displayZone().identifier))
        XCTAssertTrue(proposalScheduleLabel(p, edit: nil, accountTz: displayZone().identifier).contains(" time"))
        DateFormatPrefs.timeZone = p.tz
        XCTAssertNil(proposalZoneNote(p.tz, displayZone().identifier))
        XCTAssertFalse(proposalScheduleLabel(p, edit: nil, accountTz: displayZone().identifier).contains(" time"))
    }

    // --- Regressions. Twins: Android InboxFilingTest.kt +
    // InsuranceDraftEditorsTest.kt + RegimenDraftEditorsTest.kt ↔ web RecordDrafts.test.tsx.

    /// A claim with every field the claim editor manages set — and the ones it doesn't.
    private let fullClaim = InsuranceClaimOut(
        id: "c1", member_id: "m2", policy_id: "p1", provider: "St Mary's", status: "in_review",
        service_date: "2026-09-30", claim_number: "CLM-7", billed_amount: 820.5, allowed_amount: 700,
        insurer_paid: 560.25, patient_owes: 140, currency: "GBP", description: "Knee scan",
        notes: "Appeal by May", document_id: "doc-1", created_at: "2026-10-01T09:00:00Z"
    )

    private let fullExpense = MedicalExpenseOut(
        id: "e1", member_id: "m1", policy_id: "p1", claim_id: "c1", expense_date: "2026-08-01", category: "lab",
        amount: 35.25, currency: "GBP", paid_to: "Path lab", reimbursable: true, reimbursed_amount: 10,
        description: "Bloods", notes: "Fasting", document_id: "doc-2", created_at: "2026-08-02T09:00:00Z"
    )

    private let policies = [InsurancePolicyOut(id: "p1", insurer: "Fixture Health")]

    /// A medication with every field the edit form manages set: a timed twice-daily schedule in its
    /// own zone, nutrients, a seven-day course, a legacy time of day the doses now say themselves.
    private func fullMedication() -> SupplementOut {
        var s = SupplementOut(id: "s1", member_id: "m1", name: "Amoxicillin")
        s.kind = "medication"
        s.frequency = "twice_daily"
        s.is_course = true
        s.started_on = "2026-10-01"
        s.ended_on = "2026-10-07"
        s.brand = "Amoxil"
        s.dose = 500
        s.dose_unit = "mg"
        s.form = "capsule"
        s.timing = "morning"
        s.intake_timing = "with_food"
        s.route = "oral"
        s.prescriber = "Dr Shah"
        s.source_url = "https://example.org/amoxicillin"
        s.reminder_times = ["08:00", "20:00"]
        s.notes = "Finish the course"
        s.storage = "Keep cool"
        s.nutrients = ["iron_mg": 2.5]
        s.supplement_class = "other"
        s.code_system = "unii"
        s.unii_code = "804826J2HU"
        s.unii_display = "Amoxicillin"
        s.schedule = DoseScheduleDto(pattern: "daily", anchor_date: "2026-10-01",
                                     slots: [DoseSlotDto(time: "08:00"), DoseSlotDto(time: "20:00", label: "with_dinner")],
                                     remind: true, tz: "Europe/London")
        return s
    }

    func testAnUntouchedClaimUpdateChangesNothing() {
        let body = ClaimFields(existing: fullClaim, draft: nil).body(editing: true, draftMode: true, policies: policies)
        XCTAssertEqual(claimChanges(fullClaim, body), [:])
    }

    func testAnUntouchedExpenseUpdateChangesNothing() {
        let body = ExpenseFields(existing: fullExpense, draft: nil, defaultDate: "2026-10-16")
            .body(editing: true, draftMode: true, policies: policies, claims: [fullClaim])
        XCTAssertEqual(expenseChanges(fullExpense, body), [:])
    }

    func testAnUntouchedMedicationChangeChangesNothing() {
        let medication = fullMedication()
        let update = EditSupplementFields(medication, today()).update(medication, today())
        XCTAssertEqual(medicationChanges(medication, update), [:])
        // A row saved before dose schedules: no schedule (the editor derives one), no zone, and a
        // legacy time of day the editor moves onto its dose.
        var legacy = medication
        legacy.schedule = nil
        legacy.frequency = "daily"
        legacy.reminder_times = []
        legacy.is_course = false
        legacy.ended_on = nil
        let legacyUpdate = EditSupplementFields(legacy, today()).update(legacy, today())
        XCTAssertEqual(medicationChanges(legacy, legacyUpdate), [:])
    }

    /// Android keeps a keyboard's trailing space in the form and notes, and the edit form trims
    /// every text field it sends. Untouched, that is no change the person made.
    func testAnUntouchedMedicationStoredWithSpacesInItsTextChangesNothing() {
        var medication = fullMedication()
        medication.form = "tablet "
        medication.dose_unit = "mg "
        medication.notes = "x "
        XCTAssertEqual(medicationChanges(medication, EditSupplementFields(medication, today()).update(medication, today())), [:])
        // And every other text field the form trims.
        medication.name = " Amoxicillin "
        medication.brand = "Amoxil "
        medication.intake_timing = "with_food "
        medication.route = " oral"
        medication.prescriber = "Dr Shah "
        medication.source_url = "https://example.org/amoxicillin "
        medication.storage = "Keep cool\n"
        XCTAssertEqual(medicationChanges(medication, EditSupplementFields(medication, today()).update(medication, today())), [:])
        // And one that is only whitespace, which the form sends as nil (`blankToNil`), not as spaces.
        var blank = fullMedication()
        blank.form = "   "
        blank.dose_unit = "  "
        blank.intake_timing = " "
        blank.notes = "\n "
        XCTAssertEqual(medicationChanges(blank, EditSupplementFields(blank, today()).update(blank, today())), [:])
    }

    /// A medication from before dose schedules, once a day with no reminder and "bedtime" as its time
    /// of day. No dose says when, so the edit form opens "At bedtime" on dose 1 and sends no `timing`
    /// of its own. A changed schedule therefore also sends `timing` whenever it differs from the STORED
    /// one. Else dose 1 set to "No label" leaves "bedtime" stored: every summary says "At bedtime"
    /// again, and the card reopens with it back on dose 1. Twins: web RecordDrafts.test.tsx ("a time of
    /// day the dialog opens on dose 1") ↔ Android RegimenDraftEditorsTest, the same four cases.
    private func atBedtime() -> SupplementOut {
        var s = SupplementOut(id: "s2", member_id: "m1", name: "Metformin")
        s.kind = "medication"
        s.frequency = "daily"
        s.dose = 500
        s.dose_unit = "mg"
        s.timing = "bedtime"
        s.supplement_class = "other"
        return s
    }

    func testAnUntouchedMedicationWithItsTimeOfDayOnDoseOneChangesNothing() {
        let medication = atBedtime()
        let fields = EditSupplementFields(medication, today())
        XCTAssertEqual(fields.schedule.slots.first?.label, "bedtime")
        XCTAssertEqual(medicationChanges(medication, fields.update(medication, today())), [:])
    }

    /// A draft never carries supply, so an untouched change of a TRACKED medication is still {}
    /// ("Nothing to change"). The record as edited keeps its own `supply`; the draft's PATCH has no
    /// `supply` key (not even a null), so `changedFields` never reports one, and a dose change is
    /// exactly `{dose}`. Twin: Android RegimenDraftEditorsTest's supplementAsEdited-with-supply case.
    func testAnUntouchedTrackedMedicationChangesNothingAndItsDraftNeverCarriesSupply() {
        var medication = atBedtime()
        medication.supply = SupplyOut(unit: "tablet", per_dose: 1500, pack_size: 30, warn_days: 7, warn_left: 5,
                                      on_hand: 250000, status: "ok")
        var fields = EditSupplementFields(medication, today())
        let untouched = fields.update(medication, today())
        XCTAssertNil(untouched.supply)
        XCTAssertFalse(untouched.clear.contains("supply"))
        XCTAssertEqual(medicationChanges(medication, untouched), [:])
        fields.dose.amount = "1000"
        XCTAssertEqual(medicationChanges(medication, fields.update(medication, today())), ["dose": .number(1000)])
    }

    func testADoseChangeLeavesTheStoredTimeOfDayAlone() {
        let medication = atBedtime()
        var fields = EditSupplementFields(medication, today())
        fields.dose.amount = "1000"
        XCTAssertEqual(medicationChanges(medication, fields.update(medication, today())), ["dose": .number(1000)])
    }

    func testDoseOneSetToNoLabelClearsTheStoredTimeOfDayAndReopensWithNoLabel() {
        let medication = atBedtime()
        var fields = EditSupplementFields(medication, today())
        fields.schedule = setSlotLabel(fields.schedule, 0, nil)
        let cleared = medicationChanges(medication, fields.update(medication, today()))
        XCTAssertEqual(Set(cleared.keys), ["schedule", "timing"])
        XCTAssertEqual(cleared["timing"], .null, "the stored time of day is cleared")
        guard case let .object(schedule)? = cleared["schedule"], case let .array(slots)? = schedule["slots"],
              case let .object(doseOne)? = slots.first else { return XCTFail("no dose 1 in \(cleared)") }
        XCTAssertTrue(doseOne["label"] == nil || doseOne["label"] == .null, "dose 1 has no label: \(doseOne)")
        // Reopened on the change, as the Inbox lays it over the record: no label, and an untouched Save
        // is the same change, not "Nothing to change".
        let reopened = overlaid(medication, cleared)
        let again = EditSupplementFields(reopened, today())
        XCTAssertNil(again.schedule.slots.first?.label)
        XCTAssertEqual(medicationChanges(medication, again.update(reopened, today())), cleared)
    }

    func testAScheduleChangeSendsNoTimeOfDayWhenNoneIsStored() {
        var medication = atBedtime()
        medication.timing = nil
        var fields = EditSupplementFields(medication, today())
        XCTAssertNil(fields.schedule.slots.first?.label)
        fields.schedule = setSlotLabel(fields.schedule, 0, "with_breakfast")
        let sent = medicationChanges(medication, fields.update(medication, today()))
        XCTAssertEqual(Set(sent.keys), ["schedule"])
        guard case let .object(schedule)? = sent["schedule"], case let .array(slots)? = schedule["slots"],
              case let .object(doseOne)? = slots.first else { return XCTFail("no dose 1 in \(sent)") }
        XCTAssertEqual(doseOne["label"], .string("with_breakfast"))
    }

    func testAnUpdateSendsOnlyWhatChangedAndAClearedFieldGoesAsAnExplicitNull() throws {
        var claim = claimOut
        claim.policy_id = "p1"
        claim.currency = "USD"
        claim.notes = "Old note"
        // The claim editor's body after Paid was picked and Billed and Notes were emptied.
        let claimChange = claimChanges(claim, InsuranceClaimCreate(policy_id: "p1", provider: "Fixture clinic",
                                                                   status: "paid", currency: "USD", notes: ""))
        XCTAssertEqual(claimChange, ["status": .string("paid"), "billed_amount": .null, "notes": .null])
        var expense = expenseOut
        expense.paid_to = "Path lab"
        expense.notes = "Fasting"
        let expenseChange = expenseChanges(expense, MedicalExpenseCreate(expense_date: "2026-09-01", category: "copay",
                                                                         amount: 20, currency: "EUR", paid_to: "",
                                                                         reimbursable: false))
        XCTAssertEqual(expenseChange, ["currency": .string("EUR"), "paid_to": .null, "notes": .null])
        let json = try wire(buildFileRequest(try detail(), memberId: "m1", records: [
            .claimUpdate(key: "c", target: claim, changes: claimChange),
            .expenseUpdate(key: "e", target: expense, changes: expenseChange),
        ]))
        let claimUpdate = try XCTUnwrap((json["claims"] as? [[String: Any]])?.first?["update"] as? [String: Any])
        XCTAssertEqual(Set(claimUpdate.keys), ["status", "billed_amount", "notes"])
        XCTAssertTrue(claimUpdate["billed_amount"] is NSNull, "a cleared amount reaches the server as a null")
        let expenseUpdate = try XCTUnwrap((json["expenses"] as? [[String: Any]])?.first?["update"] as? [String: Any])
        XCTAssertEqual(Set(expenseUpdate.keys), ["currency", "paid_to", "notes"])
        XCTAssertTrue(expenseUpdate["paid_to"] is NSNull)
    }

    func testAnUpdateCardShowsACurrencyOnlyChangeAndItsMoneyWithItsCurrency() {
        var usd = claimOut
        usd.currency = "USD"
        XCTAssertEqual(recordDraftSummary(.claimUpdate(key: "c", target: usd, changes: ["currency": .string("EUR")])),
                       "Fixture clinic · \(formatMoney(240, "EUR"))")
        var expense = expenseOut
        expense.currency = "USD"
        XCTAssertEqual(recordDraftSummary(.expenseUpdate(key: "e", target: expense, changes: ["currency": .string("EUR")])),
                       "\(formatMoney(20, "USD")) · \(formatMoney(20, "EUR"))")
        // Nothing to show for an amount cleared; a changed one shows in the record's currency.
        XCTAssertEqual(recordDraftSummary(.claimUpdate(key: "c", target: usd, changes: ["billed_amount": .null])),
                       "Fixture clinic")
        XCTAssertEqual(recordDraftSummary(.claimUpdate(key: "c", target: usd,
                                                       changes: ["status": .string("paid"), "billed_amount": .number(300)])),
                       "Fixture clinic · Paid · \(formatMoney(300, "USD"))")
    }

    func testAnUpdateThatChangesNothingAndLinksNothingCannotBeFiled() {
        let claimUpdate = RecordDraft.claimUpdate(key: "c", target: claimOut, changes: [:])
        XCTAssertTrue(draftChangesNothing(claimUpdate, nil))
        XCTAssertFalse(draftChangesNothing(claimUpdate, "email"), "a new file is something to change")
        XCTAssertFalse(draftCanBeFiled(claimUpdate, "m1", nil))
        XCTAssertTrue(draftCanBeFiled(claimUpdate, "m1", "email"))
        let paid = RecordDraft.claimUpdate(key: "c", target: claimOut, changes: ["status": .string("paid")])
        XCTAssertTrue(draftCanBeFiled(paid, "m1", nil))
        XCTAssertFalse(draftCanBeFiled(paid, "m2", nil), "someone else's record")
        XCTAssertTrue(draftChangesNothing(.expenseUpdate(key: "e", target: expenseOut, changes: [:]), nil))
        // A medication links no file, so a file chosen elsewhere never counts for it.
        XCTAssertTrue(draftChangesNothing(.medicationChange(key: "g", target: medicationOut(), changes: [:]), "email"))
        XCTAssertTrue(draftCanBeFiled(.medicationChange(key: "g", target: medicationOut(), changes: ["dose": .number(2)]), "m1", nil))
        for create in everyKindOfDraft() where create.op == .create {
            XCTAssertFalse(draftChangesNothing(create, nil), "\(create.kind.rawValue) create")
            XCTAssertTrue(draftCanBeFiled(create, "m2", nil), "\(create.kind.rawValue) create")
        }
        // The file the request links for a draft: a claim's or expense's, never a medication's.
        XCTAssertEqual(linkedFileFor(claimDraft(), true, []), "email")
        XCTAssertNil(linkedFileFor(claimDraft(file: NO_FILE), true, []))
        XCTAssertNil(linkedFileFor(.medicationChange(key: "g", target: medicationOut(), changes: [:]), true, ["1"]))
    }

    func testTheMedicationPickerListsThePersonsMedicationsThatAreNotPrivate() {
        let mine = medicationOut()
        var privateMine = mine
        privateMine.id = "s2"
        privateMine.exclude_from_processing = true
        var stopped = mine
        stopped.id = "s3"
        stopped.active = false
        var theirsPrivate = privateMine
        theirsPrivate.id = "s4"
        theirsPrivate.member_id = "m2"
        let all = [mine, privateMine, stopped, theirsPrivate]
        XCTAssertEqual(pickableMedications(all, "m1"), [mine])
        XCTAssertTrue(privateMedicationsLeftOut(all, "m1"))
        // Someone else's private medication was never the person's to list.
        XCTAssertFalse(privateMedicationsLeftOut([mine, theirsPrivate], "m1"))
        // Every one private: an empty list, and the note says why.
        XCTAssertEqual(pickableMedications([privateMine], "m1"), [])
        XCTAssertTrue(privateMedicationsLeftOut([privateMine], "m1"))
    }

    /// The Insurance page's own edits wait behind the same gate, and send explicit nulls.
    func testAnInsurancePageEditWaitsForItsListsAndClearsAnEmptiedField() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let page = try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/InsuranceScreen.swift"), encoding: .utf8)
        XCTAssertTrue(page.contains("InsuranceListsGate(lists: insuranceChoiceLists(knownPolicies, nil), title: \"Edit claim\""))
        XCTAssertTrue(page.contains("InsuranceListsGate(lists: insuranceChoiceLists(knownPolicies, knownClaims), title: \"Edit expense\""))
        var fields = ClaimFields(existing: fullClaim, draft: nil)
        fields.billed = ""
        fields.policyId = ""
        fields.serviceDate = ""
        let claim = pageEditBody(claimUpdateBody(fields.body(editing: true, draftMode: false, policies: policies)),
                                 memberId: nil, notOffered: [])
        for key in ["billed_amount", "policy_id", "service_date", "member_id"] { XCTAssertEqual(claim[key], .null, key) }
        var paid = ExpenseFields(existing: fullExpense, draft: nil, defaultDate: "2026-10-16")
        paid.claimId = ""
        let expense = pageEditBody(expenseUpdateBody(paid.body(editing: true, draftMode: false, policies: policies, claims: [fullClaim])),
                                   memberId: "m1", notOffered: ["policy_id"])
        XCTAssertEqual(expense["policy_id"], .string("p1"), "a link that has a value is always sent")
        XCTAssertEqual(expense["claim_id"], .null)
        XCTAssertEqual(expense["member_id"], .string("m1"))
        // A link the list didn't hold is left out, never cleared unseen.
        XCTAssertNil(pageEditBody(["claim_id": .null], memberId: nil, notOffered: ["claim_id"])["claim_id"])
    }

    func testAPolicyOrClaimTheListsDoNotOfferIsSentAsNoneUntilTheyDo() {
        var stale = fullClaim
        stale.policy_id = "p-late"
        let claim = ClaimFields(existing: stale, draft: nil)
        let body = claim.body(editing: true, draftMode: true, policies: policies)
        XCTAssertNil(body.policy_id, "what the chips show is what Save sends")
        XCTAssertEqual(claimChanges(stale, body), ["policy_id": .null])
        var staleExpense = fullExpense
        staleExpense.policy_id = "p-late"
        staleExpense.claim_id = "c-late"
        var expense = ExpenseFields(existing: staleExpense, draft: nil, defaultDate: "2026-10-16")
        let expenseBody = expense.body(editing: true, draftMode: true, policies: policies, claims: [fullClaim])
        XCTAssertNil(expenseBody.policy_id)
        XCTAssertNil(expenseBody.claim_id)

        // The list grows while the editor is open: the untouched link comes back.
        var latePolicy = policies[0], lateClaim = fullClaim
        latePolicy.id = "p-late"
        lateClaim.id = "c-late"
        XCTAssertEqual(claimChanges(stale, claim.body(editing: true, draftMode: true, policies: policies + [latePolicy])), [:])
        XCTAssertEqual(expenseChanges(staleExpense, expense.body(editing: true, draftMode: true, policies: policies + [latePolicy],
                                                                 claims: [fullClaim, lateClaim])), [:])
        // A field the user changed keeps their choice.
        expense.policyId = "p1"
        expense.claimId = ""
        let changed = expense.body(editing: true, draftMode: true, policies: policies + [latePolicy], claims: [fullClaim, lateClaim])
        XCTAssertEqual(changed.policy_id, "p1")
        XCTAssertNil(changed.claim_id)
        XCTAssertEqual(offered("p1", ["p1"]), "p1")
        XCTAssertEqual(offered("p2", ["p1"]), "")
        XCTAssertEqual(offered(nil, ["p1"]), "")
    }

    func testANewExpenseIsDatedWhenItIsChosenNeverFromADetailStillLoading() {
        let newExpense = RecordMenuItem(kind: .expense, op: .create, label: "New expense")
        guard case .newExpense("k1", let emailDay) = RecordSheet.opening(newExpense, key: "k1", emailDate: "2026-10-02") else {
            return XCTFail("New expense opens the expense editor")
        }
        XCTAssertEqual(emailDay, "2026-10-02", "the email's day, taken when New expense was chosen")
        guard case .newExpense(_, let fallback) = RecordSheet.opening(newExpense, key: "k2", emailDate: nil) else {
            return XCTFail("New expense opens the expense editor")
        }
        XCTAssertEqual(fallback, today())
        // A reopened new expense keeps the day it was saved with.
        var saved = fixtureExpense
        saved.expense_date = "2026-09-30"
        guard case .newExpense("d", let reopened) = RecordSheet.editing(.newExpense(key: "d", body: saved)) else {
            return XCTFail("a new expense reopens its editor")
        }
        XCTAssertEqual(reopened, "2026-09-30")
        // The other menu items open what they did before.
        guard case .picker(.claim) = RecordSheet.opening(RecordMenuItem(kind: .claim, op: .update, label: ""), key: "k",
                                                         emailDate: "2026-10-02") else {
            return XCTFail("an update picks its record first")
        }
        guard case .newMedication("k") = RecordSheet.opening(RecordMenuItem(kind: .medication, op: .create, label: ""),
                                                             key: "k", emailDate: nil) else {
            return XCTFail("New medication opens its editor")
        }
    }
}

/// "Add to your records" in the Inbox item screen. XCTest cannot drive a
/// SwiftUI view without a third-party inspector (none allowed), so these read the screen source —
/// the house style for view wiring. The request the section builds is pinned behaviourally above.
/// Twins: web RecordDrafts.test.tsx / InboxPage.test.tsx ↔ Android InboxScreenTest.kt.
final class InboxRecordsSectionTests: XCTestCase {
    private func screen() throws -> String {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        return try String(contentsOf: root.appendingPathComponent("DossierMD/Screens/InboxScreen.swift"), encoding: .utf8)
    }

    private func slice(_ text: String, from start: String, to end: String) throws -> String {
        let lower = try XCTUnwrap(text.range(of: start), "missing \(start)")
        let upper = try XCTUnwrap(text.range(of: end, range: lower.upperBound ..< text.endIndex), "missing \(end)")
        return String(text[lower.lowerBound ..< upper.lowerBound])
    }

    private func section() throws -> String {
        try slice(screen(), from: "private func recordsSection(", to: "private func seedMember(")
    }

    func testTheSectionShowsOnlyWhatTheServerAdvertisesAndTheUserHasOn() throws {
        let text = try section()
        XCTAssertTrue(text.contains("recordMenuItems(d.can_add ?? [])"),
                      "an older server (no can_add) would drop the records and still say Filed")
        XCTAssertTrue(text.contains(#"session.flag($0 == .medication ? "medications" : "insurance")"#),
                      "the menu must follow the composed operator × hidden-features flag")
        XCTAssertTrue(text.contains("if editable && (!menu.isEmpty || !itemState.records.isEmpty) {"),
                      "no allowed item and no draft means no section; a draft never goes unseen (Android twin)")
        XCTAssertTrue(text.contains("if !menu.isEmpty {"), "the Add menu offers only the allowed items")
        let form = try slice(screen(), from: "private func filingForm(", to: "private func attachmentRow(")
        let appointments = try XCTUnwrap(form.range(of: "SectionCard(\"Appointments\")"))
        let records = try XCTUnwrap(form.range(of: "recordsSection(d, editable: editable, keepPrivate: keepPrivate,"))
        let toggles = try XCTUnwrap(form.range(of: "ToggleRow(label: \"Keep private\""))
        XCTAssertTrue(appointments.lowerBound < records.lowerBound && records.lowerBound < toggles.lowerBound,
                      "the section sits after Appointments and before Keep private")
    }

    func testTheNewControlsHaveTheirOwnAccessibleNames() throws {
        let text = try section()
        XCTAssertTrue(text.contains(".accessibilityLabel(RECORDS_HEADING)"), "the Add menu is named Add to your records")
        XCTAssertTrue(text.contains(".accessibilityLabel(draftEditLabel(title))"))
        XCTAssertTrue(text.contains(".accessibilityLabel(draftRemoveLabel(title))"))
        XCTAssertTrue(text.contains("label: LINKED_FILE_LABEL"))
        for bare in [#"Button("Edit")"#, #"Button("File")"#, #"Button("Skip")"#, #""Keep private""#, #"accessibilityLabel("Edit")"#] {
            XCTAssertFalse(text.contains(bare), "a bare \(bare) would collide with the filing form's own controls")
        }
    }

    func testWhilePrivateTheSectionSaysSoAndItsControlsAreDisabled() throws {
        let text = try section()
        XCTAssertTrue(text.contains("if keepPrivate { MutedText(PRIVATE_RECORDS_NOTE) }"))
        XCTAssertTrue(text.contains(".disabled(busy || keepPrivate)"),
                      "a private filing can't add or change records; the drafts stay")
        XCTAssertTrue(text.contains(".disabled(itemState.memberId.isEmpty)"),
                      "the Add menu waits for File to: the records and the pickers' lists are that person's")
        let toggle = try slice(screen(), from: #"ToggleRow(label: "Keep private""#, to: "MutedText(\"Never analysed")
        XCTAssertTrue(toggle.contains("itemState.recordSheet = nil"), "turning private on closes an open record editor")
    }

    func testListsAreReadOnlyOnceAPickerOrEditorIsOpen() throws {
        let content = try slice(screen(), from: "private struct InboxItemContent: View {", to: "private struct RecordPickerRow")
        for read in ["insuranceClaims(", "medicalExpenses(", "insurancePolicies(", ".supplements("] {
            XCTAssertFalse(content.contains(read), "the filing form must never wait for \(read)")
        }
        let picker = try slice(screen(), from: "private struct RecordPicker: View {", to: "private struct RecordListsGate")
        XCTAssertTrue(picker.contains(".loadTask(id:"), "the picker reads when it opens")
        XCTAssertTrue(picker.contains("retryRead {"), "a failed read retries through OfflineState")
        XCTAssertTrue(picker.contains(#"supplements(familyId, memberId: memberId, kind: "medication")"#))
        XCTAssertTrue(picker.contains("rows: pickableMedications(all, memberId).map"),
                      "only the person's active medications that aren't private can be changed")
        XCTAssertTrue(picker.contains("note: privateMedicationsLeftOut(all, memberId) ? PRIVATE_MEDICATIONS_NOTE : nil"),
                      "the picker says why a private medication isn't listed")
        XCTAssertTrue(picker.contains("if let note = list.note { MutedText(note) }"))
        XCTAssertTrue(picker.contains("updateTargetFits(kind, owner, memberId)"),
                      "claims and expenses: the person's own plus the family-wide ones")
    }

    // --- Filing polish, continued. Twins: Android InboxScreenTest.kt ↔ web
    // RecordDrafts.test.tsx / InboxItemView.test.tsx.

    func testAFailedPickerReadIsTheCanonicalSectionError() throws {
        let picker = try slice(screen(), from: "private struct RecordPicker: View {", to: "private struct RecordListsGate")
        XCTAssertTrue(picker.contains(#"subject: "\(pickerNoun(kind)) for \(personName)""#),
                      "the failure names what didn't load: claims for Alex")
        XCTAssertTrue(picker.contains("RecordReadDialog(title: pickerTitle(kind), state: rows,"))
        XCTAssertFalse(picker.contains("Couldn't load — pull again later."), "the old generic copy is gone")
        let dialog = try slice(screen(), from: "private struct RecordReadDialog<T, Known: View>: View {", to: "/// A saved draft's body")
        XCTAssertTrue(dialog.contains("ReadFactSection(state, subject: subject, onRetry: onRetry)"))
        XCTAssertTrue(dialog.contains(#"Button("Cancel", action: onDismiss)"#))
        XCTAssertTrue(dialog.contains(".navigationTitle(title)"))
    }

    func testAnInsuranceEditorWaitsForItsListsAndKeepsThemThroughAFailedReRead() throws {
        let gate = try slice(screen(), from: "private struct RecordListsGate<Content: View>: View {",
                             to: "private struct RecordReadDialog")
        XCTAssertTrue(gate.contains("InsuranceListsGate(lists: insuranceChoiceLists(policies, withClaims ? claims : nil)"))
        XCTAssertTrue(gate.contains("if let shown = lists.value ?? known {"),
                      "once known, a failed re-read must keep the open editor on the last known lists")
        XCTAssertTrue(gate.contains(".onChange(of: lists.value, initial: true) { _, now in if let now { known = now } }"))
        XCTAssertTrue(gate.contains(#"subject: withClaims ? "your insurance policies and claims" : "your insurance policies""#))
        XCTAssertTrue(gate.contains("RecordReadDialog(title: title, state: lists,"))
        let sheets = try slice(screen(), from: "private func recordSheetContent(", to: "private func seedMember(")
        XCTAssertFalse(sheets.contains("InsuranceChoices"), "the silent \"—\" choice reader is gone")
        for (kind, op, claims) in [(".claim", ".create", false), (".claim", ".update", false),
                                   (".expense", ".create", true), (".expense", ".update", true)] {
            let call = "RecordListsGate(repo: repo, familyId: fid, title: recordDraftTitle(\(kind), \(op))"
            XCTAssertTrue(sheets.contains(call + (claims ? ", withClaims: true," : ", onDismiss: close)")), call)
        }
    }

    func testAnUpdateForSomeoneElseSaysSoAndHoldsFileWhileNotPrivate() throws {
        let card = try slice(screen(), from: "private func recordCard(", to: "private func startRecord(")
        XCTAssertTrue(card.contains("if !draftFits(draft, itemState.memberId) { WriteErrorText(message: RECORD_OTHER_PERSON) }"),
                      "the card says its record is someone else's, in the canonical spoken error")
        let form = try slice(screen(), from: "private func filingForm(", to: "private func attachmentRow(")
        XCTAssertTrue(form.contains("|| !recordsFit(d))"), "File is held while an update doesn't fit")
        let fit = try slice(screen(), from: "private func recordsFit(", to: "@ViewBuilder")
        XCTAssertTrue(fit.contains("draftCanBeFiled($0, itemState.memberId,"),
                      "File is held while an update doesn't fit (draftCanBeFiled checks draftFits)")
        XCTAssertTrue(fit.contains("return keepsPrivate(d) || itemState.records.allSatisfy {"),
                      "a private filing sends no records, so it is never held up by one")
        let file = try slice(screen(), from: "private func file(_ d: InboxItemDetailOut) {", to: "private func accept(")
        XCTAssertTrue(file.contains("guard canFile(request, defaultPrivate: usage.value?.default_private), recordsFit(d) else { return }"))
    }

    func testNoNewFileOnAnUpdateOfALinkedRecordReadsKeepCurrentFile() throws {
        let card = try slice(screen(), from: "private func recordCard(", to: "private func startRecord(")
        XCTAssertTrue(card.contains("[(NO_FILE, noFileLabel(draft.op == .update, draft.hasCurrentFile))]"), "P5")
        XCTAssertFalse(card.contains("(NO_FILE, NO_FILE_LABEL)"))
    }

    func testTheEditorsCloseWheneverTheFilingBecomesPrivate() throws {
        let text = try screen()
        XCTAssertTrue(text.contains("""
                .onChange(of: detail.value.map { keepsPrivate($0) } ?? false) { _, now in
                    itemState.closeEditorsIfPrivate(now)
                }
        """), "the computed keep-private, not only the toggle, closes an open record sheet (item 8)")
        let form = try slice(text, from: "private func filingForm(", to: "private func attachmentRow(")
        XCTAssertTrue(form.contains("let keepPrivate = keepsPrivate(d)"), "one definition of a private filing")
    }

    func testTheLinkedFilePickerSpeaksItsSelection() throws {
        let root = URL(fileURLWithPath: #filePath).deletingLastPathComponent().deletingLastPathComponent()
        let common = try String(contentsOf: root.appendingPathComponent("DossierMD/UI/Common.swift"), encoding: .utf8)
        let picker = try slice(common, from: "struct MenuPicker: View {", to: "// MARK: - Toggle / delete rows")
        XCTAssertTrue(picker.contains(".accessibilityLabel(label ?? current)"))
        XCTAssertTrue(picker.contains(#".accessibilityValue(label == nil ? "" : current)"#),
                      "VoiceOver must hear what a labelled picker has selected, not only its name")
    }

    func testEveryEditorCollectsADraftAndNothingIsWrittenBeforeFile() throws {
        let text = try slice(screen(), from: "private func recordSheetContent(", to: "private func seedMember(")
        XCTAssertEqual(text.components(separatedBy: "onDraft:").count - 1, 6,
                       "the claim, expense and medication editors all run in draft mode")
        for write in ["createInsuranceClaim", "updateInsuranceClaim", "createMedicalExpense", "updateMedicalExpense",
                      "addSupplement", "updateSupplement", "createEvent"] {
            XCTAssertFalse(text.contains(write), "\(write): a record is saved only when the email is filed")
        }
        // A saved new medication reopens with its body as the draft.
        XCTAssertTrue(text.contains("draft: savedRecord(key)?.medicationBody"))
        // An update reopens on its record with the saved change laid over it, and no draft.
        let claimUpdate = try slice(text, from: "case .claimUpdate(let key, let target):", to: "case .newExpense(let key, let defaultDate):")
        XCTAssertTrue(claimUpdate.contains("existing: savedRecord(key)?.claimChange.map { overlaid(target, $0) } ?? target"))
        XCTAssertFalse(claimUpdate.contains("draft:"))
        let expenseUpdate = try slice(text, from: "case .expenseUpdate(let key, let target):", to: "case .newMedication(let key):")
        XCTAssertTrue(expenseUpdate.contains("existing: savedRecord(key)?.expenseChange.map { overlaid(target, $0) } ?? target"))
        XCTAssertFalse(expenseUpdate.contains("draft:"))
        XCTAssertTrue(text.contains("supplement: savedRecord(key)?.medicationChangeBody.map { overlaid(target, $0) } ?? target"))
        // A new expense opens on the email's date, taken when New expense is chosen:
        // the editor never reads the detail, which a recovery sweep can leave loading.
        XCTAssertTrue(text.contains("defaultDate: defaultDate,"))
        XCTAssertFalse(text.contains("detail.value"), "the expense date is read when the sheet opens, not here")
        let start = try slice(screen(), from: "private func startRecord(", to: "private func saveRecord(")
        XCTAssertTrue(start.contains("inboxEmailDate(sentAt: $0.sent_at, receivedAt: $0.received_at)"))
        XCTAssertTrue(start.contains("itemState.recordSheet = .opening(item, key: UUID().uuidString, emailDate: emailDate)"))
        XCTAssertFalse(text.contains("started_on"), "a new medication keeps the dialog's own start date")
        // An update stores only what changed from the record as it was picked.
        XCTAssertTrue(text.contains("changes: claimChanges(target, $0)"))
        XCTAssertTrue(text.contains("changes: expenseChanges(target, $0)"))
        XCTAssertTrue(text.contains("changes: medicationChanges(target, $0)"))
    }

    func testAnUpdateThatChangesNothingSaysSoAndHoldsFileWhileNotPrivate() throws {
        let card = try slice(screen(), from: "private func recordCard(", to: "private func startRecord(")
        XCTAssertTrue(card.contains("if draftChangesNothing(draft, linkedFileFor(draft, itemState.keepEmail, filedParts.map(\\.part_id))) {"),
                      "the card checks the file the request would link")
        XCTAssertTrue(card.contains("WriteErrorText(message: NOTHING_TO_CHANGE)"),
                      "the card says it would change nothing, in the canonical spoken error")
        let fit = try slice(screen(), from: "private func recordsFit(", to: "@ViewBuilder")
        XCTAssertTrue(fit.contains("draftCanBeFiled($0, itemState.memberId, linkedFileFor($0, itemState.keepEmail, filed))"),
                      "File is held while a draft can't be filed: someone else's record, or nothing to change")
        XCTAssertTrue(fit.contains("return keepsPrivate(d) || itemState.records.allSatisfy {"),
                      "a private filing sends no records, so it is never held up by one")
    }

    func testTheRequestAndTheFormLifecycleCarryTheDrafts() throws {
        let text = try screen()
        XCTAssertTrue(text.contains("passwords: itemState.passwords,\n                         records: itemState.records)"),
                      "File must send the drafts")
        let seed = try slice(text, from: "private func seed(_ d: InboxItemDetailOut) {", to: "private func filingRequest(")
        XCTAssertTrue(seed.contains("itemState.records = []"), "another item or status starts with no drafts")
        let disappear = try slice(text, from: ".onDisappear {\n            visible = false", to: ".navigationBarBackButtonHidden(busy)")
        XCTAssertTrue(disappear.contains("itemState.recordSheet = nil"))
        XCTAssertTrue(text.contains(".sheet(item: $itemState.recordSheet) { sheet in recordSheetContent(sheet) }"))
        XCTAssertTrue(text.contains("filedParts: attachments.filter { itemState.included[$0.part_id] ?? true })"),
                      "a claim or expense can link only an attachment being filed")
    }
}

/// Exercise the real transport boundary: declared metadata never replaces response MIME.
@MainActor
final class InboxTransportTests: XCTestCase {
    private func transport() -> (ApiService, URLSession) {
        let config = URLSessionConfiguration.ephemeral
        config.protocolClasses = [InboxStubURLProtocol.self]
        let session = URLSession(configuration: config)
        return (ApiService(tokens: TokenStore(), session: session,
                           baseURL: { URL(string: "https://fixture.invalid/api/")! }), session)
    }

    func testPartDownloadPreservesValidatedResponseMimeAndBytes() async throws {
        InboxStubURLProtocol.reset(status: 200, contentType: "application/octet-stream")
        let (api, session) = transport()
        defer { session.invalidateAndCancel() }
        let download = try await api.inboxPart("f1", "item-1", "part-1")
        XCTAssertEqual(download.contentType, "application/octet-stream")
        XCTAssertEqual(download.bytes, Data("fixture bytes".utf8))
        XCTAssertEqual(InboxStubURLProtocol.requests.count, 1)
        let request = try XCTUnwrap(InboxStubURLProtocol.requests.first)
        XCTAssertEqual(request.httpMethod, "GET")
        XCTAssertEqual(request.url?.path, "/api/families/f1/inbox/item-1/parts/part-1")
    }

    func testMissingResponseMimeStaysBinaryInsteadOfUsingMetadata() async throws {
        InboxStubURLProtocol.reset(status: 200, contentType: nil)
        let (api, session) = transport()
        defer { session.invalidateAndCancel() }
        let download = try await api.inboxPart("f1", "item-1", "part-1")
        XCTAssertNil(download.contentType)
        let part = InboxPartOut(part_id: "part-1", filename: "fixture.txt", content_type: "text/html", kind: "attachment")
        XCTAssertNil(inboxPreviewDocument(part, itemId: "item-1", contentType: download.contentType))
    }

    func testDiscardForPendingMailUsesTheExistingPostEndpoint() async throws {
        for status in ["received", "processing"] {
            XCTAssertTrue(canDiscardInboxItem(status, editable: true))
            InboxStubURLProtocol.reset(status: 204, contentType: nil)
            let (api, session) = transport()
            defer { session.invalidateAndCancel() }
            try await api.discardInboxItem("f1", "item-1")
            XCTAssertEqual(InboxStubURLProtocol.requests.count, 1)
            let request = try XCTUnwrap(InboxStubURLProtocol.requests.first)
            XCTAssertEqual(request.httpMethod, "POST")
            XCTAssertEqual(request.url?.path, "/api/families/f1/inbox/item-1/discard")
        }
    }
}

private final class InboxStubURLProtocol: URLProtocol {
    private static let lock = NSLock()
    private static var status = 200
    private static var contentType: String?
    private static var seen: [URLRequest] = []

    static func reset(status: Int, contentType: String?) {
        lock.lock(); defer { lock.unlock() }
        self.status = status
        self.contentType = contentType
        seen = []
    }

    static var requests: [URLRequest] {
        lock.lock(); defer { lock.unlock() }
        return seen
    }

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        Self.lock.lock()
        Self.seen.append(request)
        let status = Self.status
        let contentType = Self.contentType
        Self.lock.unlock()
        var headers: [String: String] = [:]
        if let contentType { headers["Content-Type"] = contentType }
        let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
        client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
        if status != 204 { client?.urlProtocol(self, didLoad: Data("fixture bytes".utf8)) }
        client?.urlProtocolDidFinishLoading(self)
    }

    override func stopLoading() {}
}
