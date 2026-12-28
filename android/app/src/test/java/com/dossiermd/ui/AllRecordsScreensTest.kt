package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RecordOut
import com.dossiermd.data.offline.ALL_RECORDS_PAGE
import com.dossiermd.data.offline.IncompleteSavedCopyException
import com.dossiermd.ui.design.sectionReadError
import com.google.gson.Gson
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** A screen that lists records reads past the server's 2,000-row cap, and states no absence from a
 *  saved copy that may have lost its oldest rows. TWIN: iOS FailedReadEmptyStateTests. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AllRecordsScreensTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val allergy = record("old", "allergy", "Penicillin")

    private fun record(id: String, type: String, title: String) =
        Gson().fromJson("""{"id":"$id","member_id":"mem-1","record_type":"$type","title":"$title"}""", RecordOut::class.java)

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi().withEmptyAssessments()
        api.on("$base/members", Gson().toJson(listOf(MemberDto("mem-1", "Maya Ellison", is_self = true))))
        api.on("$base/usage", "{}")
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    private fun answering(read: (limit: Int?, offset: Int?) -> List<RecordOut>): DossierMDRepository {
        val repo = api.repository()
        repo.rebindApi(object : ApiService by repo.rawApi {
            override suspend fun records(familyId: String, memberId: String?, limit: Int?, offset: Int?) = read(limit, offset)
        })
        return repo
    }

    /** The server's answer: at most 2,000 rows unless a later page is asked for. */
    private fun server(rows: List<RecordOut>) = answering { limit, offset -> rows.drop(offset ?: 0).take(limit ?: ALL_RECORDS_PAGE) }

    /** Offline, with a copy that stopped at its size limit: only a read that doesn't ask for every record has it. */
    private fun cappedCopy(rows: List<RecordOut>) = answering { limit, _ ->
        if (limit == ALL_RECORDS_PAGE) throw IncompleteSavedCopyException() else rows
    }

    private fun show(repo: DossierMDRepository, screen: @Composable (DossierMDRepository) -> Unit) =
        compose.renderScreen { screen(repo) }

    private fun absent(text: String) = compose.onNodeWithText(text, substring = true).assertDoesNotExist()

    @Test fun allergiesShowOneOlderThanTheNewest2000Records() {
        show(server(List(2_100) { record("v$it", "visit", "Visit $it") } + allergy)) { AllergiesScreen(it, testSession()) }
        compose.awaitText("Penicillin")
        absent("No known allergies")
        absent(EMERGENCY_INCOMPLETE)
    }

    @Test fun allergiesNeverSayNoneFromACopyThatMayBeIncomplete() {
        show(cappedCopy(listOf(record("v", "visit", "Visit")))) { AllergiesScreen(it, testSession()) }
        compose.awaitText(EMERGENCY_INCOMPLETE)
        absent("No known allergies")
    }

    @Test fun allergiesStillShowWhatACopyThatMayBeIncompleteHolds() {
        show(cappedCopy(listOf(allergy))) { AllergiesScreen(it, testSession()) }
        compose.awaitText("Penicillin")
        compose.awaitText(EMERGENCY_INCOMPLETE)
    }

    @Test fun historyNeverSaysNoneFromACopyThatMayBeIncomplete() {
        for (path in listOf("events", "immunizations", "episodes", "lab-panels")) api.on("$base/$path", "[]")
        show(cappedCopy(emptyList())) { MedicalHistoryScreen(testViewModel(it), testSession()) }
        compose.awaitText(EMERGENCY_INCOMPLETE)
        compose.waitForIdle()
        absent("No dated history yet")
        absent("Add a condition or diagnosis")
    }

    @Test fun theProfileNeverSaysNoneFromACopyThatMayBeIncomplete() {
        api.on("$base/members/mem-1", Gson().toJson(MemberDto("mem-1", "Maya Ellison", is_self = true)))
        show(cappedCopy(listOf(record("v", "visit", "Visit")))) { PersonScreen(testViewModel(it), testSession(), "mem-1", {}) }
        compose.awaitText("Profile")
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText(EMERGENCY_INCOMPLETE)
        absent("None recorded.")
    }

    @Test fun theProfileSaysThatMoreMayBeMissingAboveWhatItLists() {
        api.on("$base/members/mem-1", Gson().toJson(MemberDto("mem-1", "Maya Ellison", is_self = true)))
        show(cappedCopy(listOf(allergy))) { PersonScreen(testViewModel(it), testSession(), "mem-1", {}) }
        compose.awaitText("Profile")
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText("Penicillin")
        // On the records, the allergies and the emergency card.
        compose.onAllNodesWithText(EMERGENCY_INCOMPLETE).assertCountEquals(3)
    }

    @Test fun anOlderPersonsFallsAreNeverNoneFromACopyThatMayBeIncomplete() {
        api.on("$base/members/mem-1", Gson().toJson(MemberDto("mem-1", "Maya Ellison", is_self = true, birth_year = 1940)))
        show(cappedCopy(listOf(record("v", "visit", "Visit")))) { PersonScreen(testViewModel(it), testSession(), "mem-1", {}) }
        compose.awaitText("Profile")
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText(sectionReadError("this person's falls and incidents"))
        absent("Falls / incidents (6 mo)")
    }

    @Test fun linkingADocumentNeverSaysThereAreNoRecordsFromACopyThatMayBeIncomplete() {
        val document = Gson().fromJson("""{"id":"doc","member_id":"mem-1","filename":"scan.pdf","linked_record_ids":[]}""", com.dossiermd.data.DocumentOut::class.java)
        show(api.repository()) { LinkRecordDialog(it, FAMILY_ID, document, emptyList(), {}, recordsComplete = false) }
        compose.awaitText(EMERGENCY_INCOMPLETE)
        absent("No records for this person yet")
    }

    @Test fun meListsWhatACopyThatMayBeIncompleteHoldsAndSaysSo() {
        val vm = testViewModel(cappedCopy(listOf(allergy)))
        compose.renderScreen { MeScreen(vm, testSession(), {}, {}, {}, {}, {}, {}, {}, {}, {}, {}) }
        compose.awaitText("More about your health")
        compose.onNodeWithText("More about your health").performScrollTo().performClick()
        compose.awaitText("Penicillin")
        compose.awaitText(EMERGENCY_INCOMPLETE)
        absent("None recorded.")
    }

    @Test fun recordsGiveNoCountFromACopyThatMayBeIncomplete() {
        api.on("$base/supplements", """[{"id":"s","member_id":"mem-1","kind":"medication","name":"Metformin","active":true,"frequency":"daily"}]""")
        show(cappedCopy(listOf(allergy))) { RecordsScreen(it, testSession(), "mem-1", MemberDto("mem-1", "Maya Ellison", is_self = true), false, {}) }
        compose.awaitText("Current medicines")
        for (label in listOf("Conditions", "Allergies")) compose.onNode(hasText(label) and hasText("—") and hasClickAction()).assertExists()
        compose.onNode(hasText("Current medicines") and hasText("1") and hasClickAction()).assertExists()
        absent("No open conditions recorded")
    }

    @Test fun anOfflineHubLinkOpensARecordTheCopyHoldsAndNeverSaysAnotherIsMissing() {
        api.on("$base/members/mem-1/hubs", """[{"id":"hub","member_id":"mem-1","record_id":"old","title":"Asthma","tile_count":3,"inherited_private":false}]""")
        OfflineState.markOffline(null)
        val copy = cappedCopy(listOf(record("old", "condition", "Asthma")))
        val opened = mutableListOf<String>()
        val wanted = androidx.compose.runtime.mutableStateOf("old")
        show(copy) { ConditionHubRedirect(it, testSession(), wanted.value) { hub -> opened.add(hub) } }
        compose.waitUntil(10_000) { opened == listOf("hub") }
        compose.runOnIdle { wanted.value = "older" }
        compose.awaitText("Couldn't load this hub")
        absent("wasn't found")
    }
}
