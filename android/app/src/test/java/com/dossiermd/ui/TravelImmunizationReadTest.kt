package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * Travel health must not offer "Record" for a vaccine until it has read this person's record.
 *
 * `recordedCodes` is empty both while the immunisation read is in flight and after it fails, so
 * every vaccine looked unrecorded with a live Record button — one tap filed a second dose dated
 * today. After the person-scope key every person switch passes through
 * that state for as long as the new read takes, so on a slow link a person who HAS yellow fever
 * recorded was offered it again.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class TravelImmunizationReadTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/travel-catalog", CATALOG)
    }

    @After fun cleanup() {
        api.stop()
        ActivePerson.memberId = null
    }

    private fun render() {
        val repo = api.repository()
        compose.renderScreen { TravelScreen(repo, testSession()) }
    }

    @Test fun aVaccineIsNotOfferedForRecordingWhileTheRecordIsStillBeingRead() {
        api.on("$base/immunizations", """[{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2025-03-01"}]""", bodyDelayMs = 4_000)
        render()
        // The catalogue has answered; Maya's record has not.
        compose.awaitText("Atovaquone-proguanil")
        compose.onNodeWithText("Record", substring = false).assertDoesNotExist()

        compose.awaitText("Recorded")
        compose.onNodeWithText("Record", substring = false).assertDoesNotExist()
    }

    @Test fun aFailedRecordReadDoesNotOfferRecordingAndCanBeRetried() {
        api.on("$base/immunizations", "{}", statusCode = 503)
        render()
        compose.awaitText("Atovaquone-proguanil")
        compose.onNodeWithText("Record", substring = false).assertDoesNotExist()
        compose.awaitText("Couldn't check which vaccines are already recorded")
        compose.onNodeWithText("Record", substring = false).assertDoesNotExist()
        // What the destination requires is still there to read.
        compose.shows("Yellow fever")

        api.on("$base/immunizations", "[]")
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.waitUntilShowing(10_000) {
            compose.onAllNodesWithText("Record", substring = false).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Couldn't check", substring = true).assertDoesNotExist()
    }

    // T146: a record whose response was lost left its error under the row; when another row's
    // record re-read the list and it included this vaccine, the row said "Recorded" with
    // "Couldn't record this vaccine." still beneath it.
    @Test fun aRecordAnsweredLateShowsRecordedWithNoError() {
        api.stop()
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/travel-catalog", TWO_VACCINES)
            .on("$base/immunizations", "[]")
            .onMethod("$base/immunizations", "POST", "{}", statusCode = 500)
        render()
        compose.awaitText("Yellow fever")
        compose.onAllNodesWithText("Record", substring = false)[0].performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)

        // The server did file it. The row keeps its unconfirmed attempt (key and bytes frozen) rather than
        // claiming "Recorded" from a re-read, so the way out is Retry, which replays the same key.
        api.onMethod("$base/immunizations", "POST",
            """{"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}""", statusCode = 201)
        api.on("$base/immunizations", """[
            {"id":"i1","member_id":"mem-1","vaccine_code":"yf","given_on":"2026-09-19"}]""")
        compose.retryUnknownWrite()
        compose.waitUntilShowing(10_000) {
            compose.onAllNodesWithText("Recorded", substring = false).fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).assertDoesNotExist()
    }

    private companion object {
        const val CATALOG = """{"disclaimer":"Talk to a travel clinic before you go.","destinations":[
            {"key":"ke","name":"Kenya","region":"Africa",
             "vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":"Certificate checked at the border"}],
             "medications":[{"name":"Atovaquone-proguanil","category":"malaria","note":"Start one to two days before travel"}],
             "advice":["Use insect repellent after dusk"]}]}"""
        const val TWO_VACCINES = """{"disclaimer":"","destinations":[
            {"key":"ke","name":"Kenya","region":"Africa",
             "vaccines":[{"code":"yf","name":"Yellow fever","requirement":"required","note":""},
                         {"code":"hepa","name":"Hepatitis A","requirement":"recommended","note":""}],
             "medications":[],"advice":[]}]}"""
    }
}
