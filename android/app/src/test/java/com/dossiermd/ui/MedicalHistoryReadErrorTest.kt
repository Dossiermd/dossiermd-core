package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.ApiService
import com.dossiermd.data.FlagResolution
import com.dossiermd.data.LabPanelOut
import com.dossiermd.data.Session
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * A failed events / lab-results / immunisations read is not an empty history. Those three
 * reads feed only the timeline, and their errors were never read: a person whose lab results did
 * not load (offline, server down) was told "No dated history yet" — a false statement about their
 * medical record. The web PersonTimeline names each failed category; this pins the Android twin.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MedicalHistoryReadErrorTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()

    @Before
    fun setup() {
        ActivePerson.memberId = MEMBER_ID
    }

    @After
    fun teardown() {
        ActivePerson.memberId = null
        apis.forEach(FakeApi::stop)
    }

    @Test
    fun aFailedLabResultsReadNamesTheCategoryInsteadOfClaimingNoHistory() {
        val api = installEmptyHistory()
        val repo = api.repository()
        val raw = repo.rawApi
        val labCalls = AtomicInteger(0)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun labPanels(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<LabPanelOut>> {
                if (labCalls.incrementAndGet() == 1) throw IOException("offline")
                return raw.labPanels(familyId, memberId, limit, cursor)
            }
        })
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(repo), session())
        }

        compose.awaitText(LABS_FAILED)
        compose.onNodeWithText(LABS_FAILED, substring = false).assertExists()
        assertEquals(0, compose.countOf(EMPTY_TITLE))

        // The retry re-reads the failed source, so a recovered read clears the error.
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()
        compose.awaitText(EMPTY_TITLE)
        assertEquals(0, compose.countOf(LABS_FAILED))
        assertEquals(2, labCalls.get())
    }

    @Test
    fun aFailedEpisodesReadKeepsTheConditionsAndAllergies() {
        val api = installEmptyHistory()
            .on("families/$FAMILY_ID/records", """[{"id":"a1","member_id":"$MEMBER_ID","record_type":"allergy","title":"Peanuts","details":{"reaction":"Anaphylaxis"}}]""")
            .on("families/$FAMILY_ID/episodes", """{"detail":"Not now"}""", statusCode = 400)
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(api.repository()), session())
        }

        compose.awaitText("We can't tell you about this person's episodes yet — this didn't load. Nothing has been lost.")
        compose.onNodeWithText("Anaphylaxis").assertExists()
        assertEquals(0, compose.countOf("Could not load medical history. Please try again."))
    }

    @Test
    fun everySourceReadLandedEmptyShowsNoDatedHistory() {
        val api = installEmptyHistory()
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(api.repository()), session())
        }

        compose.awaitText(EMPTY_TITLE)
        assertEquals(0, compose.countOf("this didn't load"))
    }

    @Test
    fun resolvedDisabledLabsDoNotPreventCompletedEmptyHistory() {
        val enabled = session()
        assertCompletedHistoryWithoutLabs(enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)))
    }

    @Test
    fun resolvedHiddenLabsDoNotPreventCompletedEmptyHistory() {
        val enabled = session()
        assertCompletedHistoryWithoutLabs(enabled.copy(me = enabled.me.copy(hidden_features = listOf("labs"))))
    }

    @Test
    fun pendingAvailabilityRetiresCompletedEmptyHistory() {
        assertUnresolvedAvailabilityRetiresEmptyHistory(FlagResolution.PENDING)
    }

    @Test
    fun failedAvailabilityRetiresCompletedEmptyHistory() {
        assertUnresolvedAvailabilityRetiresEmptyHistory(FlagResolution.ERROR)
    }

    @Test
    fun aVaccineWithNoDateIsListedAsDateUnknown() {
        val api = installEmptyHistory().on(
            "families/$FAMILY_ID/immunizations",
            """[{"id":"imm-1","member_id":"$MEMBER_ID","vaccine_code":"mmr","dose_number":1,"given_on":null}]""",
        )
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(testViewModel(api.repository()), session())
        }
        compose.awaitText("dose 1")
        assertEquals(0, compose.countOf(EMPTY_TITLE))
        // The year heading and the row itself.
        assertEquals(2, compose.countOf("Date unknown"))
    }

    private fun assertCompletedHistoryWithoutLabs(current: Session) {
        val api = installEmptyHistory()
        val vm = testViewModel(api.repository())
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(vm, current)
        }

        compose.awaitText(EMPTY_TITLE)
        assertEquals(0, api.requests.count { it == "GET families/$FAMILY_ID/lab-panels" })
        assertEquals(0, compose.countOf(LABS_FAILED))
    }

    private fun assertUnresolvedAvailabilityRetiresEmptyHistory(resolution: FlagResolution) {
        val api = installEmptyHistory()
        val vm = testViewModel(api.repository())
        val enabled = session()
        val current = mutableStateOf(enabled)
        compose.renderScreen(widthDp = 412, heightDp = 900) {
            MedicalHistoryScreen(vm, current.value)
        }
        compose.awaitText(EMPTY_TITLE)
        compose.waitUntil(10_000) {
            listOf("members", "usage", "records", "events", "lab-panels", "immunizations", "episodes")
                .all { "GET families/$FAMILY_ID/$it" in api.requests }
        }
        val readsBefore = api.requests.toList()

        compose.runOnIdle { current.value = enabled.copy(flagResolution = resolution) }
        compose.waitForIdle()
        assertEquals(0, compose.countOf(EMPTY_TITLE))
        if (resolution == FlagResolution.PENDING) {
            assertEquals(readsBefore, api.requests.toList())
        } else {
            // A failed check keeps the CORE clinical reads (FeatureReadOwner: empty keys admit ERROR; the
            // flipped "episodes" flag re-keys them), but never the flag-gated labs read, and never a write.
            val added = api.requests.toList().drop(readsBefore.size)
            assertEquals(readsBefore, api.requests.toList().take(readsBefore.size))
            org.junit.Assert.assertTrue("no labs read on a failed availability check: $added", added.none { it.endsWith("/lab-panels") })
            org.junit.Assert.assertTrue("only reads: $added", added.all { it.startsWith("GET ") })
        }

        compose.runOnIdle { current.value = enabled.copy(featureFlags = enabled.featureFlags + ("labs" to false)) }
        compose.awaitText(EMPTY_TITLE)
        assertEquals(1, api.requests.count { it == "GET families/$FAMILY_ID/lab-panels" })
    }

    // "records" is already done, so the first-run wizard does not take over the empty view.
    private fun session() = testSession(
        onboarding = mapOf("welcome" to "done", "records" to "done"),
        featureFlags = mapOf("labs" to true, "episodes" to true),
    )

    private fun installEmptyHistory() = FakeApi().also { apis += it }
        .on("families/$FAMILY_ID/members", MEMBERS)
        .on("families/$FAMILY_ID/usage", """{"preferred_taxonomy":"none"}""")
        .on("families/$FAMILY_ID/records", "[]")
        .on("families/$FAMILY_ID/events", "[]")
        .on("families/$FAMILY_ID/lab-panels", "[]")
        .on("families/$FAMILY_ID/immunizations", "[]")
        .on("families/$FAMILY_ID/episodes", "[]")

    private companion object {
        const val MEMBER_ID = "mem-1"
        const val EMPTY_TITLE = "No dated history yet"
        const val LABS_FAILED =
            "We can't tell you about this person's lab results yet — this didn't load. Nothing has been lost."
        const val MEMBERS =
            """[{"id":"$MEMBER_ID","display_name":"Maya Ellison","is_self":true}]"""
    }
}
