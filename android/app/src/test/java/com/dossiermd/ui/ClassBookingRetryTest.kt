package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.health.HealthConnectManager
import com.google.gson.Gson
import okhttp3.mockwebserver.*
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import retrofit2.Retrofit
import retrofit2.converter.gson.GsonConverterFactory
import java.util.concurrent.CopyOnWriteArrayList
import java.util.concurrent.TimeUnit

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class ClassBookingRetryTest {
    @get:Rule val compose = createComposeRule()
    private val gson = Gson()
    private lateinit var server: MockWebServer
    private val posts = CopyOnWriteArrayList<EventCreate>()
    private val committed = java.util.concurrent.ConcurrentHashMap<String, EventCreate>()
    /** (member, Idempotency-Key) of every booking POST, in send order. */
    private val keys = CopyOnWriteArrayList<Pair<String, String?>>()
    @Volatile private var failMember = "mem-2"
    @Volatile private var failureStatus = 503
    @Volatile private var delay = 0L
    /** Every booking POST answers its headers and then trickles its body for as long as the test
     *  runs — the network [TricklingServer] models, which no socket timeout ever ends. */
    @Volatile private var trickle = false
    @Volatile private var invalidRecurrenceMember: String? = null
    @Before fun setup() {
        // These fixtures start without a resumable workout; editor tests persist drafts.
        kotlinx.coroutines.runBlocking {
            val context = org.robolectric.RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        ActivePerson.memberId = "mem-1"
        server = MockWebServer()
        server.dispatcher = object : Dispatcher() {
            override fun dispatch(request: RecordedRequest): MockResponse {
                val path = request.path.orEmpty().substringBefore('?')
                if (request.method == "POST" && path.endsWith("/events")) {
                    val body = gson.fromJson(request.body.readUtf8(), EventCreate::class.java)
                    posts += body
                    keys += body.member_id to request.getHeader("Idempotency-Key")
                    if (body.member_id == invalidRecurrenceMember && body.recurrence_interval == 0) {
                        return MockResponse().setResponseCode(422).setHeader("Content-Type", "application/json")
                            .setBody("""{"detail":"recurrence_interval must be positive"}""")
                    }
                    if (body.member_id == failMember && failureStatus in listOf(404, 409)) {
                        return MockResponse().setResponseCode(failureStatus).setHeader("Content-Type", "application/json").setBody("{}")
                    }
                    committed.putIfAbsent(request.getHeader("Idempotency-Key") ?: "unkeyed-${posts.size}", body)
                    if (trickle) return MockResponse().setHeader("Content-Type", "application/json")
                        .setBody(okio.Buffer().write(ByteArray(1 shl 20) { ' '.code.toByte() }))
                        .throttleBody(16, 100, TimeUnit.MILLISECONDS)
                    return MockResponse().setResponseCode(if (body.member_id == failMember) failureStatus else 200)
                        .setBodyDelay(delay, TimeUnit.MILLISECONDS)
                        .setBody(gson.toJson(EventOut("event-${body.member_id}", body.member_id,
                            event_type = body.event_type, scheduled_for = body.scheduled_for,
                            status = "scheduled", title = body.title)))
                }
                val body = when {
                    path.endsWith("/members") -> """[{"id":"mem-1","display_name":"Maya"},{"id":"mem-2","display_name":"Robert"}]"""
                    path.endsWith("/workout-goal") -> gson.toJson(WorkoutGoalOut("mem-1"))
                    else -> "[]"
                }
                return MockResponse().setBody(body)
            }
        }
        server.start()
    }
    @After fun cleanup() { server.shutdown(); ActivePerson.memberId = null }
    private fun mountExercise() {
        val context = RuntimeEnvironment.getApplication()
        val api = Retrofit.Builder().baseUrl(server.url("/")).addConverterFactory(GsonConverterFactory.create(AppGson)).build().create(ApiService::class.java)
        val repo = DossierMDRepository(api, TokenStore(context), HealthConnectManager(context))
        compose.renderScreen { ExerciseScreen(repo, testSession(), view = "classes") }
        compose.awaitText("Book a class")
    }
    private fun openBooking(multiple: Boolean, interval: String? = null) {
        mountExercise()
        compose.onNodeWithText("Book a class").performScrollTo().performClick()
        compose.awaitText("Add event")
        if (multiple) compose.onNode(hasText("Robert") and hasAnyAncestor(isDialog())).performClick()
        compose.onNodeWithText("Title", substring = false).performScrollTo().performTextInput("Evening pilates")
        if (interval != null) compose.onNodeWithText("Every N (blank = no repeat)").performScrollTo().performTextReplacement(interval)
        compose.onNodeWithText("Save", substring = false).performClick()
    }

    @Test fun bookingIsInitiallyHiddenAndDraftSurvivesDismissal() {
        mountExercise()
        compose.onNodeWithText("Add event", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Book a class").performScrollTo().performClick()
        compose.onNodeWithText("Title", substring = false).performScrollTo().performTextInput("Retained class")
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Add event", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Book a class").performScrollTo().performClick()
        compose.onNodeWithText("Title", substring = false).assertTextContains("Retained class")
        Assert.assertTrue(posts.isEmpty())
    }

    private fun correctRecurrence(member: String) {
        invalidRecurrenceMember = member; failMember = ""
        openBooking(true, interval = "0")
        compose.awaitText("recurrence_interval must be positive")
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        val refusedIndex = posts.indexOfFirst { it.member_id == member }
        val refused = posts[refusedIndex]
        val refusedKey = keys[refusedIndex].second
        compose.onNodeWithText("Every N (blank = no repeat)").assertIsEnabled().performScrollTo().performTextReplacement("2")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(3, posts.size)
        val retries = posts.indices.filter { posts[it].member_id == member }
        Assert.assertEquals(2, retries.size)
        Assert.assertEquals(refused.copy(recurrence_interval = 2), posts[retries.last()])
        Assert.assertEquals(refusedKey, keys[retries.last()].second)
        Assert.assertEquals(2, posts.last().recurrence_interval)
        Assert.assertEquals(2, committed.size)
    }
    @Test fun invalidRecurrenceCanBeCorrectedWithTheOriginalKey() = correctRecurrence("mem-1")
    @Test fun correctingRecurrenceDoesNotResendAcknowledgedChildren() = correctRecurrence("mem-2")

    @Test fun partialFailureRetriesOnlyUnconfirmedMemberWithIdenticalPayload() {
        openBooking(true)
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Title", substring = false).assertIsNotEnabled()
        Assert.assertEquals(listOf("mem-1", "mem-2"), posts.map { it.member_id })
        compose.onNodeWithText("Booked for 1 of 2").assertExists()
        compose.onNodeWithText("Maya: Booked").assertExists()
        compose.onNodeWithText("Robert: Not confirmed").assertExists()
        val failedRequest = posts.last()
        compose.onNodeWithContentDescription("Close").performClick()
        compose.onNodeWithText("Leave form", substring = false).performClick()
        compose.onNodeWithText("Retry", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Book a class").performScrollTo().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertEquals(2, posts.size)
        compose.onNodeWithText("Title", substring = false).assertIsNotEnabled()
        failMember = ""
        delay = 1200
        compose.onNodeWithText("Retry").performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(listOf("mem-1", "mem-2", "mem-2"), posts.map { it.member_id })
        Assert.assertEquals(failedRequest, posts.last())
        Assert.assertEquals(2, committed.size)
        // Each person's booking is its own create with its own key, and the retry re-sends the
        // unconfirmed one's key, so a lost answer replays rather than booking twice.
        val (maya, robert, retry) = keys.map { it.second }
        Assert.assertNotNull(maya)
        Assert.assertNotNull(robert)
        Assert.assertNotEquals(maya, robert)
        Assert.assertEquals(robert, retry)
    }

    @Test fun reviewedRestartKeepsAcknowledgedPeopleAndRefreshesOnlyUnfinishedKeys() {
        failureStatus = 409
        openBooking(true)
        compose.awaitText(KEYED_WRITE_SPENT)
        compose.onNodeWithText("Maya: Booked").assertExists()
        compose.onNodeWithText("Robert: Not confirmed").assertExists()
        compose.onNodeWithText("Start a new entry").performClick()
        compose.onNodeWithText("Start new entry", substring = false).performClick()
        Assert.assertEquals(2, posts.size)
        compose.onNode(hasText("Robert") and hasClickAction()).assertIsNotEnabled()
        failMember = ""
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(listOf("mem-1", "mem-2", "mem-2"), posts.map { it.member_id })
        Assert.assertNotEquals(keys[1].second, keys[2].second)
        Assert.assertEquals(2, committed.size)
    }

    @Test fun totalFailureKeepsRequestAndBusyInitialSaveCannotRepeat() {
        failMember = "mem-1"
        delay = 1200
        openBooking(false)
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        Assert.assertEquals(1, posts.size)
        val original = posts.single()
        failMember = ""
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(listOf(original, original), posts.toList())
        Assert.assertEquals(1, committed.size)
        Assert.assertNotNull(keys.first().second)
        Assert.assertEquals(1, keys.map { it.second }.distinct().size)
    }

    /** A booking the network never answers must not hold the dialog: Close stays disabled while
     *  the POST is in flight (double-submit guard), so an unbounded create kept every exit shut
     *  for as long as the link kept trickling. At the form deadline it lands as "Not confirmed",
     *  Close and Retry are live again, and Retry replays the same Idempotency-Key. */
    @Test fun aBookingThatNeverAnswersFreesCloseAtTheFormDeadline() {
        trickle = true
        openBooking(false)
        compose.waitUntil(10_000) { posts.size == 1 }
        compose.advanceVirtualTime(com.dossiermd.data.offline.OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        compose.onNodeWithText("Saving…", substring = false).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Close").assertIsNotEnabled()

        compose.advanceVirtualTime(4_000)
        compose.waitUntil(10_000) { compose.onAllNodesWithText(KEYED_WRITE_UNKNOWN).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN).assertExists()
        compose.onNodeWithContentDescription("Close").assertIsEnabled()
        compose.onNodeWithText("Retry").assertIsEnabled()

        trickle = false
        failMember = ""
        compose.onNodeWithText("Retry").performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Add event").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, keys.size)
        Assert.assertEquals("the retry replays the unconfirmed booking's key", keys[0].second, keys[1].second)
    }
}
