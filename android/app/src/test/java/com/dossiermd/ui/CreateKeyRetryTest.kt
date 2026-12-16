package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.IntakeCatalogOut
import com.dossiermd.data.IntakeField
import com.dossiermd.data.IntakeGroup
import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.VoiceIntentOut
import com.google.gson.Gson
import java.net.SocketTimeoutException
import java.time.LocalDate
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A create retried after its response was lost re-sends the SAME `Idempotency-Key`, and the next
 * form gets a new one.
 *
 * The failure this pins: a create the server COMMITTED whose response never arrived (a read
 * timeout, a dropped TLS session). Every one of these forms keeps its fields and says "your
 * details are still here", which invites exactly the retry that used to file a second person —
 * an orphan that held a seat — a second record, a second medication or a second intake. With the
 * key, the server replays the first create instead.
 *
 * [losingFirstResponseTo] makes that concrete rather than simulating a refusal: the first call
 * reaches FakeApi, which records its key as a server that committed it would, and only then does
 * the client see a gateway timeout (504) — an outcome it cannot tell from a lost response, so the
 * form says "We couldn't confirm whether this was saved" (`KEYED_WRITE_UNKNOWN`) and offers Retry,
 * which re-sends the same bytes under the same key. Keys are read off the wire
 * (`FakeApi.requestIdempotencyKeys`), so an unkeyed call site shows up here as a missing key, not
 * as a passing test.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CreateKeyRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val gson = Gson()
    private val condition = """{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Hypertension","details":{}}"""
    private val prefs get() = RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)

    private fun repository(wrap: (ApiService) -> ApiService): DossierMDRepository {
        val repo = api.repository()
        repo.rebindApi(wrap(repo.rawApi))
        return repo
    }

    private fun keys(path: String) = api.requestIdempotencyKeys.filter { it.first == path }.map { it.second }
    private fun posts(path: String) = api.requests.count { it == "POST $path" }

    /** Two sends of ONE form: both keyed, and with the same key. */
    private fun assertOneKeyAcross(path: String, sends: Int = 2): String {
        assertEquals("every send of $path must be made", sends, posts(path))
        val sent = keys(path)
        assertEquals("every send of $path must carry an Idempotency-Key", sends, sent.size)
        assertEquals("a retry must re-send the form's key: $sent", 1, sent.distinct().size)
        return sent.first()
    }

    private fun awaitNoDialog() = compose.waitUntil(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }

    /** The first create to [path] reaches the server (FakeApi records its key) and its response is lost
     *  (a 504 after the origin committed). Wire-level: the retained attempt dispatches the frozen
     *  `RequestBody` overload, which wrapping the typed `ApiService` method never saw. */
    private fun losingFirstResponseTo(path: String): DossierMDRepository = api.loseResponses(path).repository()

    /** Record creates reach the server, and the first one loses its response. */
    private fun lostRecords() = losingFirstResponseTo("$base/records")

    /** Event creates (the add form AND a reschedule) reach the server; the first loses its response. */
    private fun lostEventCreates() = losingFirstResponseTo("$base/events")

    /** A past, still-scheduled appointment: its detail offers Attended, Reschedule and the rest. */
    private val appointment = """{"id":"event-1","member_id":"mem-1","title":"Cardiology follow-up","event_type":"appointment","status":"scheduled","scheduled_for":"2026-09-05","reminder_days_before":0}"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        prefs.edit().putBoolean("managed_person_ack", true).commit()
        api = FakeApi().withEmptyAssessments()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"birth_date":"1970-01-01","sex":"male"},{"id":"mem-2","display_name":"Maya Ellison"}]""")
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}""")
            .on("$base/members/mem-2", """{"id":"mem-2","display_name":"Maya Ellison"}""")
            .on("$base/records", "[$condition]").on("$base/usage", """{"preferred_taxonomy":"none"}""")
            .on("$base/condition-catalog", """{"concepts":[]}""")
            .on("$base/relationships", "[]").on("$base/lab-panels", "[]").on("$base/events", "[]")
            .on("$base/immunizations", "[]").on("$base/episodes", "[]").on("$base/hereditary-risk", "[]")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        prefs.edit().clear().commit()
    }

    @Test fun aRecordRetriedAfterALostResponseResendsItsKeyAndTheNextFormGetsANewOne() {
        val repo = lostRecords()
        api.onMethod("$base/records", "POST", condition, statusCode = 201)
        val vm = testViewModel(repo)
        compose.renderScreen { MedicalHistoryScreen(vm, testSession(), "mem-1") }
        compose.awaitText("Hypertension")
        compose.onNodeWithText("Add a record").performClick()
        compose.awaitText("Keep private")
        compose.onNodeWithText("Title").performTextInput("Review diagnosis")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // The first create may already be saved, so the form freezes on the bytes it sent: a field
        // cannot be edited into a different request under the same key, and Retry resends them.
        compose.onNodeWithText("Title").assertIsNotEnabled()
        compose.retryUnknownWrite()
        awaitNoDialog()
        val first = assertOneKeyAcross("$base/records")

        compose.onNodeWithText("Add a record").performClick()
        compose.awaitText("Keep private")
        compose.onNodeWithText("Title").performTextInput("Another diagnosis")
        compose.onNodeWithText("Save", substring = false).performClick()
        awaitNoDialog()
        val sent = keys("$base/records")
        assertEquals(3, sent.size)
        assertNotEquals("a new form after a successful save must mint a new key", first, sent.last())
    }

    @Test fun anAllergyRetriedAfterALostResponseResendsItsKey() {
        val repo = lostRecords()
        api.onMethod("$base/records", "POST", """{"id":"a1","member_id":"mem-1","record_type":"allergy","title":"Peanuts","details":{}}""", statusCode = 201)
        compose.renderScreen { AllergiesScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("Add allergy or intolerance")
        compose.onNodeWithText("Add allergy or intolerance").performClick()
        compose.awaitText("Keep private")
        compose.onNodeWithText("Title").performTextInput("Peanuts")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        awaitNoDialog()
        assertOneKeyAcross("$base/records")
    }

    @Test fun aPersonWithTheirRelationshipKeepsOneKeyAcrossRetries() {
        val repo = losingFirstResponseTo("$base/members")
        api.on("$base/tree", """{"root_member_id":"mem-1","nodes":[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"degree":0,"generation":0,"relation":"You"},{"id":"mem-2","display_name":"Maya Ellison","generation":0,"relation":"Partner"}],"edges":[]}""")
            .on("$base/family-history", """{"entries":[]}""")
            .onMethod("$base/members", "POST", """{"id":"mem-9","display_name":"Arthur Ellison"}""", statusCode = 201)
        val vm = testViewModel(repo)
        val session = testSession(onboarding = mapOf("people" to "done", "welcome" to "done"))
        compose.renderScreen { TreeScreen(vm, session) {} }
        compose.awaitText("Robert Ellison (you)")
        compose.onNodeWithText("Add a person").performClick()
        compose.awaitText("Full name")
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        compose.onNodeWithText("Father").performClick()
        compose.onNodeWithContentDescription("Of picker").performTouchInput { click() }
        compose.onAllNodesWithText("Robert Ellison").onLast().performClick()
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        compose.onAllNodesWithText("Date of birth").onLast().performScrollTo()
        compose.onNodeWithText("Year only").performScrollTo().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - 1930)
        compose.onNodeWithText("1930").performClick()
        compose.onNodeWithText("Add Arthur").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Full name").fetchSemanticsNodes().isEmpty() }
        // ONE keyed POST /members carries the relationship; no edge request follows.
        assertOneKeyAcross("$base/members")
        assertEquals(0, posts("$base/relationships"))
    }

    @Test fun anOnboardingPersonRetriedAfterALostResponseResendsItsKey() {
        val repo = losingFirstResponseTo("$base/members")
        api.onMethod("$base/members", "POST", """{"id":"mem-9","display_name":"Iris"}""", statusCode = 201)
        val vm = testViewModel(repo)
        val session = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen { GettingStartedCard(vm, session, true, listOf(self), emptyList(), emptyList(), emptyList()) }
        compose.onNodeWithText("Skip step").performClick()
        compose.awaitText("Their name")
        compose.onNodeWithText("Their name").performTextInput("Iris")
        compose.onNodeWithText("Mother").performScrollTo().performClick()
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.awaitText("Record a condition, medication or allergy")

        assertOneKeyAcross("$base/members")
        assertEquals(0, posts("$base/relationships"))
    }

    @Test fun anOnboardingRecordRetriedAfterALostResponseResendsItsKey() {
        val repo = lostRecords()
        api.onMethod("$base/records", "POST", condition, statusCode = 201)
        val vm = testViewModel(repo)
        val session = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen { GettingStartedCard(vm, session, true, listOf(self), emptyList(), emptyList(), emptyList()) }
        compose.onNodeWithText("Skip step").performClick()
        compose.awaitText("Their name")
        compose.onNodeWithText("Skip step").performClick()
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performTextInput("Asthma")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.awaitText("Log a measurement")
        assertOneKeyAcross("$base/records")
    }

    private fun openPerson(repo: DossierMDRepository) {
        val vm = testViewModel(repo)
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-1", {}, showHouseholdRail = false) }
        compose.awaitText("Log manually")
    }

    /** The Person screen's Profile-tab form behind [button], saved twice around a lost response. */
    private fun retryPersonRecordForm(button: String) {
        api.onMethod("$base/records", "POST", condition, statusCode = 201)
        openPerson(lostRecords())
        compose.onNode(hasText("Profile", substring = false) and isSelectable()).performClick()
        compose.awaitText("Hypertension")
        compose.awaitNoLoader()
        compose.onNodeWithText(button).performScrollTo().performClick()
        compose.awaitText("Keep private")
        compose.onNodeWithText("Title").performTextInput("Penicillin")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        awaitNoDialog()
        assertOneKeyAcross("$base/records")
    }

    @Test fun aPersonRecordRetriedAfterALostResponseResendsItsKey() = retryPersonRecordForm("Add record")

    @Test fun aPersonAllergyRetriedAfterALostResponseResendsItsKey() = retryPersonRecordForm("Add allergy / intolerance")

    @Test fun aRelationshipRetriedAfterALostResponseResendsItsKey() {
        val repo = losingFirstResponseTo("$base/relationships")
        api.onMethod("$base/relationships", "POST", """{"id":"rel-new","from_member_id":"mem-1","to_member_id":"mem-2","relation_type":"sibling"}""", statusCode = 201)
        openPerson(repo)
        compose.onNode(hasText("Profile", substring = false) and isSelectable()).performClick()
        compose.awaitText("No relationships recorded.")
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasProgressBarRangeInfo(androidx.compose.ui.semantics.ProgressBarRangeInfo.Indeterminate))
                .fetchSemanticsNodes().isEmpty()
        }
        compose.waitForIdle()
        compose.onNodeWithText("Add relationship").performScrollTo().performClick()
        compose.awaitText("This person is the…")
        compose.onNodeWithText("Sibling", substring = false).performClick()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("This person is the…").fetchSemanticsNodes().isEmpty() }
        assertOneKeyAcross("$base/relationships")
    }

    @Test fun aLabPanelRetriedAfterAFailureResendsItsKey() {
        api.onMethod("$base/lab-panels", "POST", "{}", statusCode = 503)
        openPerson(api.repository())
        compose.onNodeWithText("Labs", substring = false).performClick()
        compose.onNodeWithText("Add lab panel").performScrollTo().performClick()
        compose.onNodeWithText("Analyte name").performScrollTo().performTextInput("Custom marker")
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextInput("6.8")
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod("$base/lab-panels", "POST", """{"id":"panel-new","member_id":"mem-1","panel_type":"custom","panel_name":"Test panel","collected_on":"2026-09-08","results":[]}""", statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntil(5_000) { compose.onAllNodesWithText("Save results").fetchSemanticsNodes().isEmpty() }
        assertOneKeyAcross("$base/lab-panels")
    }

    /**
     * The key does not rotate on an edit, so a corrected address retried after a lost response
     * replays the FIRST invite. The sent state must name the address the server actually holds —
     * not the one now typed — and must not promise a link it cannot show here (the raw token is
     * returned once); it points at Users → Resend, which mints and shows a fresh one.
     */
    @Test fun anInviteRetryResendsItsKeyAndAReplaySaysWhichAddressItWentTo() {
        val repo = losingFirstResponseTo("units/$FAMILY_ID/invitations")
        // The replay of the committed first invite: no raw token, and the first (mistyped) address.
        api.onMethod("units/$FAMILY_ID/invitations", "POST",
            """{"id":"inv-1","family_id":"$FAMILY_ID","email":"maya@exmaple.example.com","role":"member","status":"pending","member_id":"mem-2","created_at":"2026-09-24T08:00:00Z","expires_at":"2026-10-01T08:00:00Z","token":null}""",
            statusCode = 201)
        val vm = testViewModel(repo)
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-2", {}, showHouseholdRail = false) }
        compose.awaitText("Manage")
        compose.onNodeWithText("Manage").performClick()
        compose.awaitText("Give login access")
        compose.onNodeWithText("Give login access").performClick()
        compose.awaitText("Their email")
        compose.onNodeWithText("Their email").performTextInput("maya@exmaple.example.com")
        compose.onNodeWithText("Create invite").performClick()
        compose.waitUntil(10_000) { posts("units/$FAMILY_ID/invitations") == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // The form is frozen on the address it sent (a corrected one would be a different invite
        // under the same key): Retry resends the first invite, whose replay carries no token.
        compose.onNodeWithText("Their email").assertIsNotEnabled()
        compose.retryUnknownWrite()
        // The replay names the address the SERVER holds (the first attempt's), and points at Resend.
        compose.awaitText("The invite for maya@exmaple.example.com was already created.")
        compose.onNodeWithText("Use Resend under Users for a fresh link", substring = true).assertExists()
        assertEquals("the sent state must not claim the corrected address", 0, compose.countOf("maya@example.com"))
        assertOneKeyAcross("units/$FAMILY_ID/invitations")
    }

    /** A give-login-access invite whose response never arrives reads as the plain offline line,
     *  never OkHttp's own "timeout". */
    @Test fun anInviteThatTimesOutSaysSoInPlainWords() {
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun inviteMember(familyId: String, body: InvitationCreate, idempotencyKey: String?, stepUpToken: String?): InvitationOut =
                    throw SocketTimeoutException("timeout")
            }
        }
        val vm = testViewModel(repo)
        compose.renderScreen { PersonScreen(vm, testSession(), "mem-2", {}, showHouseholdRail = false) }
        compose.awaitText("Manage")
        compose.onNodeWithText("Manage").performClick()
        compose.awaitText("Give login access")
        compose.onNodeWithText("Give login access").performClick()
        compose.awaitText("Their email")
        compose.onNodeWithText("Their email").performTextInput("maya@example.com")
        compose.onNodeWithText("Create invite").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        assertEquals("the transport's own words must never reach the user", 0, compose.countOf("timeout"))
    }

    private fun openCalendar(repo: DossierMDRepository) {
        api.on("$base/events", "[$appointment]")
            .onMethod("$base/events", "POST", appointment.replace("event-1", "event-2"), statusCode = 201)
            .onMethod("$base/events/event-1/resolve", "POST", appointment.replace("\"scheduled\"", "\"completed\""))
        compose.renderScreen { CalendarScreen(repo, testSession(), {}, today = LocalDate.parse("2026-09-09")) }
        compose.awaitText("Cardiology follow-up")
    }

    private fun openAppointment() {
        compose.onAllNodes(hasText("Cardiology follow-up") and hasClickAction()).onFirst().performClick()
        compose.awaitText("Attended")
    }

    /** Let the reload after a landed write settle before touching the list again. */
    private fun awaitEventReloads(count: Int) {
        compose.waitUntil(10_000) { api.requests.count { it == "GET $base/events" } >= count }
        compose.awaitNoLoader()
    }

    private fun submitNewEvent(title: String) {
        compose.onNodeWithText("Add an event").performClick()
        compose.awaitText("Add event")
        compose.onNodeWithText("Title").performTextInput(title)
        compose.onNodeWithText("Save", substring = false).performClick()
    }

    @Test fun aCalendarEventRetriedAfterALostResponseResendsItsKey() {
        openCalendar(lostEventCreates())
        submitNewEvent("Dentist")
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        awaitNoDialog()
        assertOneKeyAcross("$base/events")
    }

    /**
     * A reschedule is a create on the SAME endpoint as the add form, and the resolve sits beside it
     * on the same detail: three creates from one screen, and the server matches a receipt on
     * (user, key) — so a shared key would replay one's answer for another.
     */
    @Test fun aRescheduleRetriedAfterALostResponseResendsItsOwnKeyApartFromTheAddAndResolveKeys() {
        openCalendar(lostEventCreates())
        openAppointment()
        compose.onNodeWithText("Reschedule").performClick()
        compose.onNodeWithContentDescription("New date picker").performClick()
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction() and hasText("Date", substring = false)).performTextReplacement("09202026")
        compose.onNodeWithText("OK", substring = false).performClick()
        compose.onNodeWithText("Reschedule").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Attended").fetchSemanticsNodes().isEmpty() }
        val rescheduled = assertOneKeyAcross("$base/events")

        awaitEventReloads(2)
        submitNewEvent("Dentist")
        awaitNoDialog()
        compose.waitUntil(10_000) { keys("$base/events").size == 3 }
        val added = keys("$base/events").last()
        awaitEventReloads(3)
        openAppointment()
        compose.onNodeWithText("Attended").performClick()
        compose.waitUntil(20_000) { keys("$base/events/event-1/resolve").isNotEmpty() }
        val resolved = keys("$base/events/event-1/resolve").single()
        assertEquals("reschedule, add and resolve must each send their own key", 3, setOf(rescheduled, added, resolved).size)
    }

    @Test fun aResolveRetriedAfterALostResponseResendsTheEventsKeyAndTheNextOpenGetsANewOne() {
        val repo = losingFirstResponseTo("$base/events/event-1/resolve")
        openCalendar(repo)
        openAppointment()
        compose.onNodeWithText("Attended").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.retryUnknownWrite()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Attended").fetchSemanticsNodes().isEmpty() }
        val first = assertOneKeyAcross("$base/events/event-1/resolve")

        // The next occurrence of a living reminder keeps its id, so a resolve after the landed one
        // must be a new create, not a replay of the first. A landed resolve closes the detail, and
        // the key lives in the detail's `key(event.id)` group, so the next open mints a new one.
        awaitEventReloads(2)
        openAppointment()
        compose.onNodeWithText("Attended").performClick()
        compose.waitUntil(20_000) { keys("$base/events/event-1/resolve").size == 3 }
        assertNotEquals(first, keys("$base/events/event-1/resolve").last())
    }

    @Test fun aTravelVaccineAndMedicationEachResendTheirRowsKey() {
        val catalog = """{"disclaimer":"","destinations":[{"key":"ke","name":"Kenya","region":"Africa",
            "vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":""}],
            "medications":[{"name":"Atovaquone-proguanil","category":"malaria","note":""}],"advice":[]}]}"""
        val repo = losingFirstResponseTo("$base/immunizations")
        api.on("$base/travel-catalog", catalog)
            .onMethod("$base/immunizations", "POST", """{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}""", statusCode = 201)
            .onMethod("$base/supplements", "POST", "{}", statusCode = 503)
        compose.renderScreen { TravelScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("Yellow fever")
        compose.onNodeWithText("Record", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on("$base/immunizations", """[{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}]""")
        compose.retryUnknownWrite()
        compose.awaitText("Recorded")
        assertOneKeyAcross("$base/immunizations")

        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""",
            statusCode = 201)
        compose.retryUnknownWrite()
        compose.awaitText("Added")
        assertOneKeyAcross("$base/supplements")
    }

    // --- the medication form, the intake wizard and the voice apply -----------------------------
    // Each keeps its fields after a failure and invites the retry that, after a lost response,
    // filed a second regimen with a second set of reminders, applied a whole health history twice,
    // or logged a second reading stamped with the server's "now". Asserted on the wire only.

    /** The household these three were written against: Maya is you, Robert is the other person. */
    private fun useCaptureHousehold() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true},{"id":"mem-2","display_name":"Robert Ellison"}]""")
            .on("$base/usage", """{"default_private":false}""")
    }

    @Test fun aMedicationRetriedAfterAFailureResendsItsKey() {
        useCaptureHousehold()
        val path = "$base/supplements"
        api.on(path, """[{"id":"existing","member_id":"mem-1","kind":"supplement","active":true,"name":"Existing supplement","dose":1,"dose_unit":"tablet","frequency":"daily","target_per_day":1,"started_on":"2026-08-01"}]""")
            .on("$base/supplement-intakes", "[]")
            .onMethod(path, "POST", "{}", statusCode = 503)
        val session = testSession(onboarding = mapOf("welcome" to "done", "supplements" to "done"))
        val vm = testViewModel(api.repository())
        compose.renderScreen(heightDp = 900) {
            SupplementsScreen(vm, session, kind = "supplement", preselectMemberId = "mem-1", day = LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("Existing supplement")
        compose.onNodeWithText("Add supplement", substring = false).performClick()
        compose.awaitText("Custom")
        compose.onNode(hasText("Custom", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.onNode(dialogField("Name")).performTextInput("Creatine")
        compose.onNode(dialogField("Dose")).performTextInput("5")
        compose.onNode(hasText("g", substring = false) and isSelectable() and hasAnyAncestor(isDialog())).performScrollTo().performClick()
        val save = hasText("Add supplement", substring = false) and hasClickAction() and isEnabled() and hasAnyAncestor(isDialog())
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST",
            """{"id":"created","member_id":"mem-1","kind":"supplement","active":true,"name":"Creatine","dose":5,"dose_unit":"g","frequency":"daily","target_per_day":1,"started_on":"2026-09-07"}""",
            statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        val first = assertOneKeyAcross(path)

        // The next add is a new form: it must not replay the landed one.
        compose.onNodeWithText("Add supplement", substring = false).performClick()
        compose.awaitText("Custom")
        compose.onNode(hasText("Custom", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.onNode(dialogField("Name")).performTextInput("Magnesium")
        compose.onNode(dialogField("Dose")).performTextInput("200")
        compose.onNode(hasText("mg", substring = false) and isSelectable() and hasAnyAncestor(isDialog())).performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { keys(path).size == 3 }
        assertNotEquals("a new form after a successful save must mint a new key", first, keys(path).last())
    }

    @Test fun anIntakeSubmitRetriedAfterAFailureResendsItsKey() {
        useCaptureHousehold()
        val path = "$base/members/mem-1/intake-submissions"
        val catalog = IntakeCatalogOut(
            version = 1,
            groups = listOf(
                IntakeGroup(
                    key = "demographics", label = "About you", kind = "fields",
                    questions = listOf(IntakeField(id = "sex", group = "demographics", kind = "text", label = "Sex")),
                ),
            ),
        )
        api.on("$base/intake-catalog", gson.toJson(catalog))
            .onMethod(path, "POST", "{}", statusCode = 503)
        var applied = 0
        val repo = api.repository()
        compose.renderScreen {
            IntakeWizard(repo, FAMILY_ID, "mem-1", "Maya Ellison", onDismiss = {}, onApplied = { applied++ })
        }
        compose.awaitText("About you")
        compose.onNodeWithText("Sex").performTextInput("female")
        compose.onNodeWithText("Next").performClick()
        compose.awaitText("Review & submit")
        compose.onNodeWithText("Submit").performClick()
        compose.waitUntil(10_000) { posts(path) == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST",
            """{"id":"sub-1","member_id":"mem-1","status":"applied","source":"local","created_at":"2026-09-24T08:00:00Z"}""",
            statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntil(10_000) { applied == 1 }
        assertOneKeyAcross(path)
    }

    @Test fun aVoiceApplyRetriedAfterAFailureResendsItsKey() {
        useCaptureHousehold()
        val path = "$base/voice-intent/apply-batch"
        api.onMethod("$base/voice-intent", "POST", gson.toJson(
            VoiceIntentOut("measurement", .91, "blood pressure 138 over 86", "mem-2", "Robert Ellison", "Blood pressure",
                metric_type = "blood_pressure", value = 138.0, value2 = 86.0, unit = "mmHg"),
        ))
            .onMethod(path, "POST", "{}", statusCode = 503)
        var dismissed = 0
        val repo = api.repository()
        compose.renderScreen { VoiceAssistant(repo, testSession(), { dismissed++ }, initialMemberId = "mem-2") }
        compose.awaitText("Recording for Robert")
        compose.onNodeWithText("Type instead").performClick()
        compose.onNodeWithText("Type what to log").performScrollTo().performTextInput("blood pressure 138 over 86")
        compose.onNodeWithText("Parse").performClick()
        compose.awaitText("91% sure")
        compose.onNodeWithTag("voice-confirm-save").performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST", """{"results":[{"kind":"measurement","summary":"Saved","resource":"measurements","created_id":"m-1","created_ids":["m-1"]}]}""", statusCode = 200)
        compose.retryUnknownWrite()
        compose.awaitText("Saved")
        compose.onNodeWithText("Done").performClick()
        compose.waitUntil(10_000) { dismissed == 1 }
        assertOneKeyAcross(path)
    }

    private fun dialogField(label: String) =
        hasText(label, substring = false) and
            SemanticsMatcher.keyIsDefined(SemanticsProperties.EditableText) and
            hasAnyAncestor(isDialog())
}
