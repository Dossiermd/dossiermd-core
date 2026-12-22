package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Travel health's two one-tap writes (record a vaccine, add a prophylactic medication) used to
 * be fire-and-forget: a failed POST left the row exactly as it was with no word to
 * the user. Each row now owns a write state — busy label, error under the row, the action kept
 * available for a retry, and a receipt once the server has it.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TravelWriteRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val catalog = """{"disclaimer":"Talk to a travel clinic before you go.","destinations":[
        {"key":"ke","name":"Kenya","region":"Africa",
         "vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":"Certificate checked at the border"}],
         "medications":[{"name":"Atovaquone-proguanil","category":"malaria","note":"Start one to two days before travel"}],
         "advice":["Use insect repellent after dusk"]}]}"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi().strict()
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/travel-catalog", catalog)
            .on("$base/immunizations", "[]")
    }

    @After fun teardown() {
        try { api.assertNoUnmatchedRequests() } finally { api.stop(); ActivePerson.memberId = null }
    }

    private fun render() {
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession(), preselectMemberId = "mem-1") }
        compose.awaitText("Yellow fever")
    }

    @Test fun failedVaccineRecordKeepsTheRowActionableAndSaysSo() {
        api.onMethod("$base/immunizations", "POST", "{}", statusCode = 500)
        render()
        compose.onNodeWithText("Record", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Record", substring = false).assertExists()
        compose.onNodeWithText("Recorded", substring = false).assertDoesNotExist()
        compose.capture("travel-record-failed")

        api.onMethod("$base/immunizations", "POST",
            """{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}""", statusCode = 201)
        api.on("$base/immunizations", """[{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}]""")
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Recorded")
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).assertDoesNotExist()
        val posts = api.requestBodies.filter { it.first == "POST" && it.second == "$base/immunizations" }
        Assert.assertEquals(2, posts.size)
        val body = JsonParser.parseString(posts.last().third).asJsonObject
        Assert.assertEquals("yf", body["vaccine_code"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
    }

    // TWIN: Swift testClinicalTravelRecoveryNamesTheOriginalPersonAndVaccine.
    @Test fun recoveryNamesTheOriginalPersonAfterPersonSwitch() {
        api.on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Other person"}]""")
        api.onMethod("$base/immunizations", "POST", "{}", statusCode = 500)
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession()) }
        compose.awaitText("Yellow fever")
        compose.onNodeWithText("Record", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.onNodeWithText("Robert Ellison · Yellow fever").assertExists()
        compose.onNodeWithText("Other person · Yellow fever").assertDoesNotExist()
        Assert.assertEquals(1, api.requestBodies.count { it.first == "POST" && it.second == "$base/immunizations" })
    }

    // T167: `load` keeps the previous record ([] — nothing recorded) on screen while the post-record
    // re-read is in flight, and the row had just taken a FRESH create key — so on a slow link a
    // live "Record" came back and a second tap filed a second dose that no key could dedupe.
    @Test fun aRecordedVaccineIsNotOfferedAgainWhileTheListReReads() {
        api.onMethod("$base/immunizations", "POST",
            """{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}""",
            statusCode = 201, bodyDelayMs = 0) // explicit: a POST otherwise inherits the GET's stall
        render()
        // The re-read after the record stalls (well inside the read deadline).
        api.on("$base/immunizations", "[]", bodyDelayMs = 15_000)
        compose.onNodeWithText("Record", substring = false).performClick()
        compose.awaitText("Recorded")
        compose.onNodeWithText("Record", substring = false).assertDoesNotExist()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/immunizations" })
    }

    @Test fun failedProphylaxisAddKeepsTheRowActionableAndSaysSo() {
        api.onMethod("$base/supplements", "POST", "{}", statusCode = 500)
        render()
        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        // The add is a keyed write, so a 5xx answer is unconfirmed — the row says so
        // and offers Retry of the SAME frozen add (its old "Couldn't add this medication." copy is gone).
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Add", substring = false).assertIsNotEnabled()

        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""",
            statusCode = 201)
        compose.onNodeWithText("Retry", substring = false).performScrollTo().performClick()
        compose.awaitText("Added")
        compose.onNodeWithText("Add", substring = false).assertDoesNotExist()
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).assertDoesNotExist()
        Assert.assertEquals(2, api.requests.count { it == "POST $base/supplements" })
        val keys = api.createKeys("$base/supplements")
        Assert.assertEquals("Retry resends the same key", keys.first(), keys.last())
        val body = JsonParser.parseString(api.requestBodies.last { it.second == "$base/supplements" }.third).asJsonObject
        Assert.assertEquals("medication", body["kind"].asString)
        Assert.assertEquals("Atovaquone-proguanil", body["name"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
    }

    /**
     * The prophylaxis add never asks "Keep private", so it omits
     * exclude_from_processing, byte-for-byte like web's TravelPage. The server applies the unit's
     * default to an omitted flag (private_egress.creation_private), so prophylaxis is filed with
     * the family default on every client.
     */
    @Test fun prophylaxisAddOmitsTheUnaskedPrivacyFlagLikeWeb() {
        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""",
            statusCode = 201)
        render()
        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        compose.awaitText("Added")
        val body = JsonParser.parseString(api.requestBodies.single { it.first == "POST" && it.second == "$base/supplements" }.third).asJsonObject
        Assert.assertEquals("Atovaquone-proguanil", body["name"].asString)
        Assert.assertFalse("the unasked flag is omitted, as on web", body.has("exclude_from_processing"))
    }

    // TWIN: web TravelPage / iOS TravelScreen: a possible duplicate is reviewed, never added by itself.
    @Test fun prophylaxisTheyAlreadyTakeIsReviewedFirst() {
        api.onMethod("$base/supplements", "POST", """{"detail":{"code":"regimen_duplicate_review_required","message":"Review","member_id":"mem-1","kind":"medication",
            "candidates":[{"id":"s0","member_id":"mem-1","kind":"medication","name":"Atovaquone-proguanil","is_course":false}],"review_version":"v1"}}""", statusCode = 409)
        render()
        compose.onNodeWithText("Add", substring = false).performScrollTo().performClick()
        compose.awaitText("You already have Atovaquone-proguanil. Add another?")
        api.onMethod("$base/supplements", "POST",
            """{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Atovaquone-proguanil","frequency":"daily","target_per_day":1}""", statusCode = 201)
        compose.onNodeWithText("Add another", substring = false).performClick()
        compose.awaitText("Added")
        val bodies = api.requestBodies.filter { it.first == "POST" && it.second == "$base/supplements" }.map { JsonParser.parseString(it.third).asJsonObject }
        Assert.assertEquals(listOf(false, true), bodies.map { it.has("confirm_duplicate") })
    }
}
