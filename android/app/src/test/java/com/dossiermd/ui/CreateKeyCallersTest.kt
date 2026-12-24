package com.dossiermd.ui

import android.net.Uri
import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.CrisisResourcesOut
import com.dossiermd.data.EventCreate
import com.dossiermd.data.EventOut
import com.dossiermd.data.EventResolve
import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.MemberDto
import com.dossiermd.data.QuestionnaireBandOut
import com.dossiermd.data.QuestionnaireCatalogOut
import com.dossiermd.data.QuestionnaireDefOut
import com.dossiermd.data.QuestionnaireOptionOut
import com.dossiermd.data.QuestionnaireQuestionOut
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.OfflinePolicy
import com.google.gson.Gson
import java.io.File
import java.net.SocketTimeoutException
import java.time.LocalDate
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.awaitCancellation
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/**
 * The creates wired to a form key on the
 * screens that had no retry harness of their own. (The rest are pinned beside their existing
 * retry tests, through [assertOneCreateKey].)
 *
 * Each one: a create retried after a failure re-sends the SAME `Idempotency-Key`, so an answer
 * lost after the server committed replays instead of filing a second reminder, dose, panel,
 * document or invitation; and the next create — a new form, or the same tap target once its create
 * has landed — gets a new key, so it can never replay the one before. Keys are read off the wire.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class CreateKeyCallersTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val events = "$base/events"
    private val gson = Gson()
    private val files = mutableListOf<File>()

    /** How many more calls through [lost] lose their response. */
    private val losses = AtomicInteger(1)

    /** The call reaches the server (FakeApi records its key); its response then never arrives. */
    private suspend fun <T> lost(call: suspend () -> T): T {
        val answer = call()
        if (losses.getAndDecrement() > 0) throw SocketTimeoutException("timeout")
        return answer
    }

    private fun repository(wrap: (ApiService) -> ApiService): DossierMDRepository {
        val repo = api.repository()
        repo.rebindApi(wrap(repo.rawApi))
        return repo
    }

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"birth_date":"1970-01-01","sex":"male"}]""")
            .on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"birth_date":"1970-01-01","sex":"male"}""")
            .on(events, "[]")
    }

    @After fun teardown() {
        api.stop()
        files.forEach(File::delete)
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    // --- a one-tap create on a row that outlives it ------------------------------------------

    @Test fun aRenewalReminderRetriedAfterAFailureResendsItsPolicysKeyAndTheNextGetsANewOne() {
        api.on("$base/insurance-policies", """[{"id":"p1","member_id":"mem-1","insurer":"Meridian","renewal_date":"2027-03-01"}]""")
            .on("$base/insurance-claims", "[]").on("$base/medical-expenses", "[]")
            .onMethod(events, "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { InsuranceScreen(repo, testSession()) }
        compose.awaitText("Manage policies")
        compose.onNodeWithText("Manage policies", substring = true).performScrollTo().performClick()
        val remind = hasContentDescription("Add a renewal reminder for Meridian")
        compose.waitUntilShowing(10_000) { compose.onAllNodes(remind).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(remind).performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(events, "POST",
            """{"id":"e1","member_id":"mem-1","event_type":"other","scheduled_for":"2027-03-01","status":"scheduled","title":"Insurance renewal — Meridian"}""",
            statusCode = 201)
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { ShadowToast.getTextOfLatestToast() == "Yearly renewal reminder added to the calendar" }
        val first = api.assertOneCreateKey(events)

        compose.onNode(remind).performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 3 }
        assertNotEquals("a reminder set after one landed must not replay it", first, api.createKeys(events).last())
    }

    @Test fun aDoseMarkedGivenAndRetriedResendsItsRowsKeyAndTheNextMarkGetsANewOne() {
        val path = "$base/immunizations"
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true,"birth_date":"2019-01-01"}]""")
            .on("$base/usage", """{"members_used":1,"users_used":1}""")
            .on(path, "[]")
            .onMethod(path, "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { ImmunizationsScreen(repo, testSession(), "mem-1", LocalDate.of(2026, 9, 1)) }
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").performClick()
        val mark = hasContentDescription("as given", substring = true)
        // A landed dose re-reads and re-projects the schedule, collapsing the list meanwhile, so
        // wait until the row can actually be scrolled to.
        fun tapFirstMark() {
            compose.waitUntilShowing(20_000) {
                runCatching { compose.onNode(hasScrollToIndexAction()).performScrollToNode(mark) }.isSuccess
            }
            compose.onAllNodes(mark).onFirst().performClick()
            compose.onNode(hasText("Record dose") and hasAnyAncestor(isDialog())).performClick()
        }
        tapFirstMark()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST", """{"id":"i1","member_id":"mem-1","vaccine_code":"hepb","dose_number":1,"given_on":"2026-09-01"}""", statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000) { api.requests.count { it == "GET $path" } == 2 }
        val first = api.assertOneCreateKey(path)

        // Nothing re-read changed this row (the fixture still lists no doses), so it is the same
        // tap target: its create landed, so the next tap is a new create.
        tapFirstMark()
        compose.waitUntilShowing(20_000) { api.createKeys(path).size == 3 }
        assertNotEquals(first, api.createKeys(path).last())
    }

    /**
     * A living class reminder keeps its id after a resolve: the server rolls it on to the next
     * session. Its row stays, so the next Attended on it is a new create and must not replay the
     * first.
     */
    @Test fun aClassAttendanceRetriedAfterALostResponseResendsItsKeyAndTheNextSessionGetsANewOne() {
        runBlocking {
            val context = RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
        }
        val event = EventOut("event-1", "mem-1", event_type = "class", scheduled_for = "2026-09-09", status = "scheduled",
            title = "Evening pilates", recurrence_interval = 1, recurrence_unit = "week")
        val rolled = event.copy(scheduled_for = "2026-09-16")
        val path = "$events/event-1/resolve"
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun resolveEvent(familyId: String, eventId: String, body: okhttp3.RequestBody, idempotencyKey: String?): EventOut =
                    lost { raw.resolveEvent(familyId, eventId, body, idempotencyKey) }
            }
        }
        api.on("$base/workout-goal", """{"member_id":"mem-1"}""")
            .on(events, gson.toJson(listOf(event)))
            .onMethod(path, "POST", gson.toJson(rolled))
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "classes", todayDate = LocalDate.of(2026, 9, 8)) }
        val attended = hasClickAction() and (hasText("Attended", substring = false) or hasAnyDescendant(hasText("Attended", substring = false)))
        fun tapAttended() {
            compose.waitUntilShowing(10_000) { compose.onAllNodes(attended and isEnabled(), useUnmergedTree = true).fetchSemanticsNodes().size == 1 }
            compose.onNode(attended, useUnmergedTree = true).performScrollTo().performClick()
        }
        tapAttended()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.on(events, gson.toJson(listOf(rolled)))
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN).fetchSemanticsNodes().isEmpty() }
        compose.waitUntilShowing(10_000) { api.requests.count { it == "GET $events" } >= 2 }
        val first = api.assertOneCreateKey(path)

        tapAttended()
        compose.waitUntilShowing(10_000) { api.createKeys(path).size == 3 }
        assertNotEquals(first, api.createKeys(path).last())
    }

    // --- forms ---------------------------------------------------------------------------------

    @Test fun aLabPanelRetriedAfterAFailureResendsItsKeyAndTheNextFormGetsANewOne() {
        val path = "$base/lab-panels"
        api.on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on(path, "[]")
            .onMethod(path, "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { LabsScreen(repo, testSession(), preselectMemberId = "mem-1") }
        fun fillAndSave() {
            compose.awaitText("Add lab panel")
            compose.onNodeWithText("Add lab panel").performClick()
            compose.onNodeWithText("Analyte name").performScrollTo().performTextInput("Custom marker")
            compose.onNodeWithText("Value", substring = false).performScrollTo().performTextInput("6.8")
            compose.onNodeWithText("Save results").performClick()
        }
        fillAndSave()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST",
            """{"id":"panel-new","member_id":"mem-1","panel_type":"custom","panel_name":"Test panel","collected_on":"2026-09-08","results":[]}""",
            statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Save results").fetchSemanticsNodes().isEmpty() }
        val first = api.assertOneCreateKey(path)

        fillAndSave()
        compose.waitUntilShowing(10_000) { api.createKeys(path).size == 3 }
        assertNotEquals(first, api.createKeys(path).last())
    }

    /** The condition hub's screening dialog closed whether or not its create landed, so a failed
     *  schedule was lost with no way to retry it. It now stays open with the error, and its retry
     *  re-sends the dialog's key. */
    @Test fun aHubScreeningScheduleThatFailsStaysOpenAndItsRetryResendsItsKey() {
        val record = RecordOut("rec-t2d", "mem-1", "condition", occurred_on = "2020-01-01", title = "Type 2 diabetes")
        api.on("$base/records", gson.toJson(listOf(record)))
            .onMethod(events, "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(heightDp = 900) { HubTestPanels(repo, testSession(), recordId = "rec-t2d") }
        compose.awaitText("Diabetic eye screening")
        compose.onAllNodes(hasText("Schedule", substring = false) and hasClickAction()).onFirst().performScrollTo().performClick()
        compose.onNodeWithText("Date", substring = false).performTouchInput { click() }
        compose.onNodeWithContentDescription("Switch to text input mode").performClick()
        compose.onNode(hasSetTextAction()).performTextInput("01012099")
        compose.onNodeWithText("OK").performClick()
        val schedule = hasText("Schedule", substring = false) and hasAnyAncestor(isDialog())
        compose.onNode(schedule).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText(fmtDate("2099-01-01")).assertExists()
        api.onMethod(events, "POST",
            """{"id":"e1","member_id":"mem-1","event_type":"screening","scheduled_for":"2099-01-01","status":"scheduled","title":"Diabetic eye screening"}""",
            statusCode = 201)
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntilShowing(20_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        api.assertOneCreateKey(events)
    }

    @Test fun aHubCheckinReminderSwitchedOnAgainAfterAFailureResendsItsKeyAndTheNextGetsANewOne() {
        val record = RecordOut("rec-pots", "mem-1", "condition", occurred_on = "2023-05-01", title = "Postural orthostatic tachycardia (POTS)")
        val reminder = """{"id":"e1","member_id":"mem-1","event_type":"checkin","scheduled_for":"2026-09-24","scheduled_time":"20:00","status":"scheduled","title":"Daily check-in"}"""
        api.on("$base/records", gson.toJson(listOf(record)))
            .on("$base/condition-pack-catalog", """{"packs":[{"key":"pots","label":"POTS","symptom_kinds":["pots_flare"],"checkin_fields":[{"key":"stress","label":"Stress","kind":"scale"}],"features":[],"lag_days":[1],"min_attacks":8,"analysis_mode":"case_crossover","disclaimer":"Associations only, never a cause."}]}""")
            .on("$base/members/mem-1/trigger-analysis", """{"pack":"pots","status":"locked","attacks_logged":0,"attacks_needed":8,"window_days":180,"findings":[]}""")
            .on("$base/members/mem-1/orthostatic-summary", """{"count":0,"threshold":30,"trend":[]}""")
            .onMethod(events, "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(heightDp = 900) { HubTestPanels(repo, testSession(), recordId = "rec-pots") }
        compose.awaitText("Remind me to check in daily")
        val switch = isToggleable() and hasAnySibling(hasText("Remind me to check in daily"))
        fun toggle() {
            compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onAllNodes(switch).onLast().performScrollTo().performClick()
        }
        val reads = { api.requests.count { it == "GET $events" } }
        var seen = reads()
        toggle()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 1 }
        // A failed switch says so (web TriggersPanel parity) and stays off — never silence.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onAllNodes(switch).onLast().assertIsOff()
        api.onMethod(events, "POST", reminder, statusCode = 201).on(events, "[$reminder]")
        seen = reads()
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { reads() > seen }
        compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isOn()).fetchSemanticsNodes().isNotEmpty() }
        compose.waitUntilShowing(10_000) { compose.countOf(KEYED_WRITE_UNKNOWN) == 0 }
        val first = api.assertOneCreateKey(events)

        api.onMethod("$events/e1", "DELETE", "", statusCode = 204).on(events, "[]")
        toggle()
        compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isOff()).fetchSemanticsNodes().isNotEmpty() }
        toggle()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 3 }
        assertNotEquals(first, api.createKeys(events).last())
    }

    /** The server committed the create but its answer was lost, so the switch shows the reminder
     *  on re-read without the key having rotated. Clearing it is a landed delete the user has seen,
     *  so switching it on again is a NEW reminder: replaying the first create's key would answer
     *  with the deleted reminder's receipt and leave the person with none. */
    @Test fun aHubReminderClearedAfterALostCreateGetsANewKey() {
        val record = RecordOut("rec-pots", "mem-1", "condition", occurred_on = "2023-05-01", title = "Postural orthostatic tachycardia (POTS)")
        val reminder = """{"id":"e1","member_id":"mem-1","event_type":"checkin","scheduled_for":"2026-09-24","scheduled_time":"20:00","status":"scheduled","title":"Daily check-in"}"""
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun createEvent(familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?): EventOut =
                    lost { raw.createEvent(familyId, body, idempotencyKey).also { api.on(events, "[$reminder]") } }
            }
        }
        api.on("$base/records", gson.toJson(listOf(record)))
            .on("$base/condition-pack-catalog", """{"packs":[{"key":"pots","label":"POTS","symptom_kinds":["pots_flare"],"checkin_fields":[{"key":"stress","label":"Stress","kind":"scale"}],"features":[],"lag_days":[1],"min_attacks":8,"analysis_mode":"case_crossover","disclaimer":"Associations only, never a cause."}]}""")
            .on("$base/members/mem-1/trigger-analysis", """{"pack":"pots","status":"locked","attacks_logged":0,"attacks_needed":8,"window_days":180,"findings":[]}""")
            .on("$base/members/mem-1/orthostatic-summary", """{"count":0,"threshold":30,"trend":[]}""")
            .onMethod(events, "POST", reminder, statusCode = 201)
            .onMethod("$events/e1", "DELETE", "", statusCode = 204)
        compose.renderScreen(heightDp = 900) { HubTestPanels(repo, testSession(), recordId = "rec-pots") }
        compose.awaitText("Remind me to check in daily")
        val switch = isToggleable() and hasAnySibling(hasText("Remind me to check in daily"))
        fun toggle() {
            compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
            compose.onAllNodes(switch).onLast().performScrollTo().performClick()
        }
        toggle()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onAllNodes(switch).onLast().assertIsNotEnabled()
        compose.onNodeWithText("Retry").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isOn()).fetchSemanticsNodes().isNotEmpty() }

        api.on(events, "[]")
        toggle()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "DELETE $events/e1" } == 1 }
        compose.waitUntilShowing(10_000) { compose.onAllNodes(switch and isOff()).fetchSemanticsNodes().isNotEmpty() }
        toggle()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 3 }
        val sent = api.createKeys(events)
        assertEquals(sent[0], sent[1])
        assertNotEquals("a reminder set after one was cleared must not replay it: $sent", sent[1], sent[2])
    }

    // --- assessment reminders --------------------------------------------------------------

    private fun questionnaire(key: String, name: String, short: String) =
        QuestionnaireDefOut(key, name, short, "mental_health", "Symptoms", "Choose one answer.",
            disclaimer = "Screening aid", citation = short, max_score = 3,
            bands = listOf(QuestionnaireBandOut(0, 3, "Example band", "none")),
            questions = listOf(QuestionnaireQuestionOut("q1", "One question", listOf(QuestionnaireOptionOut("Selected answer", 3)))))

    private fun openAssessmentReminders(repo: DossierMDRepository) {
        val catalog = QuestionnaireCatalogOut(
            listOf(questionnaire("phq9", "Depression questionnaire", "PHQ-9"), questionnaire("gad7", "Anxiety questionnaire", "GAD-7")),
            CrisisResourcesOut("GB", emptyList(), "https://findahelpline.com", "Call emergency services in an emergency."),
        )
        api.on("$base/assessments", "[]").on("$base/questionnaire-catalog", gson.toJson(catalog))
        compose.renderScreen { AssessmentsScreen(repo, testSession()) }
        compose.awaitText("Reminders")
        compose.waitUntilShowing(10_000) { compose.onAllNodes(hasText("Reminders") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Reminders").performClick()
        compose.awaitText("Depression questionnaire")
    }

    private val assessmentEvent =
        """{"id":"e1","member_id":"mem-1","event_type":"assessment","scheduled_for":"2026-12-24","status":"scheduled","title":"Take GAD-7"}"""

    /** Every questionnaire in the reminders dialog used to share ONE key, and a receipt matches on
     *  the endpoint only: after a lost answer for the PHQ-9, scheduling the GAD-7 replayed the
     *  PHQ-9's reminder as a 201 and the GAD-7 reminder was never made. */
    @Test fun aLostAssessmentReminderLocksQuestionnaireUntilTheOriginalIsConfirmed() {
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun createEvent(familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?): EventOut =
                    lost { raw.createEvent(familyId, body, idempotencyKey) }
            }
        }
        api.onMethod(events, "POST", assessmentEvent, statusCode = 201)
        openAssessmentReminders(repo)
        compose.onNodeWithText("Depression questionnaire").performClick()
        compose.onNodeWithText("Every 3 months").performClick()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("← Choose a different questionnaire").assertIsNotEnabled()
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 2 }
        api.assertOneCreateKey(events)
    }

    /** A reminder that hit the form deadline may have landed. The dialog must say so, not "Could
     *  not save reminder… Try again" — that invites the second reminder. */
    @Test fun aTimedOutAssessmentReminderSaysItMayHaveSaved() {
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun createEvent(familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?): EventOut {
                    raw.createEvent(familyId, body, idempotencyKey)
                    awaitCancellation()
                }
            }
        }
        api.onMethod(events, "POST", assessmentEvent, statusCode = 201)
        openAssessmentReminders(repo)
        compose.onNodeWithText("Depression questionnaire").performClick()
        compose.onNodeWithText("Every 3 months").performClick()
        compose.waitUntilShowing(10_000) { api.createKeys(events).size == 1 }
        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS + 2_000)
        compose.waitUntilShowing(10_000) { compose.countOf(KEYED_WRITE_UNKNOWN) > 0 }
        assertFalse("a deadline is not proof the reminder failed", compose.countOf("Could not save reminder") > 0)
    }

    // --- invitations -----------------------------------------------------------------------

    private val invites = "units/$FAMILY_ID/invitations"
    private fun invite(token: String?) =
        """{"id":"inv-1","family_id":"$FAMILY_ID","email":"maya@example.com","role":"member","status":"pending","created_at":"2026-09-24T08:00:00Z","expires_at":"2026-10-01T08:00:00Z","token":${token?.let { "\"$it\"" } ?: "null"}}"""

    private fun openUsers(repo: DossierMDRepository) {
        api.on("$base/memberships", """[{"user_id":"user-1","email":"robert@example.com","display_name":"Robert Ellison","role":"owner","is_self":true,"member_id":"mem-1"}]""")
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Robert Ellison (you)")
    }

    /** A replayed invite answers with `token: null` — only its hash is stored — so the Users page
     *  says where it went and points at Resend, and offers no token it does not have. */
    @Test fun anInviteRetriedAfterALostResponseResendsItsKeyAndAReplayPointsAtResend() {
        val repo = repository { raw ->
            object : ApiService by raw {
                override suspend fun inviteMember(familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?, stepUpToken: String?): InvitationOut =
                    lost { raw.inviteMember(familyId, body, idempotencyKey) }
            }
        }
        api.on(invites, "[]").onMethod(invites, "POST", invite(null), statusCode = 201)
        openUsers(repo)
        compose.onNodeWithText("Invite", substring = false).performClick()
        compose.awaitText("Invite someone")
        compose.onNodeWithText("Email").performTextInput("maya@example.com")
        compose.onNodeWithText("Send invite").performClick()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $invites" } == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Retry").performClick()
        // The shared invite result (ui/Invites.kt) names the address the server holds and offers
        // no link it does not have.
        compose.awaitText("The invite for maya@example.com was already created. Use Resend under Users for a fresh link.")
        compose.onNodeWithText("Invite someone").assertDoesNotExist()
        compose.onNodeWithText("Copy link").assertDoesNotExist()
        api.assertOneCreateKey(invites)
    }

    /** Resend mints a fresh token and returns it once: it is the one way to a link for an invite
     *  whose create was answered by a replay, so it must not be thrown away. */
    @Test fun resendShowsTheFreshTokenItWasGiven() {
        api.on(invites, "[${invite(null)}]").onMethod("$invites/inv-1/resend", "POST", invite("fresh-token"))
        openUsers(api.repository())
        compose.awaitText("maya@example.com")
        compose.onNodeWithText("maya@example.com").performClick()
        compose.awaitText("Resend")
        compose.onNodeWithText("Resend").performClick()
        // The fresh link opens straight away in the shared invite result.
        compose.awaitText("Invite created")
        compose.awaitText("accept-invite#token=fresh-token")
        compose.onNodeWithText("Copy link").assertExists()
    }

    // --- document uploads -----------------------------------------------------------------------

    private fun uploadFile(name: String) =
        File.createTempFile(name, ".pdf", RuntimeEnvironment.getApplication().cacheDir)
            .apply { writeText("fixture bytes $name") }
            .also { files += it }

    /** Every picker answers with whatever [next] holds when it is launched. */
    private class Picker(var next: Uri) : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(
                requestCode: Int,
                contract: ActivityResultContract<I, O>,
                input: I,
                options: ActivityOptionsCompat?,
            ) {
                dispatchResult(requestCode, next)
            }
        }
    }

    private val uploaded = """[{"id":"doc-1","member_id":"mem-1","filename":"letter.pdf","content_type":"application/pdf","document_type":"other"}]"""

    private fun openDocuments(picker: Picker) {
        api.on("$base/documents", "[]").on("$base/collections", "[]").on("$base/records", "[]")
            .onMethod("$base/documents", "POST", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) {
                DocumentsScreen(vm, testSession(), onOpenCollection = {})
            }
        }
        compose.awaitText("Choose a file")
    }

    /** The sheet's primary action once a file is picked. (The sheet is a bottom sheet, not a
     *  dialog, and an empty library has no footer "Upload" behind it.) */
    private val uploadButton = hasText("Upload", substring = false) and hasClickAction()

    private fun awaitSheetClosed() =
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Add a document").fetchSemanticsNodes().isEmpty() }

    private fun pickAndUpload() {
        compose.onAllNodesWithText("Choose a file").onFirst().performScrollTo().performClick()
        compose.awaitText("Add a document")
        compose.onNode(hasText("Choose file", substring = false) and hasClickAction()).performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodes(uploadButton and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(uploadButton).performClick()
    }

    @Test fun aDocumentUploadRetriedAfterAFailureResendsItsKeyAndTheNextSheetGetsANewOne() {
        val path = "$base/documents"
        openDocuments(Picker(Uri.fromFile(uploadFile("letter"))))
        pickAndUpload()
        // A lost answer locks the sheet on its frozen upload; Retry (not Upload) resends it under its key.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST", uploaded, statusCode = 201)
        compose.retryUnknownWrite()
        awaitSheetClosed()
        val first = api.assertOneCreateKey(path)

        compose.awaitText("Choose a file")
        pickAndUpload()
        compose.waitUntilShowing(10_000) { api.createKeys(path).size == 3 }
        assertNotEquals(first, api.createKeys(path).last())
    }

    /** Replaying the first file's receipt would report the second file as uploaded while only the
     *  first was stored, so a different file must never ride the first file's key. A lost answer
     *  now locks the sheet on its frozen bytes: another file cannot be chosen, and neither Upload
     *  nor "Choose another" sends anything - only Retry resends the first file, under its key. */
    @Test fun aLostUploadLocksTheSheetSoAnotherFileCannotRideTheFirstFilesKey() {
        val path = "$base/documents"
        val picker = Picker(Uri.fromFile(uploadFile("letter")))
        openDocuments(picker)
        pickAndUpload()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        picker.next = Uri.fromFile(uploadFile("scan"))
        compose.onNodeWithText("Choose another").assertIsNotEnabled()
        compose.onNode(uploadButton).assertIsNotEnabled()
        assertEquals("nothing is sent behind the lost upload", 1, api.requests.count { it == "POST $path" })
        api.onMethod(path, "POST", uploaded, statusCode = 201)
        compose.retryUnknownWrite()
        awaitSheetClosed()
        val sent = api.createKeys(path)
        assertEquals("the lost upload and its retry are the only sends", 2, sent.size)
        assertEquals("a retry replays the first file's key", sent[0], sent[1])
    }

    @Test fun anOnboardingUploadRetriedAfterAFailureResendsItsKey() {
        val path = "$base/documents"
        val picker = Picker(Uri.fromFile(uploadFile("letter")))
        api.onMethod(path, "POST", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap()).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) {
                GettingStartedCard(vm, session, true, listOf(self), emptyList(), emptyList(), emptyList())
            }
        }
        // Profile, person, record and reading come first.
        repeat(4) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("Choose a file")
        compose.onNodeWithText("Choose a file").performScrollTo().performClick()
        compose.awaitText("File selected")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        api.onMethod(path, "POST", uploaded, statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $path" } == 2 }
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN, substring = true).fetchSemanticsNodes().isEmpty() }
        api.assertOneCreateKey(path)
    }

    // --- round 2: the setup wizard's catalogue typeahead and its final button -----------------

    private fun onboardingHost(picker: Picker? = null, usage: com.dossiermd.data.UsageOut? = null) {
        val vm = testViewModel(api.repository())
        val session = testSession(onboarding = emptyMap(), usage = usage).let { it.copy(me = it.me.copy(disclaimer_acknowledged_at = "2026-09-08T08:00:00Z")) }
        val self = MemberDto("mem-1", "Robert Ellison", is_self = true)
        compose.renderScreen {
            val card = @androidx.compose.runtime.Composable { GettingStartedCard(vm, session, true, listOf(self), emptyList(), emptyList(), emptyList()) }
            if (picker != null) CompositionLocalProvider(LocalActivityResultRegistryOwner provides picker) { card() } else card()
        }
    }

    @Test fun theRecordStepOffersCatalogueConditionsAndStoresTheChosenCode() {
        api.on("$base/condition-catalog", """{"concepts":[{"label":"Asthma","icd10":"J45","snomed":"195967001","loinc":"","category":"Condition"}]}""")
            .onMethod("$base/records", "POST", """{"id":"r1","member_id":"mem-1","record_type":"condition","title":"Asthma"}""", statusCode = 201)
        onboardingHost(usage = com.dossiermd.data.UsageOut(preferred_taxonomy = "icd10"))
        repeat(2) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performTextInput("asth")
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("ICD-10 J45", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("ICD-10 J45", substring = true).performScrollTo().performClick()
        compose.awaitText("Coded as ICD10 J45")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/records" } }
        val body = api.requestBodies.first { it.first == "POST" && it.second == "$base/records" }.third
        assertTrue(body, body.contains("\"code\":\"J45\"") && body.contains("\"code_system\":\"icd10\"") && body.contains("\"code_display\":\"Asthma\""))
    }

    @Test fun changingTheTypeDropsAPickedTermSoItsCodeNeverRidesOntoAnotherType() {
        api.on("$base/condition-catalog", """{"concepts":[{"label":"Asthma","icd10":"J45","snomed":"195967001","loinc":"","category":"Condition"}]}""")
            .onMethod("$base/records", "POST", """{"id":"r1","member_id":"mem-1","record_type":"allergy","title":"Asthma"}""", statusCode = 201)
        onboardingHost(usage = com.dossiermd.data.UsageOut(preferred_taxonomy = "icd10"))
        repeat(2) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performTextInput("asth")
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("ICD-10 J45", substring = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("ICD-10 J45", substring = true).performScrollTo().performClick()
        compose.awaitText("Coded as ICD10 J45")
        compose.onNodeWithText("Allergy").performScrollTo().performClick()
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/records" } }
        val body = api.requestBodies.first { it.first == "POST" && it.second == "$base/records" }.third
        assertTrue(body, body.contains("\"record_type\":\"allergy\"") && !body.contains("\"code\""))
    }

    @Test fun aTermNotInTheCatalogueStillSavesAsFreeText() {
        api.on("$base/condition-catalog", """{"concepts":[]}""")
            .onMethod("$base/records", "POST", """{"id":"r1","member_id":"mem-1","record_type":"condition","title":"My rare thing"}""", statusCode = 201)
        onboardingHost(usage = com.dossiermd.data.UsageOut(preferred_taxonomy = "icd10"))
        repeat(2) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("What is it? (e.g. Asthma)")
        compose.onNodeWithText("What is it? (e.g. Asthma)").performTextInput("My rare thing")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/records" } }
        val body = api.requestBodies.first { it.first == "POST" && it.second == "$base/records" }.third
        assertFalse(body, body.contains("\"code\""))
    }

    @Test fun savingAChosenFileInTheDocumentStepUploadsItExactlyOnce() {
        val path = "$base/documents"
        val picker = Picker(Uri.fromFile(uploadFile("letter")))
        api.onMethod(path, "POST", uploaded, statusCode = 201).onMethod("me", "PATCH", "{}")
        onboardingHost(picker)
        repeat(4) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("Choose a file")
        compose.onNodeWithText("Choose a file").performScrollTo().performClick()
        compose.awaitText("File selected")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.count { it == "POST $path" } == 1 }
        assertEquals("the chosen file is uploaded exactly once", 1, api.requests.count { it == "POST $path" })
        // The upload leads on to the goal gate; it does not finish the wizard.
        compose.awaitText(GOAL_GATE_TITLE)
        assertTrue("the wizard is not marked done by the upload", api.requests.none { it.startsWith("PATCH") })
    }

    @Test fun aFailedUploadKeepsTheStepOpenNeverMarksItDoneAndSkippingOverTheFileAsksFirst() {
        val path = "$base/documents"
        val picker = Picker(Uri.fromFile(uploadFile("letter")))
        api.onMethod(path, "POST", "{}", statusCode = 503)
        onboardingHost(picker)
        repeat(4) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("Choose a file")
        compose.onNodeWithText("Choose a file").performScrollTo().performClick()
        compose.awaitText("File selected")
        compose.onNodeWithText("Save").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("File selected").assertExists()
        assertTrue("the wizard is not marked done on failure", api.requests.none { it.startsWith("PATCH") })
        // A chosen file is typed input: Skip step does not silently drop it.
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(DISCARD_TITLE)
        compose.onNodeWithText(DISCARD_KEEP).performClick()
        compose.onNodeWithText("File selected").assertExists()
    }

    @Test fun withNoFileChosenTheDocumentStepSkipsAndTheRunEndsAtTheRecap() {
        val path = "$base/documents"
        api.onMethod("me", "PATCH", "{}")
        onboardingHost()
        repeat(4) { compose.onNodeWithText("Skip step").performClick() }
        compose.awaitText("Choose a file")
        compose.onNodeWithText("Skip step").performScrollTo().performClick()
        compose.awaitText(GOAL_GATE_TITLE)
        compose.onNodeWithText("Next").performScrollTo().performClick()
        compose.awaitText(RECAP_NOTHING_SAVED)
        compose.onNodeWithText("Finish").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { api.requests.any { it.startsWith("PATCH") } }
        assertEquals(0, api.requests.count { it == "POST $path" })
    }
}

private const val HUB_REMINDER_ERROR = "Couldn't update the reminder."
