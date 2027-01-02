import Foundation
import XCTest
@testable import DossierMD

@MainActor
final class PersonContextRouteTests: XCTestCase {
    private let meId = "member-me"

    private func notification(
        eventType: String,
        memberId: String? = "member-reminder",
        questionnaireKey: String? = nil,
        eventId: String? = nil,
        recordId: String? = nil
    ) throws -> NotificationOut {
        var json: [String: Any] = [
            "id": "notification-1",
            "kind": "reminder",
            "event_type": eventType,
        ]
        if let memberId { json["member_id"] = memberId }
        if let questionnaireKey { json["questionnaire_key"] = questionnaireKey }
        if let eventId { json["event_id"] = eventId }
        if let recordId { json["record_id"] = recordId }
        return try JSONDecoder().decode(
            NotificationOut.self,
            from: JSONSerialization.data(withJSONObject: json)
        )
    }

    func testMeDestinationsCarryTheSignedInMember() {
        XCTAssertEqual(memberScopedRoute("medications", memberId: meId), "medications/member-me")
        XCTAssertEqual(memberScopedRoute("supplements", memberId: meId), "supplements/member-me")
        XCTAssertEqual(memberScopedRoute("allergies", memberId: meId), "allergies/member-me")
        XCTAssertEqual(memberScopedRoute("medical-history", memberId: meId), "medical-history/member-me")
        XCTAssertEqual(memberScopedRoute("immunizations", memberId: meId), "immunizations/member-me")
    }

    func testMeDocumentsDestinationUsesTheMemberQuery() {
        let route = memberScopedRoute("documents", memberId: meId, queryKey: "member")

        XCTAssertEqual(route, "documents?member=member-me")
        let parsed = parseRoute(route)
        XCTAssertEqual(parsed.base, "documents")
        XCTAssertEqual(parsed.query["member"], meId)
    }

    func testMeCalendarDestinationUsesTheMemberQuery() {
        let route = memberScopedRoute("calendar", memberId: meId, queryKey: "member")

        XCTAssertEqual(route, "calendar?member=member-me")
        let parsed = parseRoute(route)
        XCTAssertEqual(parsed.base, "calendar")
        XCTAssertEqual(parsed.query["member"], meId)
    }

    func testFilteredCalendarDefaultsNewEventsToTheEffectiveMember() {
        XCTAssertEqual(
            effectiveCalendarAddMemberId(memberFilter: "member-filtered", selfMemberId: meId),
            "member-filtered"
        )
        XCTAssertEqual(
            effectiveCalendarAddMemberId(memberFilter: "", selfMemberId: meId),
            meId
        )
    }

    func testExplicitMemberRoutesAdoptOnlyKnownMembers() {
        XCTAssertEqual(
            validatedMemberId(from: "sleep/member-2?log=true", memberIds: [meId, "member-2"]),
            "member-2"
        )
        XCTAssertEqual(
            validatedMemberId(from: "calendar/event-1?member=member-2", memberIds: [meId, "member-2"]),
            "member-2"
        )
        XCTAssertNil(
            validatedMemberId(from: "sleep/not-in-family?log=true", memberIds: [meId, "member-2"])
        )
    }

    func testSwitchingPersonRewritesScopedRouteAndPreservesAction() {
        XCTAssertEqual(
            routeReplacingMember("medications", with: "member-2"),
            "medications/member-2"
        )
        XCTAssertEqual(
            routeReplacingMember("sleep/member-1?log=true", with: "member-2"),
            "sleep/member-2?log=true"
        )
        XCTAssertEqual(
            routeReplacingMember("calendar/event-1?member=member-1", with: "member-2"),
            "calendar?member=member-2"
        )
        XCTAssertEqual(
            routeReplacingMember("calendar/event-1?member=member-1", with: "member-1"),
            "calendar/event-1?member=member-1"
        )
        XCTAssertEqual(
            routeReplacingMember("documents?member=member-1", with: "member-2"),
            "documents?member=member-2"
        )
        XCTAssertNil(routeReplacingMember("settings", with: "member-2"))
        // A family history follows the switcher; a relative opened from it is never adopted.
        XCTAssertEqual(routeReplacingMember("history", with: "member-2"), "history?member=member-2")
        XCTAssertEqual(routeReplacingMember("history?member=member-1", with: "member-2"), "history?member=member-2")
        XCTAssertEqual(validatedMemberId(from: "history?member=member-2", memberIds: ["member-2"]), "member-2")
        XCTAssertNil(explicitMemberId(in: "history/person/member-3?subject=member-2"))
        XCTAssertNil(routeReplacingMember("history/person/member-3?subject=member-2", with: "member-1"))
    }

    // Twins: web memberRoute / Android SupplementsScreen preselectItemId scope check.
    func testSwitchingRegimenPersonDropsItemButSamePersonKeepsIt() {
        for page in ["medications", "supplements"] {
            let route = "\(page)/member-1?item=old&log=true"
            XCTAssertEqual(routeReplacingMember(route, with: "member-2"), "\(page)/member-2?log=true")
            XCTAssertEqual(routeReplacingMember(route, with: "member-1"), route)
            XCTAssertEqual(routeReplacingMember("\(page)/member-1?item=old", with: "member-2"), "\(page)/member-2")
        }
    }

    func testScopedTopRoutesNormalizeToTheirNavigationOwner() {
        XCTAssertEqual(navigationOwnerRoute("medications/member-2"), "medications")
        XCTAssertEqual(navigationOwnerRoute("calendar?member=member-2"), "calendar")
        XCTAssertEqual(navigationOwnerRoute("documents?member=member-2"), "documents")
        XCTAssertTrue(Dest.Medications.ownsRoute("medications/member-2"))
        XCTAssertTrue(Dest.Calendar.ownsRoute("calendar?member=member-2"))
    }

    func testSleepReminderKeepsMemberAndLogIntent() throws {
        let route = destinationFor(try notification(eventType: "sleep"))

        XCTAssertEqual(route, "sleep/member-reminder?log=true")
        let parsed = parseRoute(route ?? "")
        XCTAssertEqual(parsed.args, ["member-reminder"])
        XCTAssertEqual(parsed.query["log"], "true")
    }

    func testJournalAndCycleRemindersCarryTheirMember() throws {
        XCTAssertEqual(
            destinationFor(try notification(eventType: "journal")),
            "journal/member-reminder"
        )
        XCTAssertEqual(
            destinationFor(try notification(eventType: "cycle")),
            "cycle/member-reminder"
        )
    }

    func testAssessmentReminderCarriesMemberAndTakeIntent() throws {
        let route = destinationFor(
            try notification(eventType: "assessment", questionnaireKey: "gad7")
        )

        XCTAssertEqual(route, "assessments/member-reminder?take=gad7")
        XCTAssertEqual(parseRoute(route ?? "").query["take"], "gad7")
    }

    func testSystemNotificationUserInfoUsesCanonicalMemberRoutes() throws {
        let sleep = try notification(eventType: "sleep")
        let journal = try notification(eventType: "journal")
        let cycle = try notification(eventType: "cycle")
        let assessment = try notification(eventType: "assessment", questionnaireKey: "gad7")
        let checkin = try notification(eventType: "checkin", recordId: "record-1")

        XCTAssertEqual(notificationUserInfo(sleep, familyId: "family-1")["route"], "sleep/member-reminder?log=true")
        XCTAssertEqual(notificationUserInfo(journal, familyId: "family-1")["route"], "journal/member-reminder")
        XCTAssertEqual(notificationUserInfo(cycle, familyId: "family-1")["route"], "cycle/member-reminder")
        XCTAssertEqual(
            notificationUserInfo(assessment, familyId: "family-1")["route"],
            "assessments/member-reminder?take=gad7"
        )
        XCTAssertEqual(
            notificationUserInfo(checkin, familyId: "family-1")["route"],
            "condition/record-1?do=checkin"
        )
    }

    func testAssessmentNotificationsCannotFallBackToAnotherPersonOrInstrument() throws {
        let invalid = [
            try notification(eventType: "assessment", memberId: nil, questionnaireKey: "gad7"),
            try notification(eventType: "assessment", memberId: "../member-2", questionnaireKey: "gad7"),
            try notification(eventType: "assessment", questionnaireKey: nil),
            try notification(eventType: "assessment", questionnaireKey: "gad7&save=true"),
        ]
        for reminder in invalid {
            XCTAssertNil(destinationFor(reminder))
            XCTAssertNil(notificationUserInfo(reminder, familyId: "family-1")["route"])
        }
    }

    func testCheckinReminderUsesRouteIntentWithoutGlobalState() throws {
        let route = destinationFor(
            try notification(eventType: "checkin", recordId: "record-1")
        )

        XCTAssertEqual(route, "condition/record-1?do=checkin")
        let parsed = parseRoute(route ?? "")
        XCTAssertEqual(parsed.base, "condition")
        XCTAssertEqual(parsed.args, ["record-1"])
        XCTAssertEqual(parsed.query["do"], "checkin")
    }

    func testPendingNavigationAllowlistAcceptsCanonicalRoutesOnly() {
        XCTAssertTrue(isAllowedPendingRoute("sleep/member-2?log=true"))
        XCTAssertTrue(isAllowedPendingRoute("journal/member-2"))
        XCTAssertTrue(isAllowedPendingRoute("cycle/member-2"))
        XCTAssertTrue(isAllowedPendingRoute("assessments/member-2?take=gad7"))
        XCTAssertTrue(isAllowedPendingRoute("condition/record-1?do=checkin"))
        XCTAssertTrue(isAllowedPendingRoute("log/event-1"))

        XCTAssertFalse(isAllowedPendingRoute("sleep/member-2"))
        XCTAssertFalse(isAllowedPendingRoute("assessments/member-2"))
        XCTAssertFalse(isAllowedPendingRoute("settings?member=member-2"))
        XCTAssertTrue(isAllowedPendingRoute("sleep/member-2?log=true&next=settings"))
        XCTAssertEqual(pendingNavDestination("sleep/member-2?log=true&next=settings"), "sleep/member-2?log=true")
        XCTAssertFalse(isAllowedPendingRoute("assessments/member-2?take=gad7%2F..%2Fsecurity"))
        XCTAssertTrue(isAllowedPendingRoute("condition/record-1?do=delete"))
        XCTAssertEqual(pendingNavDestination("condition/record-1?do=delete"), "condition/record-1")
        XCTAssertTrue(isAllowedPendingRoute("condition/record-1?do=checkin&next=settings"))
        XCTAssertEqual(pendingNavDestination("condition/record-1?do=checkin&next=settings"), "condition/record-1?do=checkin")
    }

    func testEventSearchDestinationOpensTheExactEventForItsMember() {
        let route = calendarEventRoute(eventId: "event-1", memberId: "member-2")

        XCTAssertEqual(route, "calendar/event-1?member=member-2")
        let parsed = parseRoute(route)
        XCTAssertEqual(parsed.base, "calendar")
        XCTAssertEqual(parsed.args, ["event-1"])
        XCTAssertEqual(parsed.query["member"], "member-2")
    }

    func testFetchedEventOwnerReplacesAStaleRouteOwner() {
        XCTAssertEqual(
            calendarRouteResolvingEvent(
                currentRoute: "calendar/event-1?member=member-stale",
                eventId: "event-1",
                memberId: "member-actual"
            ),
            "calendar/event-1?member=member-actual"
        )
        XCTAssertNil(
            calendarRouteResolvingEvent(
                currentRoute: "calendar/event-1?member=member-actual",
                eventId: "event-1",
                memberId: "member-actual"
            )
        )
    }

    func testInitialCalendarEventIsConsumedOnlyOnceAcrossRefreshes() {
        var pendingId: String? = "event-1"

        XCTAssertEqual(
            consumeInitialCalendarEventId(&pendingId, availableEventIds: ["event-1"]),
            "event-1"
        )
        XCTAssertNil(pendingId)
        XCTAssertNil(
            consumeInitialCalendarEventId(&pendingId, availableEventIds: ["event-1"])
        )
    }

    // MARK: Family-history context (twin: Android FamilyHistorySubjectTest)

    func testAFamilyHistoryRelativeRouteCarriesItsSubjectAndIsNeverAdopted() {
        XCTAssertEqual("history/person/mem-3?subject=mem-2", familyHistoryPersonRoute("mem-3", subjectId: "mem-2"))
        XCTAssertEqual("history/person/a%2Fb?subject=c%3Fd", familyHistoryPersonRoute("a/b", subjectId: "c?d"))
        XCTAssertEqual("history/person/mem-3", familyHistoryPersonRoute("mem-3", subjectId: nil))
        let parsed = parseRoute("history/person/mem-3?subject=mem-2")
        XCTAssertEqual("history", parsed.base)
        XCTAssertEqual(["person", "mem-3"], parsed.args)
        XCTAssertEqual("mem-2", parsed.query["subject"])
        // Not a member-scoped route: inspecting a relative never becomes the global selection.
        XCTAssertNil(explicitMemberId(in: "history/person/mem-3?subject=mem-2"))
        XCTAssertNil(validatedMemberId(from: "history/person/mem-3?subject=mem-2", memberIds: ["mem-2", "mem-3"]))
        XCTAssertEqual("mem-3", explicitMemberId(in: "person/mem-3"))
    }

    @MainActor func testTheHistoryFollowsTheSwitcherAndComingBackSelectsItsSubjectAgain() async throws {
        let h = try await SettingsShellHarness.open(usageCase: "family", hidden: [])
        defer { h.close() }
        func subjects() -> [String?] {
            h.requests.compactMap(\.url).filter { $0.path.hasSuffix("/family-history") }.map { url in
                URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.first { $0.name == "root_member_id" }?.value
            }
        }
        RecoveryURLProtocol.route("/members/member-1", .init(body: #"{"id":"member-1","display_name":"Sam Rivera","is_self":true,"user_id":"user-1"}"#))
        h.go("history")
        try await waitUntil { subjects().last == "member-1" }
        // Nobody can be picked before the shell has its people.
        try await h.assertText("Switch person, currently Sam Rivera")
        ActivePerson.shared.memberId = "member-2"
        try await waitUntil { subjects().last == "member-2" }

        h.go("history/person/member-1?subject=member-2")
        try await h.assertText("Back to Alex Rivera's family history")
        h.assertSelectedPerson("member-2")
        try await h.assertAbsent("Switch person, currently Alex Rivera") // nobody to switch on this page
        // What a page opened from the relative's page does.
        ActivePerson.shared.memberId = "member-1"
        try await h.activate("Back to Alex Rivera's family history")
        try await waitUntil { ActivePerson.shared.memberId == "member-2" }
        XCTAssertEqual(subjects().last, "member-2")
        try await h.assertText("Switch person, currently Alex Rivera")
    }

    func testTheBackLabelNamesOnlyAValidatedSubject() throws {
        let roster = try JSONDecoder().decode([MemberDto].self, from: Data(#"[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"journal_visibility":"private"},{"id":"mem-2","display_name":"Maya Ellison","journal_visibility":"private"}]"#.utf8))
        XCTAssertEqual("Back to Maya Ellison's family history", familyHistoryBackLabel("mem-2", members: roster))
        XCTAssertEqual("Back to Robert Ellison's family history", familyHistoryBackLabel("mem-1", members: roster))
        XCTAssertNil(familyHistoryBackLabel("foreign", members: roster))
        XCTAssertNil(familyHistoryBackLabel("mem-2", members: nil))
    }
}
