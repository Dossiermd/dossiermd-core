package com.dossiermd.ui

import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.SemanticsMatcher
import androidx.compose.ui.test.assert
import androidx.compose.ui.test.assertIsFocused
import androidx.compose.ui.test.assertIsNotFocused
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasContentDescription
import androidx.compose.ui.state.ToggleableState
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasTestTag
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.isEnabled
import androidx.compose.ui.test.isSelectable
import androidx.compose.ui.test.isToggleable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.performTextInput
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import okhttp3.mockwebserver.MockResponse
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
import java.time.LocalDate

/**
 * A typed `422 schedule_label_time_conflict` on the REAL add and edit submit paths
 * (SupplementsScreen → canonical form → repository → MockWebServer). The wire body is byte-identical
 * to web AddSupplementDialog.test.tsx and iOS RegimenSaveFlowTests. A refusal keeps the page and
 * every draft field, targets slot 0, never ends the session and never resends on its own; after an
 * explicit choice one Save sends the chosen schedule and succeeds once.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class RegimenSaveFlowTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val itemPath = "$base/supplements/med-1"

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
            .on("$base/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("$base/usage", """{"default_private":false}""")
            .on("$base/supplements", "[$EXISTING]")
            .on("$base/supplement-intakes", "[]")
            .on("$base/supplement-catalog", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; OfflineState.markOnline() }

    private fun inDialog(text: String) = hasText(text, substring = false) and hasAnyAncestor(isDialog())
    private fun field(label: String) = hasText(label, substring = false) and hasSetTextAction() and hasAnyAncestor(isDialog())
    private fun click(text: String) =
        compose.onNode(inDialog(text) and hasClickAction()).performScrollTo().performClick()
    private fun writes(method: String, path: String) =
        api.requestBodies.filter { it.first == method && it.second == path }.map { JsonParser.parseString(it.third).asJsonObject }
    private fun slots(body: JsonObject) = body.getAsJsonObject("schedule").getAsJsonArray("slots").map {
        val o = it.asJsonObject
        (o["time"]?.takeUnless { t -> t.isJsonNull }?.asString) to (o["label"]?.takeUnless { l -> l.isJsonNull }?.asString)
    }

    private fun render(): Pair<com.dossiermd.data.DossierMDRepository, MainViewModel> {
        val repo = api.repository()
        val session = testSession(onboarding = mapOf("welcome" to "done", "supplements" to "done", "medications" to "done"))
        val vm = compose.loggedInTestViewModel(repo, session)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SupplementsScreen(vm, session, kind = "medication", preselectMemberId = "mem-1", day = LocalDate.of(2026, 9, 7))
        }
        compose.awaitText("Test medicine")
        return repo to vm
    }

    /** What every refusal must leave behind: the page, the draft, the targeted slot, the session. */
    private fun assertRetainedRefusal(repo: com.dossiermd.data.DossierMDRepository, vm: MainViewModel,
        owner: Any?, title: String, secondTime: String) {
        compose.awaitText("Check timing: ‘At night’ is saved with 08:00.")
        assertTrue("the page stays open", compose.onAllNodes(inDialog(title)).fetchSemanticsNodes().isNotEmpty())
        compose.onNode(inDialog("Use 21:00") and hasClickAction()).assertExists()
        compose.onNode(inDialog("Keep 08:00 without a label") and hasClickAction()).assertExists()
        compose.onNode(field("Name")).assert(hasText("Test medicine", substring = true))
        compose.onNode(field("Dose")).assert(hasText("2.5", substring = true))
        compose.onNode(hasTestTag("dose-slot-time-0")).assertIsFocused()
        compose.onNode(hasTestTag("dose-slot-time-1")).assertIsNotFocused()
        compose.onNode(hasTestTag("dose-slot-time-1") and hasAnyAncestor(isDialog()))
            .assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error).not())
        assertTrue("$secondTime still on slot 2", compose.countOf(fmtHhmm(secondTime)) > 0)
        assertTrue("the session survives a typed refusal", vm.auth is AuthState.LoggedIn)
        assertEquals("token ownership unchanged", owner, repo.tokens.refreshOwner())
    }

    private fun create422(choice: String, expected: List<Pair<String?, String?>>) {
        api.onMethod("$base/supplements", "POST", WIRE_422, statusCode = 422)
        val (repo, vm) = render()
        val owner = repo.tokens.refreshOwner()
        compose.onNode(hasText("Add medication", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Custom")
        click("Custom")
        compose.onNode(field("Name")).performTextInput("Test medicine")
        compose.onNode(field("Dose")).performTextInput("2.5")
        compose.onNode(inDialog("mg") and isSelectable()).performScrollTo().performClick()
        // A locally valid two-slot draft: 08:00 plus the next free hour.
        click("Add a time")
        val privacyNode = hasContentDescription("Keep private") and isToggleable() and hasAnyAncestor(isDialog())
        val privacy = compose.onNode(privacyNode)
        // The toggle unlocks once the family default has settled; before that its state may still change.
        compose.waitUntil(10_000) { compose.onAllNodes(privacyNode and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        if (privacy.fetchSemanticsNode().config[SemanticsProperties.ToggleableState] != ToggleableState.On) {
            privacy.performScrollTo().performClick()
        }
        privacy.assert(SemanticsMatcher.expectValue(SemanticsProperties.ToggleableState, ToggleableState.On))
        val save = inDialog("Add medication") and hasClickAction() and isEnabled()
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { writes("POST", "$base/supplements").size == 1 }

        assertRetainedRefusal(repo, vm, owner, "Add medication", "09:00")
        // No resend of the refused bytes before a choice: Save disabled, no Retry.
        assertEquals(0, compose.onAllNodes(save).fetchSemanticsNodes().size)
        assertEquals(0, compose.countOf("Retry"))
        compose.waitForIdle()
        assertEquals(1, writes("POST", "$base/supplements").size)

        click(choice)
        api.onMethod("$base/supplements", "POST", CREATED, statusCode = 201)
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { writes("POST", "$base/supplements").size == 2 }
        val (first, retry) = writes("POST", "$base/supplements")
        assertEquals(expected, slots(retry))
        // The draft's zone is retained across the refusal and the choice.
        assertEquals(first.getAsJsonObject("schedule")["tz"], retry.getAsJsonObject("schedule")["tz"])
        assertEquals("Test medicine", retry["name"].asString)
        assertEquals(2.5, retry["dose"].asDouble, 0.0)
        assertEquals("mg", retry["dose_unit"].asString)
        assertTrue(retry["exclude_from_processing"].asBoolean)
        assertEquals(listOf(("08:00" to null), ("09:00" to null)), slots(first))
        val keys = api.requestIdempotencyKeys.filter { it.first == "$base/supplements" }.map { it.second }
        assertEquals("one create attempt, one key", 1, keys.toSet().size)
        compose.waitUntil(10_000) { compose.onAllNodes(inDialog("Add medication")).fetchSemanticsNodes().isEmpty() }
    }

    private fun edit422(choice: String, expected: List<Pair<String?, String?>>) {
        api.onMethod(itemPath, "PATCH", WIRE_422, statusCode = 422)
        val (repo, vm) = render()
        val owner = repo.tokens.refreshOwner()
        compose.onNode(hasText("All regimens", substring = false) and hasClickAction()).performClick()
        compose.onNode(hasText("Test medicine") and isSelectable()).performClick()
        compose.onNode(hasText("Edit", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit medication")
        val save = inDialog("Save changes") and hasClickAction() and isEnabled()
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { writes("PATCH", itemPath).size == 1 }

        assertRetainedRefusal(repo, vm, owner, "Edit medication", "12:00")
        assertEquals(0, compose.onAllNodes(save).fetchSemanticsNodes().size)
        // The untouched schedule was not sent the first time; nothing else is sent on receipt.
        assertTrue(!writes("PATCH", itemPath)[0].has("schedule"))
        click("More details (optional)")
        compose.onNode(field("Notes")).assert(hasText("Keep this draft", substring = true))
        compose.waitForIdle()
        assertEquals(1, writes("PATCH", itemPath).size)

        click(choice)
        api.onMethod(itemPath, "PATCH", EXISTING, statusCode = 200)
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.waitUntil(10_000) { writes("PATCH", itemPath).size == 2 }
        val retry = writes("PATCH", itemPath)[1]
        assertEquals(expected, slots(retry))
        assertEquals("Europe/London", retry.getAsJsonObject("schedule")["tz"].asString)
        assertEquals("Test medicine", retry["name"].asString)
        assertTrue("an untouched dose is not sent", !retry.has("dose") && !retry.has("dose_unit"))
        assertEquals("Keep this draft", retry["notes"].asString)
        assertTrue(retry["exclude_from_processing"].asBoolean)
        compose.waitUntil(10_000) { compose.onAllNodes(inDialog("Edit medication")).fetchSemanticsNodes().isEmpty() }
        assertEquals(2, writes("PATCH", itemPath).size)
    }

    // Issue #38: the fail-closed "on" shown while the family default loads is a placeholder. A slow
    // /usage answering default_private=false used to flip a toggle the person (or a test) had
    // already read as on; the toggle now stays locked until the default has settled.
    @Test fun keepPrivateIsLockedUntilTheFamilyDefaultSettles() {
        api.on("$base/usage", """{"default_private":false}""", bodyDelayMs = 3_000)
        render()
        compose.onNode(hasText("Add medication", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Custom")
        click("Custom")
        val privacyNode = hasContentDescription("Keep private") and isToggleable() and hasAnyAncestor(isDialog())
        compose.waitUntil(10_000) { compose.onAllNodes(privacyNode).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(privacyNode).assertIsNotEnabled()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.ToggleableState, ToggleableState.On))
        compose.waitUntil(15_000) { compose.onAllNodes(privacyNode and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(privacyNode)
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.ToggleableState, ToggleableState.Off))
    }

    @Test fun create422RetainsDraftAndTargetsSlot() =
        create422("Use 21:00", listOf(("09:00" to null), ("21:00" to "night")))

    @Test fun create422BothChoicesRetry() =
        create422("Keep 08:00 without a label", listOf(("08:00" to null), ("09:00" to null)))

    @Test fun edit422RetainsDraftAndTargetsSlot() =
        edit422("Use 21:00", listOf(("12:00" to null), ("21:00" to "night")))

    @Test fun edit422BothChoicesRetry() =
        edit422("Keep 08:00 without a label", listOf(("08:00" to null), ("12:00" to null)))

    // A refusal that no longer names a slot of the draft must not lock Save. The
    // Compose time field is picker-only here, so the draft is edited by removing the refused dose
    // (one of the reported paths); TwinLogicTest pins the hand-edited time case on pendingRefusal.
    @Test fun create422ReleasesSaveOnceTheRefusedSlotIsEdited() {
        api.onMethod("$base/supplements", "POST", WIRE_422, statusCode = 422)
        render()
        compose.onNode(hasText("Add medication", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Custom")
        click("Custom")
        compose.onNode(field("Name")).performTextInput("Test medicine")
        compose.toggleDoseNotKnown()
        click("Add a time")
        val save = inDialog("Add medication") and hasClickAction() and isEnabled()
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(save).performClick()
        compose.awaitText("Check timing: ‘At night’ is saved with 08:00.")
        assertEquals(0, compose.onAllNodes(save).fetchSemanticsNodes().size)
        compose.onNode(hasContentDescription("Remove the 08:00 dose") and hasAnyAncestor(isDialog()))
            .performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        assertEquals(0, compose.countOf("Use 21:00"))
        assertEquals("Retry stays hidden after a typed refusal", 0, compose.countOf("Retry"))
    }

    @Test fun edit422ReleasesSaveOnceTheRefusedSlotIsEdited() {
        api.onMethod(itemPath, "PATCH", WIRE_422, statusCode = 422)
        render()
        compose.onNode(hasText("All regimens", substring = false) and hasClickAction()).performClick()
        compose.onNode(hasText("Test medicine") and isSelectable()).performClick()
        compose.onNode(hasText("Edit", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit medication")
        val save = inDialog("Save changes") and hasClickAction() and isEnabled()
        compose.onNode(save).performClick()
        compose.awaitText("Check timing: ‘At night’ is saved with 08:00.")
        assertEquals(0, compose.onAllNodes(save).fetchSemanticsNodes().size)
        compose.onNode(hasContentDescription("Remove the 08:00 dose") and hasAnyAncestor(isDialog()))
            .performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(save).fetchSemanticsNodes().isNotEmpty() }
        assertEquals(0, compose.countOf("Use 21:00"))
    }

    @Test fun unknown422IsAGenericUntargetedFailure() {
        api.onMethod(itemPath, "PATCH", """{"detail":{"code":"something_else","message":"Something else"}}""", statusCode = 422)
        val (repo, vm) = render()
        val owner = repo.tokens.refreshOwner()
        compose.onNode(hasText("All regimens", substring = false) and hasClickAction()).performClick()
        compose.onNode(hasText("Test medicine") and isSelectable()).performClick()
        compose.onNode(hasText("Edit", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit medication")
        compose.onNode(inDialog("Save changes") and hasClickAction()).performClick()
        compose.awaitText("Something else")
        assertEquals(0, compose.countOf("Use 21:00"))
        compose.onNode(hasTestTag("dose-slot-time-0")).assertIsNotFocused()
        assertTrue(vm.auth is AuthState.LoggedIn)
        assertEquals(owner, repo.tokens.refreshOwner())
    }

    // ---- After a lost answer the edit form stays as sent, and Retry replays it ----
    // An edit can carry a supply count; a second write would cancel a dose logged in between.
    // TWIN: iOS RegimenSaveFlowTests / web AddSupplementDialog.test.tsx.

    private val editSave = inDialog("Save changes") and hasClickAction() and isEnabled()
    private fun editKeys() = api.requestIdempotencyKeys.filter { it.first == itemPath }.map { it.second }
    private fun rawEdits() = api.requestBodies.filter { it.first == "PATCH" && it.second == itemPath }.map { it.third }

    private fun listReads() = api.requestBodies.count { it.first == "GET" && it.second == "$base/supplements" }

    private fun openEdit() {
        compose.onNode(hasText("All regimens", substring = false) and hasClickAction()).performClick()
        compose.onNode(hasText("Test medicine") and isSelectable()).performClick()
        compose.onNode(hasText("Edit", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit medication")
    }

    private fun saveEdit(count: Int) {
        compose.waitUntil(10_000) { compose.onAllNodes(editSave).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(editSave).performClick()
        compose.waitUntil(10_000) { writes("PATCH", itemPath).size == count }
    }

    private fun retryEdit(count: Int) {
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(hasText("Name", substring = false) and hasText("Test medicine") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        compose.onNode(inDialog("Save changes") and hasClickAction()).assertIsNotEnabled()
        compose.onNode(inDialog("Retry") and hasClickAction()).performClick()
        compose.waitUntil(10_000) { writes("PATCH", itemPath).size == count }
    }

    private fun awaitEditClosed() =
        compose.waitUntil(10_000) { compose.onAllNodes(inDialog("Edit medication")).fetchSemanticsNodes().isEmpty() }

    @Test fun aLostConfirmationIsSentAgainUnderItsKey() {
        val review = """{"detail":{"code":"regimen_duplicate_review_required","message":"Review.","member_id":"mem-1","kind":"medication",""" +
            """"candidates":[{"id":"s1","member_id":"mem-1","kind":"medication","name":"Test medicine","is_course":false}],"review_version":"v1"}}"""
        var n = 0
        api.onMethodResponse(itemPath, "PATCH") {
            when (n++) {
                0 -> MockResponse().setResponseCode(409).setHeader("Content-Type", "application/json").setBody(review)
                1 -> MockResponse().setResponseCode(504).setHeader("Content-Type", "text/html").setBody("<html>Gateway Timeout</html>")
                else -> MockResponse().setResponseCode(200).setHeader("Content-Type", "application/json").setBody(EXISTING)
            }
        }
        render()
        openEdit()
        saveEdit(1)
        compose.awaitText("Start taking again?")
        compose.onNode(inDialog("Start taking again") and hasClickAction() and isEnabled()).performClick()
        compose.waitUntil(10_000) { writes("PATCH", itemPath).size == 2 }
        retryEdit(3)
        awaitEditClosed()
        assertEquals("v1", writes("PATCH", itemPath)[2]["review_version"].asString)
        assertEquals(rawEdits()[1], rawEdits()[2])
        assertEquals(editKeys()[1], editKeys()[2])
    }

    @Test fun aLostEditReplaysUnderItsKeyAndASuccessStartsAfresh() {
        api.loseResponses(itemPath, "PATCH", times = 1).onMethod(itemPath, "PATCH", EXISTING, statusCode = 200)
        render()
        openEdit()
        saveEdit(1)
        // The answer was lost (a gateway 504): Retry resends the same body under the same key, so
        // the server replays it rather than applying it twice.
        retryEdit(2)
        awaitEditClosed()
        val keys = editKeys()
        assertEquals("every edit Save is keyed: $keys", 2, keys.size)
        assertEquals("Retry after a lost answer reuses its key", keys[0], keys[1])
        assertEquals(rawEdits()[0], rawEdits()[1])
        // A confirmed Save retired the attempt: the next edit is a new one.
        compose.onNode(hasText("Edit", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Edit medication")
        saveEdit(3)
        awaitEditClosed()
        assertTrue("a new edit after a confirmed one gets a fresh key", editKeys()[2] != keys[0])
    }

    @Test fun aRefusedRetryKeepsTheLostEditAndLeavingAsksFirst() {
        var n = 0
        api.onMethodResponse(itemPath, "PATCH") {
            if (n++ == 0) MockResponse().setResponseCode(409).setHeader("Content-Type", "text/html").setBody("<html>Conflict</html>")
            else MockResponse().setResponseCode(429).setHeader("Content-Type", "application/json").setBody("""{"detail":"No"}""")
        }
        render()
        openEdit()
        saveEdit(1)
        retryEdit(2)
        // A later refusal says nothing about the first send.
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNode(hasText("Name", substring = false) and hasText("Test medicine") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        assertEquals(editKeys()[0], editKeys()[1])
        androidx.test.espresso.Espresso.pressBack()
        compose.awaitText("This save hasn't been confirmed. Leave this form?")
        val reads = listReads()
        compose.onNode(hasText("Leave form") and hasClickAction()).performClick()
        awaitEditClosed()
        // The edit may be saved, so the list is read again.
        compose.waitUntil(10_000) { listReads() > reads }
    }

    /** The first Save's answer is lost; Retry gets DossierMD's own refusal. */
    private fun loseThenRefuse(status: Int, body: String) {
        var n = 0
        api.onMethodResponse(itemPath, "PATCH") {
            if (n++ == 0) MockResponse().setResponseCode(504).setHeader("Content-Type", "text/html").setBody("<html>Gateway Timeout</html>")
            else MockResponse().setResponseCode(status).setHeader("Content-Type", "application/json").setBody(body)
        }
        render()
        openEdit()
        saveEdit(1)
        retryEdit(2)
    }

    private fun nameField() = compose.onNode(hasText("Name", substring = false) and hasText("Test medicine") and hasAnyAncestor(isDialog()))

    @Test fun aRetryRefusedForTheEditItselfSaysWhyAndUnlocksTheForm() {
        loseThenRefuse(422, """{"detail":{"code":"something_else","message":"Something else"}}""")
        compose.awaitText("Something else")
        nameField().assertIsEnabled()
        assertEquals(0, compose.countOf("Retry"))
    }

    @Test fun aRetryThatCanNotBeReplayedSaysHowToSeeWhatWasSaved() {
        loseThenRefuse(409, """{"detail":"Your family access changed. Please try again."}""")
        compose.awaitText(REGIMEN_EDIT_SPENT)
        nameField().assertIsNotEnabled()
        assertEquals(0, compose.countOf("Retry"))
    }

    @Test fun aRefusedEditStoredNothingSoItsResendIsANewAttempt() {
        api.onMethod(itemPath, "PATCH", """{"detail":{"code":"something_else","message":"Something else"}}""", statusCode = 422)
        render()
        openEdit()
        saveEdit(1)
        compose.awaitText("Something else")
        api.onMethod(itemPath, "PATCH", EXISTING, statusCode = 200)
        saveEdit(2)
        awaitEditClosed()
        val keys = editKeys()
        assertEquals(2, keys.size)
        assertEquals("the same body was sent again", rawEdits()[0], rawEdits()[1])
        assertTrue("DossierMD's own refusal retires the key: $keys", keys[0] != keys[1])
    }

    private companion object {
        const val WIRE_422 = """{"detail":{"code":"schedule_label_time_conflict","message":"Check timing: ‘At night’ is saved with 08:00.","slot_index":0,"label":"night","time":"08:00","default_time":"21:00"}}"""
        const val SCHEDULE = """{"pattern":"daily","every":1,"weekdays":[],"month_day":null,"cycle_on":null,"cycle_off":null,"anchor_date":"2026-08-01","slots":[{"time":"08:00","label":null},{"time":"12:00","label":null}],"remind":false,"tz":"Europe/London"}"""
        const val EXISTING = """{"id":"med-1","member_id":"mem-1","kind":"medication","active":true,"name":"Test medicine","dose":2.5,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","notes":"Keep this draft","exclude_from_processing":true,"schedule":$SCHEDULE}"""
        const val CREATED = """{"id":"med-2","member_id":"mem-1","kind":"medication","active":true,"name":"Test medicine","dose":2.5,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-09-07","exclude_from_processing":true,"schedule":$SCHEDULE}"""
    }
}
