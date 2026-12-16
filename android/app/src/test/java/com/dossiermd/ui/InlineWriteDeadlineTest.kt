package com.dossiermd.ui

import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performClick
import androidx.compose.ui.test.performScrollTo
import com.dossiermd.data.ApiService
import com.dossiermd.data.NewbornLogOut
import com.dossiermd.data.NewbornLogUpdate
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.awaitCancellation
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.util.concurrent.atomic.AtomicInteger

/**
 * The two inline writes that go through a non-modal write state with no deadline of its own —
 * Nutrition's water Undo ([NutritionInlineWriteState]) and Newborn's Finish (`NewbornWriteStates`).
 * Neither state bounds its request, and OkHttp's socket timers end neither a DNS black hole nor a
 * trickling link, so a request the network never answered sat on "Saving…" (or a disabled Finish)
 * with no error and no Retry for as long as the link stayed up. Each call site now bounds its own
 * request at [OfflinePolicy.FORM_WRITE_DEADLINE_MS], and the state's catch shows its failure line.
 *
 * The request never answers ([awaitCancellation] — cancellable, so the deadline can end it), and
 * the deadline runs on the composition's virtual clock ([advanceVirtualTime]).
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class InlineWriteDeadlineTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val calls = AtomicInteger()

    @Before fun setup() { OfflineState.markOnline(); ActivePerson.memberId = null; api = FakeApi() }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun present(text: String) = compose.countOf(text) > 0

    @Test fun aWaterDeleteThatNeverAnswersSaysSo() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000}""")
            .on("$base/food-entries", """[{"id":"f1","member_id":"mem-1","logged_on":"2026-08-30","meal":"breakfast","name":"Soup","quantity":1,"source":"manual","nutrients":{"calories":350}}]""")
            .on("$base/usage", """{"nutrition_units":"metric"}""")
            .on("$base/measurements", canonicalReadingsJson("""[{"id":"w1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","value":200,"measured_at":"2026-08-30T08:00:00Z","source":"manual"}]"""))
            .on("$base/meal-presets", """[{"id":"p1","name":"Usual lunch","meal":"lunch","nutrients":{"calories":450}}]""")
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun deleteMeasurement(familyId: String, measurementId: String) {
                calls.incrementAndGet()
                awaitCancellation()
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen { NutritionScreen(vm, testSession(), currentDay = "2026-08-30") }
        compose.awaitText("10% of your daily target")
        compose.onNodeWithText("10% of your daily target").performScrollTo()
        compose.onNodeWithText("Undo", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { calls.get() == 1 }

        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        assertTrue("the delete is still in flight", present("Saving…"))

        compose.advanceVirtualTime(4_000)
        compose.waitUntil(10_000) { !present("Saving…") }
        // The delete was abandoned, not refused: it may still have landed, so the line says the
        // outcome is unknown rather than "you're offline".
        assertTrue("the unknown outcome is shown", present(UNCONFIRMED_WRITE_MESSAGE))
        compose.onNodeWithText("Retry", substring = false).performScrollTo().assertIsEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        assertEquals(1, calls.get())
    }

    @Test fun aNewbornFinishThatNeverAnswersSaysSo() {
        val clock = Instant.parse("2026-08-30T12:00:00Z").toEpochMilli()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
            .on("$base/newborn-logs", """[{"id":"n1","member_id":"mem-1","kind":"nursing","started_at":"2026-08-30T11:45:00Z","side":"left"}]""")
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun updateNewbornLog(familyId: String, logId: String, body: NewbornLogUpdate): NewbornLogOut {
                calls.incrementAndGet()
                awaitCancellation()
            }
        })
        compose.renderScreen { NewbornScreen(repo, testSession(), nowMillis = { clock }) }
        compose.awaitText("Since last feed")
        compose.onNodeWithText("Finish", substring = false).performScrollTo().performClick()
        compose.waitUntil(10_000) { calls.get() == 1 }

        compose.advanceVirtualTime(OfflinePolicy.FORM_WRITE_DEADLINE_MS - 2_000)
        assertTrue("nothing gave up before the deadline", !present("Couldn't finish this session."))

        compose.advanceVirtualTime(4_000)
        compose.waitUntil(10_000) { present("Couldn't finish this session.") }
        assertTrue("Saving… is gone", !present("Saving…"))
        compose.onNodeWithText("Retry", substring = false).performScrollTo().assertIsEnabled()
        assertEquals(1, calls.get())
    }
}
