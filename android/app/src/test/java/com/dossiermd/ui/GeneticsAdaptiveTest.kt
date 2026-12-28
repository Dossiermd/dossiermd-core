package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.GeneticVariantOut
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.JsonParser
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response
import java.util.concurrent.atomic.AtomicBoolean

/**
 * Genetics' adaptive selection contract. GeneticsReadStateTest remains the owner of generic
 * loading, retained-refresh, and broad draft/dialog disposal coverage. Genetics has no supported
 * filter state, so this suite covers only its real owners: repository, account, family,
 * ActivePerson, and effective editability.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class GeneticsAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @Before
    fun setup() {
        ActivePerson.memberId = FIRST_MEMBER_ID
    }

    @After
    fun teardown() {
        gates.forEach(Gate::open)
        ActivePerson.memberId = null
        try {
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun at839KeepsTheCurrentInlineDetailWithoutSelectionSemanticsOrLocalBack() {
        lateinit var activity: ComponentActivity
        var atGenetics by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atGenetics) { atGenetics = false }
            if (atGenetics) {
                GeneticsScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text("Outside genetics")
            }
        }
        compose.awaitText(SECOND_ROW)
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        assertNeutralPersonCopy()

        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_ROW, substring = false).performClick()

        compose.onNodeWithText(SECOND_ROW, substring = false).assertExists()
        assertFirstRealDetail()
        assertNoInventedProvenance()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        compose.onNodeWithContentDescription("Edit $FIRST_GENE").performScrollTo().performClick()
        compose.onNodeWithContentDescription(PROCESSING_TOGGLE).assertIsOn()
        compose.onNodeWithText("Cancel", substring = false).performClick()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside genetics", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at1024CapturesTheSelectedVariantPane() {
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            GeneticsScreen(repo, testSession())
        }
        compose.awaitText(SECOND_ROW)
        assertNeutralPersonCopy()

        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsNotSelected()
        assertFirstRealDetail()
        assertNoInventedProvenance()
        val listLeft = compose.onNode(hasText(SECOND_ROW) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("variant detail must be right of the retained variant list", detailLeft > listLeft)
        compose.capture("genetics-adaptive-1024-variant-pane")
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheListReplacesTheRealDetailAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atGenetics by mutableStateOf(true)
        val api = installFamily(newApi())
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atGenetics) { atGenetics = false }
            if (atGenetics) {
                GeneticsScreen(repo, testSession())
            } else {
                androidx.compose.material3.Text("Outside genetics")
            }
        }
        compose.awaitText(SECOND_ROW)
        compose.onAllNodesWithTag(PULL_REFRESH_TAG).assertCountEquals(0)
        assertNeutralPersonCopy()

        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsNotSelected()
        assertFirstRealDetail()
        val listLeft = compose.onNode(hasText(SECOND_ROW) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText(FIRST_NOTE, substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("variant detail must be right of the retained variant list", detailLeft > listLeft)
        compose.capture("genetics-adaptive-840-variant-pane")

        compose.onNode(hasText(SECOND_ROW) and isSelectable()).performClick()

        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertDoesNotExist()
        assertSecondRealDetail()
        assertNoInventedProvenance()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside genetics", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun withoutAResolvedPersonUsesTheNeutralStructuredCopyWithoutProvenance() {
        val api = newApi().on(membersPath(), "[]")
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession())
        }

        compose.awaitText("Add a person to start tracking.")
        compose.shows(STRUCTURED_INTRO)
        assertNoInventedProvenance()
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedVariantId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { GeneticsScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_ROW)

        compose.onNode(hasText(SECOND_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        val readsBeforeRestore = variantReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            variantReads(api) > readsBeforeRestore && compose.countOf(SECOND_ROW) > 0
        }
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsASelectedVariantMissingFromTheCurrentPersonList() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = installFamily(newApi())
        val repo = api.repository()
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { GeneticsScreen(repo, testSession()) }
        }
        compose.awaitText(SECOND_ROW)

        compose.onNode(hasText(SECOND_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        val readsBeforeRestore = variantReads(api)
        api.onQuery(variantsPath(), mapOf("member_id" to FIRST_MEMBER_ID), FIRST_VARIANT)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            variantReads(api) > readsBeforeRestore && compose.countOf(FIRST_ROW) > 0
        }
        compose.onNodeWithText(SECOND_ROW, substring = false).assertDoesNotExist()
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Select a variant", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountAndFamilyChangesHardCutTheSelectedPaneBeforeReplacement() {
        val originalApi = installFamily(newApi())
        val replacementApi = installFamily(
            newApi(),
            firstVariants = boundaryVariant(
                "repo-variant",
                "CFTR",
                "c.1521_1523delCTT",
                REPOSITORY_NOTE,
            ),
            memberDelayMs = OWNER_DELAY_MS,
        )
        val replacementRepo = replacementApi.repository()
        var repo by mutableStateOf(originalApi.repository())
        var session by mutableStateOf(testSession())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, session)
        }
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.runOnIdle { repo = replacementRepo }

        assertGone(FIRST_ROW, SECOND_ROW, FIRST_NOTE, "Variant details")
        compose.onNodeWithContentDescription("Loading people").assertExists()
        compose.awaitText(REPOSITORY_ROW)
        assertNoVariantSelected(REPOSITORY_ROW)

        compose.onNode(hasText(REPOSITORY_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(REPOSITORY_NOTE, substring = false).assertExists()
        installFamily(
            replacementApi,
            firstVariants = boundaryVariant(
                "account-variant",
                "HFE",
                "c.845G>A",
                ACCOUNT_NOTE,
            ),
            memberDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle {
            session = session.copy(me = session.me.copy(id = "user-account-2"))
        }

        assertGone(REPOSITORY_ROW, REPOSITORY_NOTE, "Variant details")
        compose.onNodeWithContentDescription("Loading people").assertExists()
        compose.awaitText(ACCOUNT_ROW)
        assertNoVariantSelected(ACCOUNT_ROW)

        compose.onNode(hasText(ACCOUNT_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(ACCOUNT_NOTE, substring = false).assertExists()
        installFamily(
            replacementApi,
            familyId = SECOND_FAMILY_ID,
            firstVariants = boundaryVariant(
                "family-variant",
                "F5",
                "c.1601G>A",
                FAMILY_NOTE,
            ),
            memberDelayMs = OWNER_DELAY_MS,
        )
        compose.runOnIdle { session = session.copy(activeFamilyId = SECOND_FAMILY_ID) }

        assertGone(ACCOUNT_ROW, ACCOUNT_NOTE, "Variant details")
        compose.onNodeWithContentDescription("Loading people").assertExists()
        compose.awaitText(FAMILY_ROW)
        assertNoVariantSelected(FAMILY_ROW)
        assertOnlyGets()
    }

    @Test
    fun personAndEditabilityChangesHardCutSelectionAndViewerWriteAffordances() {
        val api = installFamily(newApi())
        val repo = api.repository()
        var session by mutableStateOf(testSession(role = "owner"))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, session)
        }
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        api.on(variantsPath(), "[]", bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        assertGone(FIRST_ROW, SECOND_ROW, FIRST_NOTE, "Variant details")
        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.awaitText(PERSON_ROW)
        assertNoVariantSelected(PERSON_ROW)

        compose.onNode(hasText(PERSON_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(PERSON_NOTE, substring = false).assertExists()
        compose.onNodeWithContentDescription("Edit $PERSON_GENE").performClick()
        compose.onNodeWithText("Gene").performTextReplacement(VIEWER_DRAFT)
        compose.onNodeWithText(VIEWER_DRAFT, substring = false).assertExists()
        compose.runOnIdle { session = session.copy(role = "viewer") }

        assertGone(PERSON_ROW, PERSON_NOTE, VIEWER_DRAFT, "Variant details", "Edit variant")
        compose.onNodeWithText("Add variant", substring = false).assertDoesNotExist()
        compose.awaitText(PERSON_ROW)
        assertNoVariantSelected(PERSON_ROW)
        compose.onNodeWithText("Add variant", substring = false).assertDoesNotExist()

        compose.onNode(hasText(PERSON_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(PERSON_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Processing enabled", substring = false).assertExists()
        compose.onNodeWithContentDescription("Edit $PERSON_GENE").assertDoesNotExist()
        compose.onNodeWithContentDescription("Remove $PERSON_GENE").assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun lateNonCancellablePostPatchReadCannotRepopulateOrSelectTheNewPersonPane() {
        val api = installFamily(newApi())
        val controls = VariantControls()
        val repo = repository(api, controls)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession())
        }
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        val lateOld = gate()
        api.onMethod(
            variantPath(FIRST_ID),
            "PATCH",
            FIRST_VARIANT_OUT,
            statusCode = 200,
            bodyDelayMs = 0,
        )
        api.onQuery(
            variantsPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            LATE_OLD_VARIANT,
        )
        controls.heldMemberId = FIRST_MEMBER_ID
        controls.gate = lateOld
        compose.onNodeWithContentDescription("Edit $FIRST_GENE").performClick()
        compose.onNodeWithText("Save changes", substring = false).performClick()
        await(lateOld)
        assertExactFirstPatch(api)

        controls.heldMemberId = null
        api.on(variantsPath(), "[]", bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }

        assertGone(FIRST_ROW, SECOND_ROW, FIRST_NOTE, "Variant details")
        compose.onNodeWithContentDescription("Loading genetic variants").assertExists()
        compose.awaitText(PERSON_ROW)
        assertNoVariantSelected(PERSON_ROW)

        lateOld.open()
        compose.waitUntil(5_000) { lateOld.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(LATE_OLD_ROW, substring = false).assertDoesNotExist()
        compose.onNodeWithText(LATE_OLD_NOTE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(PERSON_ROW, substring = false).assertExists()
        assertNoVariantSelected(PERSON_ROW)
        assertExactFirstPatch(api)
        assertOnlyGetsExcept("PATCH", variantPath(FIRST_ID))
    }

    @Test
    fun lateNonCancellableOldPerson403CannotHardCutANewAIncarnationAfterAtoBtoA() {
        val api = installFamily(newApi())
        val lateOldA = gate()
        val holdFirstARead = AtomicBoolean(true)
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun geneticVariants(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<GeneticVariantOut>> {
                val result = raw.geneticVariants(familyId, memberId, limit, cursor)
                if (
                    memberId == FIRST_MEMBER_ID &&
                    holdFirstARead.compareAndSet(true, false)
                ) {
                    withContext(NonCancellable) {
                        lateOldA.hold()
                        throw HttpException(
                            Response.error<String>(403, "{}".toResponseBody()),
                        )
                    }
                }
                return result
            }
        })
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession())
        }
        await(lateOldA)

        compose.runOnIdle { ActivePerson.memberId = SECOND_MEMBER_ID }
        compose.awaitText(PERSON_ROW)
        assertNoVariantSelected(PERSON_ROW)

        api.onQuery(
            variantsPath(),
            mapOf("member_id" to FIRST_MEMBER_ID),
            boundaryVariant(
                "returned-a-variant",
                RETURNED_A_GENE,
                "c.returned",
                RETURNED_A_NOTE,
            ),
        )
        compose.runOnIdle { ActivePerson.memberId = FIRST_MEMBER_ID }
        compose.awaitText(RETURNED_A_ROW)
        assertNoVariantSelected(RETURNED_A_ROW)
        compose.onNode(hasText(RETURNED_A_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()

        lateOldA.open()
        compose.waitUntil(5_000) { lateOldA.exited.isCompleted }
        compose.waitForIdle()

        compose.onNode(hasText(RETURNED_A_ROW) and isSelectable()).assertIsSelected()
        compose.onNodeWithText(RETURNED_A_NOTE, substring = false).assertExists()
        compose.onNodeWithText(FIRST_ROW, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SECOND_ROW, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Could not load genetic variants", substring = false)
            .assertDoesNotExist()
        assertOnlyGets()
    }

    @Test
    fun delayedDelete403HardCutsBothPanesAndMountedDialogBeforeReadRetry() {
        val api = installFamily(newApi())
        api.onMethod(
            variantPath(FIRST_ID),
            "DELETE",
            "{}",
            statusCode = 403,
            bodyDelayMs = AUTH_DELAY_MS,
        )
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession())
        }
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).performClick()
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()

        compose.onNodeWithContentDescription("Remove $FIRST_GENE").performClick()
        compose.onNodeWithText("Remove this variant?", substring = false).assertExists()
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.waitUntil(5_000) {
            api.requests.count { it == "DELETE ${variantPath(FIRST_ID)}" } == 1
        }

        compose.awaitText("Could not load genetic variants")
        assertGone(
            FIRST_ROW,
            SECOND_ROW,
            FIRST_NOTE,
            "Variant details",
            "Remove this variant?",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        api.on(variantsPath(), "[]", statusCode = 200)
        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertDoesNotExist()
        assertEquals(
            listOf(""),
            api.requestBodies
                .filter { (method, path, _) ->
                    method == "DELETE" && path == variantPath(FIRST_ID)
                }
                .map { it.third },
        )
        assertOnlyGetsExcept("DELETE", variantPath(FIRST_ID))
    }

    @Test
    fun mountedPatch401HardCutsBothPanesAndKeepsTheExactSelectedVariantBody() {
        val api = installFamily(newApi())
        api.onMethod(variantPath(SECOND_ID), "PATCH", "{}", statusCode = 401)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_ROW)

        compose.onNode(hasText(SECOND_ROW) and isSelectable()).performClick()
        compose.onNodeWithContentDescription("Edit $SECOND_GENE").performClick()
        compose.onNodeWithText("Notes (optional)").performTextReplacement(UPDATED_SECOND_NOTE)
        // Scroll to it: the classification and zygosity chips above wrap now, so the toggle sits
        // below the editor's fold and an unscrolled click is a silent no-op.
        compose.onNodeWithContentDescription(PROCESSING_TOGGLE).performScrollTo()
            .assertIsOff().performClick()
        compose.onNodeWithContentDescription(PROCESSING_TOGGLE).assertIsOn()
        compose.onNodeWithText("Save changes", substring = false).performClick()

        compose.waitUntil(5_000) {
            api.requests.count { it == "PATCH ${variantPath(SECOND_ID)}" } == 1 &&
                (compose.countOf("Could not load genetic variants") > 0 ||
                    compose.countOf("Could not save this variant. Your details are still here.") > 0)
        }
        compose.onNodeWithText("Could not load genetic variants", substring = false).assertExists()
        assertGone(
            FIRST_ROW,
            SECOND_ROW,
            SECOND_NOTE,
            UPDATED_SECOND_NOTE,
            "Variant details",
            "Edit variant",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertExactSecondPatch(api)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_ROW)
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertDoesNotExist()
        assertExactSecondPatch(api)
        assertOnlyGetsExcept("PATCH", variantPath(SECOND_ID))
    }

    @Test
    fun failedRemoveRetriesTheExactSelectedVariantWithAnEmptyBody() {
        val api = installFamily(newApi())
        api.onMethod(variantPath(SECOND_ID), "DELETE", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            GeneticsScreen(repo, testSession(role = "owner"))
        }
        compose.awaitText(SECOND_ROW)

        compose.onNode(hasText(SECOND_ROW) and isSelectable()).performClick()
        compose.onNodeWithContentDescription("Remove $SECOND_GENE").performClick()
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.awaitText("Could not remove this variant. Try again.")

        api.onMethod(variantPath(SECOND_ID), "DELETE", "", statusCode = 204)
        api.onQuery(variantsPath(), mapOf("member_id" to FIRST_MEMBER_ID), FIRST_VARIANT)
        compose.onNode(
            hasText("Remove", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(20_000) {
            api.requests.count { it == "DELETE ${variantPath(SECOND_ID)}" } == 2 &&
                compose.countOf(SECOND_ROW) == 0
        }
        compose.onNodeWithText(FIRST_ROW, substring = false).assertExists()
        compose.onNode(hasText(FIRST_ROW) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertDoesNotExist()
        assertEquals(
            listOf("", ""),
            api.requestBodies
                .filter { (method, path, _) ->
                    method == "DELETE" && path == variantPath(SECOND_ID)
                }
                .map { it.third },
        )
        assertOnlyGetsExcept("DELETE", variantPath(SECOND_ID))
    }

    private fun assertFirstRealDetail() {
        compose.onNodeWithText("Variant details", ignoreCase = true).assertExists()
        compose.onAllNodesWithText(FIRST_CLASSIFICATION, substring = false).assertCountEquals(2)
        compose.onAllNodesWithText(FIRST_ZYGOSITY, substring = true).assertCountEquals(2)
        compose.onAllNodesWithText(FIRST_CONDITION, substring = true).assertCountEquals(2)
        compose.onNodeWithText(FIRST_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Processing enabled", substring = false).assertExists()
        compose.onNodeWithContentDescription("Edit $FIRST_GENE").assertExists()
        compose.onNodeWithContentDescription("Remove $FIRST_GENE").assertExists()
    }

    private fun assertSecondRealDetail() {
        compose.onNodeWithText("Variant details", ignoreCase = true).assertExists()
        compose.onAllNodesWithText(SECOND_CLASSIFICATION, substring = false).assertCountEquals(2)
        compose.onAllNodesWithText(SECOND_ZYGOSITY, substring = true).assertCountEquals(2)
        compose.onAllNodesWithText(SECOND_CONDITION, substring = true).assertCountEquals(2)
        compose.onNodeWithText(SECOND_NOTE, substring = false).assertExists()
        compose.onNodeWithText("Processing enabled", substring = false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Edit $SECOND_GENE").assertExists()
        compose.onNodeWithContentDescription("Remove $SECOND_GENE").assertExists()
    }

    private fun assertNoVariantSelected(row: String) {
        compose.onNode(hasText(row) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Variant details", ignoreCase = true).assertDoesNotExist()
        compose.onNodeWithText("Select a variant", substring = false).assertExists()
    }

    private fun assertNeutralPersonCopy() {
        compose.shows(PERSON_INTRO)
        assertNoInventedProvenance()
    }

    private fun assertNoInventedProvenance() {
        assertEquals(0, compose.countOf("imported"))
        assertEquals(0, compose.countOf("testing laboratory"))
    }

    private fun assertExactFirstPatch(api: FakeApi) {
        val writes = api.requestBodies.filter { (method, path, _) ->
            method == "PATCH" && path == variantPath(FIRST_ID)
        }
        assertEquals(1, writes.size)
        assertEquals(
            JsonParser.parseString(EXPECTED_FIRST_PATCH),
            JsonParser.parseString(writes.single().third),
        )
    }

    private fun assertExactSecondPatch(api: FakeApi) {
        val writes = api.requestBodies.filter { (method, path, _) ->
            method == "PATCH" && path == variantPath(SECOND_ID)
        }
        assertEquals(1, writes.size)
        assertEquals(
            JsonParser.parseString(EXPECTED_SECOND_PATCH),
            JsonParser.parseString(writes.single().third),
        )
    }

    private fun assertGone(vararg values: String) {
        values.forEach { value ->
            compose.onAllNodesWithText(
                value,
                substring = true,
                useUnmergedTree = true,
            ).assertCountEquals(0)
        }
    }

    private fun assertOnlyGets() {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Selection-only Genetics requests must remain GET-only: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") },
        )
    }

    private fun assertOnlyGetsExcept(method: String, path: String) {
        compose.waitForIdle()
        val requests = apis.flatMap { it.requests.toList() }
        assertTrue(
            "Genetics fixture permits only reads plus $method $path: ${requests.joinToString()}",
            requests.all { it.startsWith("GET ") || it == "$method $path" },
        )
    }

    private fun repository(api: FakeApi, controls: VariantControls): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun geneticVariants(
                familyId: String,
                memberId: String?,
                limit: Int,
                cursor: String?,
            ): retrofit2.Response<List<GeneticVariantOut>> {
                val result = raw.geneticVariants(familyId, memberId, limit, cursor)
                if (memberId == controls.heldMemberId) controls.gate?.hold()
                return result
            }
        })
        return repo
    }

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun installFamily(
        api: FakeApi,
        familyId: String = FAMILY_ID,
        firstVariants: String = BOTH_VARIANTS,
        secondVariants: String = SECOND_PERSON_VARIANT,
        memberDelayMs: Long = 0,
        variantDelayMs: Long = 0,
    ) = api
        .on(membersPath(familyId), MEMBERS, bodyDelayMs = memberDelayMs)
        .on(variantsPath(familyId), "[]", bodyDelayMs = variantDelayMs)
        .onQuery(
            variantsPath(familyId),
            mapOf("member_id" to FIRST_MEMBER_ID),
            firstVariants,
        )
        .onQuery(
            variantsPath(familyId),
            mapOf("member_id" to SECOND_MEMBER_ID),
            secondVariants,
        )

    private fun membersPath(familyId: String = FAMILY_ID) = "families/$familyId/members"

    private fun variantsPath(familyId: String = FAMILY_ID) =
        "families/$familyId/genetic-variants"

    private fun variantPath(id: String, familyId: String = FAMILY_ID) =
        "${variantsPath(familyId)}/$id"

    private fun variantReads(api: FakeApi, familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${variantsPath(familyId)}" }

    private fun boundaryVariant(
        id: String,
        gene: String,
        variant: String,
        note: String,
    ) =
        """[{"id":"$id","member_id":"$FIRST_MEMBER_ID","gene":"$gene","variant":"$variant","zygosity":"Heterozygous","classification":"Likely pathogenic","condition":"Boundary condition","lab":"Boundary laboratory","tested_on":"2026-06-01","notes":"$note","exclude_from_processing":true,"created_at":"2026-06-02T09:00:00Z"}]"""

    private fun await(gate: Gate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private fun gate() = Gate().also { gates += it }

    private class VariantControls(
        @Volatile var heldMemberId: String? = null,
        @Volatile var gate: Gate? = null,
    )

    private class Gate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()

        suspend fun hold() {
            entered.complete(Unit)
            try {
                withContext(NonCancellable) { release.await() }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val SECOND_FAMILY_ID = "family-2"
        const val FIRST_MEMBER_ID = "mem-1"
        const val SECOND_MEMBER_ID = "mem-2"
        const val FIRST_ID = "variant-brca"
        const val SECOND_ID = "variant-msh2"
        const val FIRST_GENE = "BRCA1"
        const val SECOND_GENE = "MSH2"
        const val PERSON_GENE = "APC"
        const val RETURNED_A_GENE = "RET-A"
        const val FIRST_ROW = "$FIRST_GENE c.68_69delAG"
        const val SECOND_ROW = "$SECOND_GENE c.942+3A>T"
        const val PERSON_ROW = "$PERSON_GENE c.3927_3931delAAAGA"
        const val RETURNED_A_ROW = "$RETURNED_A_GENE c.returned"
        const val REPOSITORY_ROW = "CFTR c.1521_1523delCTT"
        const val ACCOUNT_ROW = "HFE c.845G>A"
        const val FAMILY_ROW = "F5 c.1601G>A"
        const val LATE_OLD_ROW = "OLD-LATE-BRCA c.late"
        const val FIRST_CLASSIFICATION = "Pathogenic"
        const val SECOND_CLASSIFICATION = "Uncertain significance"
        const val FIRST_ZYGOSITY = "Heterozygous"
        const val SECOND_ZYGOSITY = "Compound heterozygous"
        const val FIRST_CONDITION = "Hereditary breast and ovarian cancer"
        const val SECOND_CONDITION = "Lynch syndrome"
        const val FIRST_NOTE = "Discuss cascade testing at genetics review."
        const val SECOND_NOTE = "Review segregation evidence."
        const val PERSON_NOTE = "Second-person private genetics note."
        const val RETURNED_A_NOTE = "New A-incarnation private genetics note."
        const val REPOSITORY_NOTE = "Repository replacement private note."
        const val ACCOUNT_NOTE = "Account replacement private note."
        const val FAMILY_NOTE = "Family replacement private note."
        const val LATE_OLD_NOTE = "Late old-person private genetics note."
        const val VIEWER_DRAFT = "VIEWER-BOUNDARY-DRAFT"
        const val UPDATED_SECOND_NOTE = "Updated segregation review."
        const val PROCESSING_TOGGLE = "Allow processing (off = kept private, recommended)"
        const val PERSON_INTRO = "Genetic test results for Maya Ellison."
        const val STRUCTURED_INTRO = "Structured genetic test results."
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val OWNER_DELAY_MS = 750L
        const val AUTH_DELAY_MS = 1_500L

        const val MEMBERS =
            """[{"id":"$FIRST_MEMBER_ID","display_name":"Maya Ellison","is_self":true},{"id":"$SECOND_MEMBER_ID","display_name":"Leo Ellison","is_self":false}]"""

        const val BOTH_VARIANTS =
            """[{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","gene":"$FIRST_GENE","variant":"c.68_69delAG","zygosity":"$FIRST_ZYGOSITY","classification":"$FIRST_CLASSIFICATION","condition":"$FIRST_CONDITION","lab":"Northstar Genomics","tested_on":"2026-08-14","notes":"$FIRST_NOTE","exclude_from_processing":false,"created_at":"2026-08-15T09:00:00Z"},{"id":"$SECOND_ID","member_id":"$FIRST_MEMBER_ID","gene":"$SECOND_GENE","variant":"c.942+3A>T","zygosity":"$SECOND_ZYGOSITY","classification":"$SECOND_CLASSIFICATION","condition":"$SECOND_CONDITION","lab":"Meridian Genetics","tested_on":"2026-07-22","notes":"$SECOND_NOTE","exclude_from_processing":true,"created_at":"2026-07-23T09:00:00Z"}]"""

        const val FIRST_VARIANT =
            """[{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","gene":"$FIRST_GENE","variant":"c.68_69delAG","zygosity":"$FIRST_ZYGOSITY","classification":"$FIRST_CLASSIFICATION","condition":"$FIRST_CONDITION","lab":"Northstar Genomics","tested_on":"2026-08-14","notes":"$FIRST_NOTE","exclude_from_processing":false,"created_at":"2026-08-15T09:00:00Z"}]"""

        const val FIRST_VARIANT_OUT =
            """{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","gene":"$FIRST_GENE","variant":"c.68_69delAG","zygosity":"$FIRST_ZYGOSITY","classification":"$FIRST_CLASSIFICATION","condition":"$FIRST_CONDITION","lab":"Northstar Genomics","tested_on":"2026-08-14","notes":"$FIRST_NOTE","exclude_from_processing":false,"created_at":"2026-08-15T09:00:00Z"}"""

        const val SECOND_PERSON_VARIANT =
            """[{"id":"person-apc","member_id":"$SECOND_MEMBER_ID","gene":"$PERSON_GENE","variant":"c.3927_3931delAAAGA","zygosity":"Heterozygous","classification":"Likely pathogenic","condition":"Familial adenomatous polyposis","lab":"Northstar Genomics","tested_on":"2026-08-01","notes":"$PERSON_NOTE","exclude_from_processing":false,"created_at":"2026-08-02T09:00:00Z"}]"""

        const val LATE_OLD_VARIANT =
            """[{"id":"$FIRST_ID","member_id":"$FIRST_MEMBER_ID","gene":"OLD-LATE-BRCA","variant":"c.late","zygosity":"Heterozygous","classification":"Pathogenic","condition":"Old person condition","lab":"Old laboratory","tested_on":"2026-09-01","notes":"$LATE_OLD_NOTE","exclude_from_processing":false,"created_at":"2026-09-02T09:00:00Z"}]"""

        const val EXPECTED_SECOND_PATCH =
            """{"member_id":"$FIRST_MEMBER_ID","gene":"$SECOND_GENE","variant":"c.942+3A>T","zygosity":"$SECOND_ZYGOSITY","classification":"$SECOND_CLASSIFICATION","condition":"$SECOND_CONDITION","lab":"Meridian Genetics","tested_on":"2026-07-22","notes":"$UPDATED_SECOND_NOTE","exclude_from_processing":false}"""

        const val EXPECTED_FIRST_PATCH =
            """{"member_id":"$FIRST_MEMBER_ID","gene":"$FIRST_GENE","variant":"c.68_69delAG","zygosity":"$FIRST_ZYGOSITY","classification":"$FIRST_CLASSIFICATION","condition":"$FIRST_CONDITION","lab":"Northstar Genomics","tested_on":"2026-08-14","notes":"$FIRST_NOTE","exclude_from_processing":false}"""
    }
}
