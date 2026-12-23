package com.dossiermd.ui

import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.semantics.LiveRegionMode
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.state.ToggleableState
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DoseScheduleDto
import com.dossiermd.data.DoseSlotDto
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.SupplementCreate
import com.dossiermd.data.SupplementOut
import com.dossiermd.data.UsageOut
import com.google.gson.Gson
import com.google.gson.JsonParser
import java.io.IOException
import java.time.LocalDate
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.withContext
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowDialog

/**
 * Receipt ownership for the shared custom-regimen dialog. One supplement route is sufficient:
 * medication and supplement creation use the same AddSupplementDialog implementation.
 *
 * Process-death/idempotency recovery is deliberately outside this bounded receipt contract.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenActionReceiptTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val createPath = "$base/supplements"
    private val session = testSession(onboarding = mapOf("welcome" to "done"))
    private val usageGates = mutableListOf<UsageGate>()
    private val createGates = mutableListOf<CreateGate>()

    @Before
    fun setup() {
        ActivePerson.memberId = MEMBER_ID
        PendingAdd.target = null
        val completedMe = Gson().toJson(
            session.me.copy(onboarding = session.onboarding + ("supplements" to "done")),
        )
        api = FakeApi()
            .strict()
            .on(
                "$base/members",
                """[{"id":"$MEMBER_ID","display_name":"Maya Example","is_self":true}]""",
            )
            .on(
                createPath,
                """[{"id":"existing","member_id":"$MEMBER_ID","kind":"supplement","active":true,"name":"Existing supplement","dose":1,"dose_unit":"tablet","frequency":"daily","target_per_day":1,"started_on":"2026-08-01"}]""",
            )
            .on("$base/supplement-intakes", "[]")
            .on("$base/usage", """{"default_private":false}""")
            .onMethod("me", "PATCH", completedMe, statusCode = 200)
            .on("me", completedMe)
            .on("feature-flags", "{}")
    }

    @After
    fun teardown() {
        usageGates.forEach(UsageGate::release)
        createGates.forEach(CreateGate::release)
        ActivePerson.memberId = null
        PendingAdd.target = null
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test
    fun failedCustomSupplementCreateRetainsExactDraftAndDefersOnboardingUntilReceipt() {
        api.onMethod(createPath, "POST", "{}", statusCode = 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(
                vm,
                session,
                kind = "supplement",
                preselectMemberId = MEMBER_ID,
                day = LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Existing supplement")
        // The pinned footer is the screen's ONE add control; the actions menu no longer
        // repeats it, so this text is unambiguous.
        compose.onNodeWithText("Add supplement", substring = false).performClick()
        compose.awaitText("Custom")
        compose.onNode(
            hasText("Custom", substring = false) and
                hasClickAction() and
                hasAnyAncestor(isDialog()),
        ).performClick()

        compose.onNode(dialogField("Name")).performTextInput(DRAFT_NAME)
        compose.onNode(dialogField("Dose")).performTextInput(DRAFT_DOSE)
        compose.onNode(
            hasText("g", substring = false) and
                isSelectable() and
                hasAnyAncestor(isDialog()),
        ).performScrollTo().performClick()

        // The form holds Add until the account's privacy default has been read.
        awaitAddEnabled()
        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { creates().size == 1 }
        compose.awaitText(KEYED_WRITE_UNKNOWN)

        assertDraftStillOpen()
        compose.onNode(
            hasText(KEYED_WRITE_UNKNOWN, substring = true) and hasAnyAncestor(isDialog()),
        ).assertExists()
        assertEquals(
            "A rejected regimen create must not complete onboarding",
            0,
            onboardingPatches().size,
        )
        val rejectedBody = creates().single().third
        val rejectedJson = JsonParser.parseString(rejectedBody).asJsonObject
        assertEquals(MEMBER_ID, rejectedJson["member_id"].asString)
        assertEquals("supplement", rejectedJson["kind"].asString)
        assertEquals(DRAFT_NAME, rejectedJson["name"].asString)
        assertEquals(5.0, rejectedJson["dose"].asDouble, 0.0)
        assertEquals("g", rejectedJson["dose_unit"].asString)
        assertEquals("daily", rejectedJson["frequency"].asString)
        // An "off" nobody chose is left to the server, which applies the setting as it is at save time.
        assertFalse(rejectedJson.has("exclude_from_processing"))

        api.onMethod(createPath, "POST", SUCCESS_RECEIPT, statusCode = 200, bodyDelayMs = 1_200)
        compose.retryUnknownWrite()
        compose.waitUntil(5_000) { creates().size == 2 }

        // Dispatch is not a receipt: the dialog and immutable draft stay owned until the 2xx body.
        compose.onNode(dialogAddButton()).assertIsNotEnabled()
        compose.onNode(dialogCancelButton()).assertIsNotEnabled()
        compose.onNode(dialogField("Name")).assertIsNotEnabled()
        compose.onNode(dialogField("Dose")).assertIsNotEnabled()
        compose.onNode(isDialog()).performTouchInput { click(Offset(4f, 4f)) }
        assertDraftStillOpen()
        compose.waitUntil(10_000) {
            compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }

        val creates = creates()
        assertEquals(2, creates.size)
        assertEquals("Retry must resend the captured request byte-for-byte", rejectedBody, creates[1].third)
        assertEquals(MEMBER_ID, JsonParser.parseString(creates[1].third).asJsonObject["member_id"].asString)
        assertEquals("supplement", JsonParser.parseString(creates[1].third).asJsonObject["kind"].asString)
        compose.waitUntil(5_000) { onboardingPatches().size == 1 }
    }

    @Test
    fun customCreateWaitsForResolvedPrivacyDefaultBeforeEnablingAdd() {
        val gate = usageGate()
        api.onMethod(createPath, "POST", SUCCESS_RECEIPT, statusCode = 200)
        openCustomDialog(repository(usageGate = gate))
        fillDraft()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        keepPrivateToggle().assertIsOn()
        compose.onNode(dialogAddButton()).assertIsNotEnabled().tapEvenIfDisabled()
        assertEquals(0, creates().size)

        gate.succeed(UsageOut(default_private = false))
        awaitAddEnabled()
        keepPrivateToggle().assertIsOff()
        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { creates().size == 1 }

        assertRawCreate(keepPrivate = null)
    }

    @Test
    fun keepPrivateIsLockedUntilTheDefaultSettlesThenTheChoiceSticks() {
        val gate = usageGate()
        api.onMethod(createPath, "POST", SUCCESS_RECEIPT, statusCode = 200)
        openCustomDialog(repository(usageGate = gate))
        fillDraft()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        // The fail-closed "on" shown while the default loads is a placeholder, not a choice (#38).
        keepPrivateToggle().assertIsOn().assertIsNotEnabled()
        gate.succeed(UsageOut(default_private = true))
        awaitAddEnabled()

        explicitlySetKeepPrivate(false)
        keepPrivateToggle().assertIsOff()
        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { creates().size == 1 }
        assertRawCreate(keepPrivate = false)
    }

    @Test
    fun recoverablePrivacyDefaultFailureEnablesFailClosedCreate() {
        val gate = usageGate()
        api.onMethod(createPath, "POST", SUCCESS_RECEIPT, statusCode = 200)
        openCustomDialog(repository(usageGate = gate))
        fillDraft()
        compose.waitUntil(5_000) { gate.entered.isCompleted }

        keepPrivateToggle().assertIsOn()
        compose.onNode(dialogAddButton()).assertIsNotEnabled()
        gate.fail(IOException(USAGE_FAILURE))
        awaitAddEnabled()

        keepPrivateToggle().assertIsOn()
        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { creates().size == 1 }
        assertRawCreate(keepPrivate = true)
    }

    @Test
    fun inFlightCreateIgnoresCancelUntilReceipt() {
        val gate = beginInFlightCreate()

        compose.onNode(dialogCancelButton()).tapEvenIfDisabled()

        assertDraftStillOpen()
        assertCapturedCreate(gate, keepPrivate = null)
        completeInFlightCreate(gate)
    }

    @Test
    fun inFlightCreateIgnoresOutsideTapUntilReceipt() {
        val gate = beginInFlightCreate()

        compose.onNode(isDialog()).performTouchInput { click(Offset(4f, 4f)) }

        assertDraftStillOpen()
        assertCapturedCreate(gate, keepPrivate = null)
        completeInFlightCreate(gate)
    }

    @Suppress("DEPRECATION")
    @Test
    fun inFlightCreateIgnoresBackUntilReceipt() {
        val gate = beginInFlightCreate()

        compose.runOnIdle { ShadowDialog.getLatestDialog().onBackPressed() }

        assertDraftStillOpen()
        assertCapturedCreate(gate, keepPrivate = null)
        completeInFlightCreate(gate)
    }

    @Test
    fun inFlightCreateDisablesFormControlsUntilReceipt() {
        val gate = beginInFlightCreate()

        compose.onNode(dialogField("Name")).assertIsNotEnabled()
        keepPrivateToggle().assertIsNotEnabled()
        // The schedule editor disables with the rest of the form (its "How often" chips).
        compose.onNode(
            hasText("Every day", substring = false) and
                isSelectable() and
                hasAnyAncestor(isDialog()),
        ).assertIsNotEnabled()

        assertDraftStillOpen()
        assertCapturedCreate(gate, keepPrivate = null)
        completeInFlightCreate(gate)
    }

    @Test
    fun failedLowerFormCreateAtDoubleTextShowsPoliteVisibleError() {
        api.onMethod(createPath, "POST", "{}", statusCode = 503)
        openCustomDialog(fontScale = 2f)
        fillDraft()
        awaitAddEnabled()
        compose.onNodeWithContentDescription(SAVE_TO_CATALOG)
            .performScrollTo()
            .assertIsDisplayed()

        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { creates().size == 1 }
        val errorText = hasText(KEYED_WRITE_UNKNOWN, substring = true) and hasAnyAncestor(isDialog())
        compose.waitUntil(5_000) {
            compose.onAllNodes(errorText).fetchSemanticsNodes().isNotEmpty()
        }

        compose.onNode(errorText).assertIsDisplayed()
        compose.onNode(
            errorText and SemanticsMatcher.expectValue(
                SemanticsProperties.LiveRegion,
                LiveRegionMode.Polite,
            ),
        ).assertExists()
        assertRawCreate(keepPrivate = null)
    }

    private fun openCustomDialog(
        repo: DossierMDRepository = api.repository(),
        fontScale: Float = 1f,
    ) {
        val vm = testViewModel(repo)
        compose.renderScreen(heightDp = 900, fontScale = fontScale) {
            SupplementsScreen(
                vm,
                session,
                kind = "supplement",
                preselectMemberId = MEMBER_ID,
                day = LocalDate.of(2026, 9, 7),
            )
        }
        compose.awaitText("Existing supplement")
        // One "Add supplement" on the screen (the pinned footer): an unqualified match here is
        // the assertion that the actions menu does not duplicate it.
        compose.onNodeWithText("Add supplement", substring = false).performClick()
        compose.awaitText("Custom")
        compose.onNode(
            hasText("Custom", substring = false) and
                hasClickAction() and
                hasAnyAncestor(isDialog()),
        ).performClick()
    }

    private fun fillDraft() {
        compose.onNode(dialogField("Name")).performTextInput(DRAFT_NAME)
        compose.onNode(dialogField("Dose")).performTextInput(DRAFT_DOSE)
        compose.onNode(
            hasText("g", substring = false) and
                isSelectable() and
                hasAnyAncestor(isDialog()),
        ).performScrollTo().performClick()
    }

    private fun beginInFlightCreate(): CreateGate {
        val gate = createGate()
        openCustomDialog(repository(createGate = gate))
        fillDraft()
        awaitAddEnabled()
        compose.onNode(dialogAddButton()).performClick()
        compose.waitUntil(5_000) { gate.entered.isCompleted }
        return gate
    }

    private fun completeInFlightCreate(gate: CreateGate) {
        gate.succeed()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitUntil(5_000) {
            compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
        compose.waitUntil(5_000) { onboardingPatches().size == 1 }
    }

    private fun repository(
        usageGate: UsageGate? = null,
        createGate: CreateGate? = null,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun usage(familyId: String): UsageOut =
                usageGate?.receive(familyId) ?: raw.usage(familyId)

            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun addSupplement(
                familyId: String,
                body: okhttp3.RequestBody,
                idempotencyKey: String?,
            ): SupplementOut {
                val sent = Gson().fromJson(okio.Buffer().also { body.writeTo(it) }.readUtf8(), SupplementCreate::class.java)
                return createGate?.receive(familyId, sent) ?: raw.addSupplement(familyId, body, idempotencyKey)
            }
        })
        return repo
    }

    private fun usageGate() = UsageGate().also(usageGates::add)

    private fun createGate() = CreateGate().also(createGates::add)

    private fun awaitAddEnabled() {
        compose.waitUntil(5_000) {
            compose.onAllNodes(dialogAddButton() and isEnabled())
                .fetchSemanticsNodes().isNotEmpty()
        }
    }

    private fun explicitlySetKeepPrivate(value: Boolean) {
        val toggle = keepPrivateToggle()
        toggle.performScrollTo()
        val current = toggle.fetchSemanticsNode()
            .config[SemanticsProperties.ToggleableState] == ToggleableState.On
        if (current == value) {
            toggle.performClick()
        }
        toggle.performClick()
        if (value) toggle.assertIsOn() else toggle.assertIsOff()
    }

    /** [keepPrivate] null: an "off" nobody chose is left to the server. */
    private fun assertRawCreate(keepPrivate: Boolean?) {
        val actual = Gson().fromJson(creates().single().third, SupplementCreate::class.java)
        assertEquals(expectedCreate(keepPrivate), actual)
    }

    private fun assertCapturedCreate(gate: CreateGate, keepPrivate: Boolean?) {
        assertEquals(FAMILY_ID, gate.familyId)
        assertEquals(expectedCreate(keepPrivate), gate.body)
    }

    private fun expectedCreate(keepPrivate: Boolean?) = SupplementCreate(
        member_id = MEMBER_ID,
        name = DRAFT_NAME,
        dose = DRAFT_DOSE.toDouble(),
        dose_unit = "g",
        supplement_class = "amino_acid",
        started_on = today(),
        exclude_from_processing = keepPrivate,
        // The editor's untouched default, sent as the schedule: every day,
        // one 08:00 dose, no reminders, in the adder's own zone.
        schedule = DoseScheduleDto(
            pattern = "daily",
            slots = listOf(DoseSlotDto("08:00")),
            remind = false,
            tz = resolvedTimeZone(),
        ),
    )

    private fun assertDraftStillOpen() {
        compose.onNode(dialogAddButton()).assertExists()
        compose.onNode(dialogField("Name")).assert(hasText(DRAFT_NAME, substring = false))
        compose.onNode(dialogField("Dose")).assert(hasText(DRAFT_DOSE, substring = false))
        compose.onNode(
            hasText("g", substring = false) and
                isSelectable() and
                hasAnyAncestor(isDialog()),
        ).assertIsSelected()
    }

    private fun dialogField(label: String) =
        hasText(label, substring = false) and
            SemanticsMatcher.keyIsDefined(SemanticsProperties.EditableText) and
            hasAnyAncestor(isDialog())

    /** Copy table: title and submit share add wording; select the button role. */
    private fun dialogAddButton() =
        (hasText("Add supplement", substring = false) or hasText("Saving…", substring = false)) and
            SemanticsMatcher.expectValue(SemanticsProperties.Role, Role.Button) and
            hasClickAction() and hasAnyAncestor(isDialog())

    /** `EntryPage`'s Close control — the full-page form has no "Cancel" button. */
    private fun dialogCancelButton() =
        hasContentDescription("Close", substring = false) and hasAnyAncestor(isDialog())

    private fun keepPrivateToggle() = compose.onNodeWithContentDescription("Keep private")

    private fun creates() = api.requestBodies.filter { (method, path, _) ->
        method == "POST" && path == createPath
    }

    private fun onboardingPatches() = api.requestBodies.filter { (method, path, _) ->
        method == "PATCH" && path == "me"
    }

    private class UsageGate {
        val entered = CompletableDeferred<Unit>()
        private val response = CompletableDeferred<UsageOut>()
        var familyId: String? = null
            private set

        suspend fun receive(familyId: String): UsageOut {
            this.familyId = familyId
            entered.complete(Unit)
            return response.await()
        }

        fun succeed(value: UsageOut) {
            response.complete(value)
        }

        fun fail(error: Throwable) {
            response.completeExceptionally(error)
        }

        fun release() {
            response.complete(UsageOut(default_private = true))
        }
    }

    private class CreateGate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val receipt = CompletableDeferred<SupplementOut>()
        var familyId: String? = null
            private set
        var body: SupplementCreate? = null
            private set

        suspend fun receive(familyId: String, body: SupplementCreate): SupplementOut {
            this.familyId = familyId
            this.body = body
            entered.complete(Unit)
            return try {
                withContext(NonCancellable) { receipt.await() }
            } finally {
                exited.complete(Unit)
            }
        }

        fun succeed() {
            receipt.complete(successReceipt())
        }

        fun release() {
            receipt.complete(successReceipt())
        }

        private fun successReceipt() = SupplementOut(
            id = "created",
            member_id = MEMBER_ID,
            name = DRAFT_NAME,
            dose = DRAFT_DOSE.toDouble(),
            dose_unit = "g",
            started_on = today(),
        )
    }

    private companion object {
        const val MEMBER_ID = "mem-1"
        const val DRAFT_NAME = "Receipt-safe creatine"
        const val DRAFT_DOSE = "5"
        const val SAVE_TO_CATALOG = "Save to my supplements for next time"
        const val USAGE_FAILURE = "usage temporarily unavailable"
        const val SUCCESS_RECEIPT =
            """{"id":"created","member_id":"mem-1","kind":"supplement","active":true,"name":"Receipt-safe creatine","dose":5,"dose_unit":"g","frequency":"daily","target_per_day":1,"started_on":"2026-09-11"}"""
    }
}
