package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import kotlinx.coroutines.runBlocking
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import okhttp3.mockwebserver.MockResponse
import okhttp3.mockwebserver.SocketPolicy
import org.junit.After
import org.junit.Assert.*
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

/** TWIN: web lib/regimenCreation.test.ts "duplicate review" and RegimenDuplicateReview.test.tsx ↔
 *  iOS RegimenDuplicateReviewTests.swift, with the same bodies. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenDuplicateReviewTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val path = "$base/supplements"
    private val opened = mutableListOf<Triple<String, String, String>>()
    private var savedFor: String? = null

    @Before fun setup() {
        OfflineState.markOnline(); ActivePerson.memberId = "m1"
        api = FakeApi().on("$base/members", """[{"id":"m1","display_name":"Sam Rivera","is_self":true}]""")
            .on("$base/usage", """{"default_private":false}""").on("$base/supplement-intakes", "[]").on("$base/supplement-catalog", "[]")
    }
    @After fun close() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private val ramipril = """{"id":"s1","member_id":"m1","kind":"medication","name":"Ramipril","dose":5.0,"dose_unit":"mg","is_course":false,"started_on":"2026-01-02","ended_on":null}"""
    private fun refusal(code: String, candidates: String = "[$ramipril]", version: String? = "v1", member: String = "m1", kind: String = "medication") =
        """{"detail":{"code":"$code","message":"Review the current regimen entries before continuing.","member_id":"$member","kind":"$kind","candidates":$candidates,"review_version":${version?.let { "\"$it\"" }}}}"""
    private val required = refusal("regimen_duplicate_review_required")
    private fun http(body: String, status: Int = 409, media: String = "application/json") =
        retrofit2.HttpException(retrofit2.Response.error<Any>(status, body.toResponseBody(media.toMediaType())))

    // --- the shared vectors ---

    @Test fun readsTheReviewOnlyFromDossierMDsOwnConflict() {
        val error = http(required)
        assertEquals("v1", duplicateReview(error, "m1", "medication")!!.review_version)
        assertEquals("a second read still sees the body", "Ramipril", duplicateReview(error, "m1", "medication")!!.candidates.single().name)
        listOf(
            http(refusal("regimen_intent_changed")), http(required, status = 422), http(required, media = "text/html"),
            http(refusal("regimen_duplicate_review_required", member = "m2")),
            http(refusal("regimen_duplicate_review_required", kind = "supplement")),
            http(refusal("regimen_duplicate_review_required", candidates = "[]", version = null)),
            java.io.IOException("offline"),
        ).forEach { assertNull("$it", duplicateReview(it, "m1", "medication")) }
        assertTrue(isDuplicateRefusal(http(refusal("regimen_duplicate_review_required", version = null))))
        assertFalse(isDuplicateRefusal(http(refusal("regimen_intent_changed"))))
        val saved = savedRegimenEntry(http("""{"detail":{"code":"regimen_intent_changed","resource_id":"s9","member_id":"m1"}}"""))!!
        assertEquals("s9" to "m1", saved.resource_id to saved.member_id)
        assertNull(savedRegimenEntry(error))
    }

    @Test fun addsAndRemovesTheConfirmationAndNothingElse() {
        val review = duplicateReview(http(required), "m1", "medication")
        val confirmed = confirmingDuplicate("""{"name":"Ramipril","dose":0.0001,"notes":null}""", review)
        assertEquals("""{"name":"Ramipril","dose":0.0001,"notes":null,"confirm_duplicate":true,"review_version":"v1"}""", confirmed)
        assertEquals("""{"name":"Ramipril","dose":0.0001,"notes":null}""", confirmingDuplicate(confirmed, null))
    }

    @Test fun sendsOnceMoreOnlyWhenNoEntryIsLeftToReview() = runBlocking {
        val confirmed = """{"name":"Ramipril","confirm_duplicate":true,"review_version":"v1"}"""
        val bodies = mutableListOf<String>()
        suspend fun send(error: Exception) = sendRegimen(confirmed) { bodies += it; if (bodies.size == 1) throw error; "saved" }
        assertEquals("saved", send(http(refusal("regimen_duplicate_review_changed", candidates = "[]"))))
        assertEquals(listOf(confirmed, """{"name":"Ramipril"}"""), bodies)
        bodies.clear()
        val changed = http(refusal("regimen_duplicate_review_changed"))
        assertSame(changed, runCatching { send(changed) }.exceptionOrNull())
        assertEquals(1, bodies.size)
    }

    @Test fun describesAnEntryWithoutInventingAnAmount() {
        val c = duplicateReview(http(required), "m1", "medication")!!.candidates.single()
        assertEquals("5 mg", candidateAmount(c))
        listOf(null to null, 0.0 to "mg", 5.0 to null, null to "mg").forEach { (dose, unit) ->
            assertEquals(DOSE_NOT_KNOWN, candidateAmount(c.copy(dose = dose, dose_unit = unit)))
        }
        assertEquals("Ramipril 5 mg", candidateTitle(c))
        assertEquals("Ramipril", candidateTitle(c.copy(dose = null, dose_unit = null)))
        val f = { iso: String -> "<$iso>" }
        assertNull(candidateCourse(c, f))
        assertEquals("Course, <2026-01-02> to <2026-01-08>", candidateCourse(c.copy(is_course = true, ended_on = "2026-01-08"), f))
        assertEquals("Course from <2026-01-02>", candidateCourse(c.copy(is_course = true), f))
        assertEquals("Course", candidateCourse(c.copy(is_course = true, started_on = null), f))
    }

    // --- adding ---

    private val title = "You already have Ramipril 5 mg. Add another?"
    private fun json(status: Int, body: String) = MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)
    private val created = """{"id":"s2","member_id":"m1","kind":"medication","active":true,"name":"Ramipril","frequency":"daily","target_per_day":1}"""
    private fun posts(): List<JsonObject> = api.requestBodies.filter { it.first == "POST" && it.second == path }.map { JsonParser.parseString(it.third).asJsonObject }
    private fun answers(vararg replies: MockResponse) {
        var n = 0
        api.onMethodResponse(path, "POST") { replies[minOf(n++, replies.size - 1)] }
    }
    private fun button(text: String) = hasText(text, substring = false) and hasClickAction() and isEnabled()
    private fun tap(text: String) {
        compose.waitUntil(10_000) { compose.onAllNodes(button(text)).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodes(button(text)).onLast().performClick()
    }
    private fun gone(text: String) = compose.waitUntil(10_000) { compose.onAllNodes(hasText(text)).fetchSemanticsNodes().isEmpty() }

    private fun add(people: List<MemberDto> = listOf(MemberDto("m1", "Sam Rivera", is_self = true))) {
        val repo = api.repository(client = okhttp3.OkHttpClient.Builder().retryOnConnectionFailure(false).build())
        compose.renderScreen(heightDp = 1200) {
            var person by remember { mutableStateOf("m1") }
            AddSupplementDialog(repo, FAMILY_ID, person, people, { person = it }, kind = "medication", defaultPrivate = false,
                onAuthorizationError = { false }, onDismiss = {}, onSaved = { savedFor = it },
                onOpenItem = { kind, member, id -> opened += Triple(kind, member, id) })
        }
        tap("Custom")
        compose.onNode(hasText("Name", substring = false) and hasSetTextAction()).performTextInput("Ramipril")
        compose.toggleDoseNotKnown()
        tap("Add medication")
    }

    @Test fun addsAnotherUnderTheSameKeyOnlyAfterATap() {
        answers(json(409, required), json(201, created))
        add()
        compose.awaitText(title)
        compose.awaitText("For Sam Rivera")
        assertEquals("nothing is confirmed by itself", 1, posts().size)
        assertFalse(posts()[0].has("confirm_duplicate"))
        tap("Add another")
        compose.waitUntil(10_000) { savedFor == "m1" }
        val (first, second) = posts()
        assertTrue(second["confirm_duplicate"].asBoolean)
        assertEquals("v1", second["review_version"].asString)
        second.remove("confirm_duplicate"); second.remove("review_version")
        assertEquals(first, second)
        assertEquals(1, api.createKeys(path).toSet().size)
    }

    @Test fun goBackKeepsTheFormAndTheNextSaveIsNotConfirmed() {
        answers(json(409, required), json(201, created))
        add()
        compose.awaitText(title)
        tap("Go back")
        gone(title)
        assertEquals("no error or Retry is left behind", 0, compose.countOf("Retry"))
        compose.onNode(hasText("Name", substring = false) and hasSetTextAction()).performTextReplacement("Ramipril evening")
        assertEquals(1, posts().size)
        tap("Add medication")
        compose.waitUntil(10_000) { savedFor == "m1" }
        assertEquals("Ramipril evening", posts()[1]["name"].asString)
        assertFalse(posts()[1].has("confirm_duplicate"))
    }

    @Test fun aChangedListAsksAgain() {
        val other = ramipril.replace("\"s1\"", "\"s3\"").replace("5.0", "10.0")
        answers(json(409, required), json(409, refusal("regimen_duplicate_review_changed", "[$other]", "v2")), json(201, created))
        add()
        compose.awaitText(title); tap("Add another")
        compose.awaitText("You already have Ramipril 10 mg. Add another?")
        assertEquals(2, posts().size)
        tap("Add another")
        compose.waitUntil(10_000) { savedFor == "m1" }
        assertEquals("v2", posts()[2]["review_version"].asString)
    }

    @Test fun aLostConfirmationIsRetriedWithTheSameBodyAndKey() {
        answers(json(409, required), MockResponse().setSocketPolicy(SocketPolicy.DISCONNECT_AFTER_REQUEST), json(201, created))
        add()
        compose.awaitText(title); tap("Add another")
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        tap("Retry")
        compose.waitUntil(10_000) { savedFor == "m1" }
        assertEquals(posts()[1], posts()[2])
        assertEquals(1, api.createKeys(path).toSet().size)
    }

    @Test fun viewExistingOpensTheExactEntryAndWritesNothing() {
        answers(json(409, required))
        add()
        compose.awaitText(title)
        compose.onNodeWithContentDescription("View existing: Ramipril 5 mg").performClick()
        assertEquals(listOf(Triple("medication", "m1", "s1")), opened)
        assertEquals(1, posts().size)
    }

    @Test fun anUnnamedPersonHoldsTheConfirmation() {
        answers(json(409, required))
        add(people = emptyList())
        compose.awaitText("Person unavailable. Try again.")
        compose.onNode(hasText("Add another", substring = false) and hasClickAction()).assertIsNotEnabled()
    }

    @Test fun anAttemptSavedWithOtherDetailsOffersTheSavedEntry() {
        answers(json(409, """{"detail":{"code":"regimen_intent_changed","resource_id":"s9","member_id":"m1"}}"""))
        add()
        compose.awaitText(REGIMEN_INTENT_CHANGED)
        assertEquals(0, compose.countOf("Retry"))
        tap("View existing")
        assertEquals(listOf(Triple("medication", "m1", "s9")), opened)
    }

    // --- starting again ---

    private val stopped = """{"id":"s4","member_id":"m1","kind":"medication","active":false,"name":"Ramipril","dose":2.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-01-01","ended_on":"2026-02-01"}"""
    private fun patches() = api.requestBodies.filter { it.first == "PATCH" }.map { it.second to JsonParser.parseString(it.third).asJsonObject.toString() }

    private fun openRegimens(item: String, vararg replies: MockResponse) {
        api.on(path, "[$item]")
        var n = 0
        api.onMethodResponse("$path/s4", "PATCH") { replies[minOf(n++, replies.size - 1)] }
        val session = testSession(onboarding = mapOf("welcome" to "done", "supplements" to "done", "medications" to "done"))
        val vm = compose.loggedInTestViewModel(api.repository(), session)
        compose.renderScreen(widthDp = 840, heightDp = 1200) {
            SupplementsScreen(vm, session, kind = "medication", preselectMemberId = "m1", day = LocalDate.of(2026, 9, 7))
        }
        tap("All regimens")
        compose.awaitText("Ramipril")
    }
    private fun tapInDialog(text: String) =
        compose.onAllNodes(button(text) and hasAnyAncestor(isDialog())).onLast().performClick()

    @Test fun aRestartAsksBeforeASecondActiveEntry() {
        val started = json(200, stopped.replace("false", "true"))
        openRegimens(stopped, json(409, required), json(409, required), started)
        val start = regimenVocabulary("medication").start
        tap(start)
        compose.awaitText("Start taking again?")
        assertEquals(listOf("$path/s4" to """{"active":true}"""), patches())
        tap("Go back")
        gone("Start taking again?")
        assertEquals(1, patches().size)

        tap(start)
        compose.awaitText("Start taking again?")
        tapInDialog("Start taking again")
        compose.waitUntil(10_000) { patches().size == 3 }
        assertEquals("""{"active":true,"confirm_duplicate":true,"review_version":"v1"}""", patches()[2].second)
        gone("Start taking again?")
    }

    @Test fun aCourseStartedAgainAsksHowLongAndEndsOnThatDay() {
        val course = stopped.replace("\"ended_on\":\"2026-02-01\"", """"is_course":true,"ended_on":"2026-01-07"""")
        openRegimens(course, json(422, """{"detail":"Not now"}"""), json(409, required), json(200, course.replace("\"active\":false", "\"active\":true")))
        tap(regimenVocabulary("medication").start)
        val length = { compose.onNode(hasSetTextAction() and hasText("Course length (days)")) }
        compose.awaitText("Course length (days)")
        length().assertTextContains("7")
        assertTrue("nothing is sent before the length is confirmed", patches().isEmpty())
        length().performTextReplacement("")
        compose.awaitText(COURSE_DAYS_REQUIRED)
        compose.onNode(hasText("Start taking again", substring = false) and hasClickAction() and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        length().performTextReplacement("10")
        tapInDialog("Start taking again")
        // A refusal is shown in the dialog, over the length as typed.
        compose.waitUntil(10_000) { compose.onAllNodes(hasText("Not now", substring = true) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isNotEmpty() }
        length().assertTextContains("10")
        tapInDialog("Start taking again")
        compose.awaitText("For Sam Rivera")
        tapInDialog("Start taking again")
        compose.waitUntil(10_000) { patches().size == 3 }
        val body = """{"active":true,"ended_on":"${today().let { LocalDate.parse(it).plusDays(9) }}""""
        assertEquals(listOf("$body}", "$body}", """$body,"confirm_duplicate":true,"review_version":"v1"}"""), patches().map { it.second })
        gone("Start taking again?")
    }
}
