package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.TreatmentCycleOut
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class TreatmentActionRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val holdDelete = java.util.concurrent.atomic.AtomicBoolean(false)
    private val deleteRelease = kotlinx.coroutines.CompletableDeferred<Unit>()
    private val base = "families/$FAMILY_ID/treatment-cycles"
    private val cycle = TreatmentCycleOut("c1", "mem-1", "2026-08-10", 14, 6, "active", "Adalimumab", exclude_from_processing = true)
    private val gson = Gson()
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on(base, gson.toJson(listOf(cycle)))
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null; DateFormatPrefs.clear() }
    private fun open(scale: Float = 1f) {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : com.dossiermd.data.ApiService by raw {
            override suspend fun deleteTreatmentCycle(familyId: String, cycleId: String) {
                if (holdDelete.get()) deleteRelease.await()
                raw.deleteTreatmentCycle(familyId, cycleId)
            }
        })
        compose.renderScreen(fontScale = scale, theme = if(scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            TreatmentScreen(repo, testSession(), LocalDate.of(2026,9,6))
        }
        compose.awaitText("Hide cycle schedule")
    }
    private fun writes(method: String, path: String) = api.requestBodies.filter { it.first == method && it.second == path }
    private fun awaitClosed(title: String) = compose.waitUntil(10000) {
        compose.onAllNodes(hasText(title, substring = false) and hasAnyAncestor(isDialog())).fetchSemanticsNodes().isEmpty()
    }
    private fun assertSame(method: String, path: String) {
        val rows = writes(method,path)
        Assert.assertEquals(2, rows.size)
        Assert.assertEquals(rows[0].third, rows[1].third)
        Assert.assertFalse(api.requests.any { it.contains("/reminders") && !it.startsWith("GET ") })
    }

    // Reachable regardless of the flag (a reminder row's `onOpenTreatments` has no gate),
    // so the flag-off state must read like every other flag-hidden tracker (Supplements,
    // Medications), never the person-specific "unavailable for this person" copy.
    @Test fun flagOffReadsAsHiddenNotAsAPersonProblem() {
        val repo = api.repository()
        compose.renderScreen {
            TreatmentScreen(repo, testSession().copy(featureFlags = mapOf("treatments" to false)), LocalDate.of(2026, 9, 6))
        }
        compose.onNodeWithText("This feature is hidden.").assertExists()
        compose.onNodeWithText("Treatment cycles are unavailable for this person.").assertDoesNotExist()
    }

    @Test fun failedEditPreservesClinicalDraftAndBlocksPendingRepeatAtLargeText() {
        api.onMethod("$base/c1", "PATCH", "{}", 503)
        open(2f)
        compose.onNodeWithContentDescription("Edit Adalimumab").performScrollTo().performClick()
        compose.onNode(hasText("Cycle length (days)") and hasSetTextAction()).performScrollTo().performTextReplacement("21")
        compose.onNode(hasText("Notes (optional)") and hasSetTextAction()).performScrollTo().performTextReplacement("Discussed at appointment")
        val reads = api.requests.count { it == "GET $base" }
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Could not save treatment.")
        compose.onNode(hasText("Cycle length (days)") and hasSetTextAction()).assert(hasText("21"))
        compose.onNode(hasText("Notes (optional)") and hasSetTextAction()).assert(hasText("Discussed at appointment"))
        Assert.assertEquals(reads, api.requests.count { it == "GET $base" })
        compose.onNodeWithText("Could not save treatment.", substring = true).performScrollTo()
        compose.captureDialog("treatment-edit-failed-large")
        api.onMethod("$base/c1", "PATCH", gson.toJson(cycle), 200, 1200)
        compose.onNodeWithText("Save changes").performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.onNode(hasText("Regimen") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        awaitClosed("Edit treatment")
        assertSame("PATCH", "$base/c1")
        val body = JsonParser.parseString(writes("PATCH","$base/c1").last().third).asJsonObject
        Assert.assertEquals(21, body["cycle_length_days"].asInt)
        Assert.assertEquals("2026-08-10", body["started_on"].asString)
        Assert.assertEquals(6, body["cycles_planned"].asInt)
        Assert.assertTrue(body["exclude_from_processing"].asBoolean)
    }

    @Test fun busyEditFormatsTheStartDateAndKeepsTheCapturedCivilDay() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "US", timezone = "UTC"))
        val release = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("$base/c1", "PATCH") {
            release.await()
            okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(gson.toJson(cycle))
        }
        try {
            open()
            compose.onNodeWithContentDescription("Edit Adalimumab").performScrollTo().performClick()
            compose.onNodeWithText("Save changes").performClick()
            compose.awaitText("Started on: 08/10/2026")
            compose.runOnIdle { DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", timezone = "Asia/Kathmandu")) }
            compose.onNodeWithText("Started on: 10/08/2026").assertExists()
            compose.waitUntil(10_000) { writes("PATCH", "$base/c1").isNotEmpty() }
            val body = JsonParser.parseString(writes("PATCH", "$base/c1").single().third).asJsonObject
            Assert.assertEquals("2026-08-10", body["started_on"].asString)
        } finally { release.countDown() }
    }

    // A new treatment follows the family's "Private by default".
    // TWIN: web TreatmentsPage.privacy.test.tsx, iOS CreateFormWriteRetryTests.
    private fun createdPrivacy(defaultPrivate: Boolean?, shown: Boolean, choose: Boolean? = null): com.google.gson.JsonElement? {
        api.onMethod(base, "POST", gson.toJson(cycle), 201)
        val session = testSession()
        compose.renderScreen {
            TreatmentScreen(api.repository(), session.copy(usage = defaultPrivate?.let { UsageOut(default_private = it) }), LocalDate.of(2026, 9, 6))
        }
        compose.awaitText("Hide cycle schedule")
        compose.onNodeWithText("Add treatment", substring = false).performClick()
        compose.onNode(hasText("Regimen") and hasSetTextAction()).performTextReplacement("FOLFOX")
        val toggle = compose.onNodeWithContentDescription("Keep private").performScrollTo()
        if (shown) toggle.assertIsOn() else toggle.assertIsOff()
        if (choose != null) {
            toggle.performClick()
            if (choose) toggle.assertIsOn() else toggle.assertIsOff()
        }
        compose.onNode(hasText("Add treatment", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(10_000) { writes("POST", base).isNotEmpty() }
        return JsonParser.parseString(writes("POST", base).single().third).asJsonObject["exclude_from_processing"]
    }
    @Test fun aNewTreatmentIsPrivateWhenTheFamilyDefaultIs() = Assert.assertTrue(createdPrivacy(true, shown = true)!!.asBoolean)
    @Test fun aNewTreatmentIsPrivateWhileTheFamilyDefaultIsUnknown() = Assert.assertTrue(createdPrivacy(null, shown = true)!!.asBoolean)
    @Test fun anOffNobodyChoseIsLeftToTheServer() = Assert.assertNull(createdPrivacy(false, shown = false))
    @Test fun anOffThePersonChoseIsSent() = Assert.assertFalse(createdPrivacy(true, shown = true, choose = false)!!.asBoolean)

    @Test fun anUnconfirmedSaveShowsWhatItSentWhateverTheSettingBecomes() {
        api.onMethod(base, "POST", """{"detail":"down"}""", 500)
        val session = mutableStateOf(testSession().copy(usage = UsageOut(default_private = false)))
        val repo = api.repository()
        compose.renderScreen { TreatmentScreen(repo, session.value, LocalDate.of(2026, 9, 6)) }
        compose.awaitText("Hide cycle schedule")
        compose.onNodeWithText("Add treatment", substring = false).performClick()
        compose.onNode(hasText("Regimen") and hasSetTextAction()).performTextReplacement("FOLFOX")
        compose.onNode(hasText("Add treatment", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.runOnIdle { session.value = session.value.copy(usage = UsageOut(default_private = true)) }
        compose.onNodeWithContentDescription("Keep private").performScrollTo().assertIsOff()
    }

    @Test fun failedCreateRetainsNameAndOnlyRetriesOnce() {
        api.onMethod(base, "POST", "{}", 503)
        open()
        compose.onNodeWithText("Add treatment", substring = false).performClick()
        compose.onNode(hasText("Regimen") and hasSetTextAction()).performTextReplacement("FOLFOX")
        compose.onNode(hasText("Add treatment", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // A locked field no longer offers SetText, so it is found by its label and value.
        compose.onNode(hasText("Regimen") and hasText("FOLFOX")).assertExists()
        // TWIN: iOS CreateFormWriteRetryTests / web ClinicalFormWriteRetry: every mutable control locks.
        compose.onNode(hasText("Regimen") and hasText("FOLFOX")).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Started on picker").assertDoesNotExist()
        compose.onNodeWithText("Started on:", substring = true).assertExists()
        compose.onNodeWithText("Paused", substring = false).assertDoesNotExist()
        compose.onNode(hasText("Cycle length (days)")).assertIsNotEnabled()
        compose.onNode(hasText("Cycles planned (optional — blank = ongoing)")).assertIsNotEnabled()
        compose.onNode(isToggleable() and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsEnabled()
        api.onMethod(base, "POST", gson.toJson(cycle), 200, 1200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        awaitClosed("Add a treatment")
        assertSame("POST", base)
        // The retry re-sent the form's Idempotency-Key; the next add is a new form.
        val first = api.assertOneCreateKey(base)
        compose.onNodeWithText("Add treatment", substring = false).performClick()
        compose.onNode(hasText("Regimen") and hasSetTextAction()).performTextReplacement("CAPOX")
        compose.onNode(hasText("Add treatment", substring = false) and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(10_000) { api.createKeys(base).size == 3 }
        Assert.assertNotEquals(first, api.createKeys(base).last())
    }

    @Test fun failedDeleteRetainsConfirmationAndGuardsPendingRemoval() {
        api.onMethod("$base/c1", "DELETE", "{}", 503)
        open(2f)
        compose.onNodeWithContentDescription("Remove Adalimumab").performScrollTo().performClick()
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.awaitText("Could not remove treatment.")
        compose.onNodeWithText("Adalimumab will be removed.").assertExists()
        compose.captureDialog("treatment-delete-failed-large")
        api.onMethod("$base/c1", "DELETE", "", 204)
        holdDelete.set(true)
        compose.onNodeWithText("Remove", substring = false).performClick()
        compose.awaitText("Removing…")
        compose.onNodeWithText("Removing…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        deleteRelease.complete(Unit)
        awaitClosed("Remove this treatment?")
        assertSame("DELETE", "$base/c1")
    }
}
