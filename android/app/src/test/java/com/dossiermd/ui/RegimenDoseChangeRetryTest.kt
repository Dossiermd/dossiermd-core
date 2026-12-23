package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineVault
import javax.crypto.spec.SecretKeySpec
import androidx.lifecycle.viewModelScope
import kotlinx.coroutines.cancel
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RegimenDoseChangeRetryTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = org.junit.rules.TemporaryFolder()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val session = mutableStateOf(testSession(format = AccountFormatPreferences(
        country = "GB", timezone = "Europe/London", date_style = "ymd", time_style = "h24",
    )))
    private var model: MainViewModel? = null
    private var rendered: com.dossiermd.data.DossierMDRepository? = null
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/supplements", """[{"id":"s1","member_id":"mem-1","kind":"medication","active":true,"name":"Sertraline","dose":50,"dose_unit":"mg","frequency":"daily","target_per_day":1}]""")
        api.on("$base/supplement-intakes", "[]")
        api.on("$base/members/mem-1/trigger-analysis", """{"status":"locked","findings":[]}""")
    }
    @After fun cleanup() {
        // Process-global state: this class runs in the same JVM fork as every other, and a leaked
        // value here is exactly the failure mode that cost the integration gate 41 red tests. The
        // session token is the worst of them — `preferencesDataStore("mm_session")` caches one
        // DataStore per JVM, so a token left behind makes every later class restore a signed-in app.
        try {
            compose.runOnIdle { model?.viewModelScope?.cancel(); rendered?.tokens?.onSessionEnding = null }
            rendered?.let { compose.clearSessionStore(it.tokens) }
        } finally {
            rendered = null
            ActivePerson.memberId = null
            DateFormatPrefs.clear()
            OfflineState.markOnline()
            api.stop()
        }
    }
    private fun open(
        scale: Float = 1f,
        repo: com.dossiermd.data.DossierMDRepository = api.repository(),
        vault: OfflineVault? = null,
    ) {
        val vm = compose.loggedInTestViewModel(repo, session.value)
        model = vm
        rendered = repo
        // Publish confirmed preferences after tokenless restore; only then seed the owned queue.
        compose.runSessionIo {
            repo.tokens.save(TokenPair("access", "refresh"))
            vault?.setActiveScope(session.value.me.id, FAMILY_ID)
        }
        Assert.assertEquals("Europe/London", DateFormatPrefs.context.timezone)
        compose.renderScreen(fontScale = scale, theme = if(scale > 1f) ThemeMode.DARK else ThemeMode.LIGHT) {
            SupplementsScreen(vm, session.value, "medication", "mem-1", LocalDate.of(2026,9,7))
        }
        compose.awaitText("Adherence · 7 weeks")
        compose.onNodeWithText("All regimens").performClick()
        // The tracker introduces itself in ONE sentence around its one button; wait for the
        // analysis to settle rather than for a second sentence saying the same thing.
        compose.awaitText("Record a dose change to see how")
        compose.awaitNoLoader()
        compose.onNodeWithText("Log a change").performScrollTo().performClick()
        compose.awaitText("Log a dose change")
        compose.onNode(hasText("Medication") and hasSetTextAction()).performScrollTo().performTextReplacement("Sertraline")
        compose.onNode(hasText("From") and hasSetTextAction()).performScrollTo().performTextReplacement("50 mg")
        compose.onNode(hasText("To") and hasSetTextAction()).performScrollTo().performTextReplacement("75 mg")
    }
    private fun writes() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/episodes" }
    private fun reads() = api.requests.count { it == "GET $base/members/mem-1/trigger-analysis" }

    @Test fun failedSaveRetainsNarrativeAndRetryIsSingleExactWriteAtLargeText() {
        api.onMethod("$base/episodes", "POST", "{}", 503)
        open(2f)
        val before = reads()
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        // Locked fields no longer offer SetText: found by label and value.
        compose.onNode(hasText("Medication") and hasText("Sertraline")).assertExists()
        compose.onNode(hasText("From") and hasText("50 mg")).assertExists()
        compose.onNode(hasText("To") and hasText("75 mg")).assertExists()
        Assert.assertEquals(before, reads())
        compose.onNodeWithText(KEYED_WRITE_UNKNOWN, substring = true).performScrollTo()
        compose.captureDialog("regimen-dose-change-failed-large")
        api.onMethod("$base/episodes", "POST", """{"id":"e1","member_id":"mem-1","kind":"dose_change","started_at":"2026-09-07T09:00:00Z"}""", 200, 1200)
        compose.retryUnknownWrite()
        compose.awaitText("Saving…")
        compose.onNodeWithText("Saving…").assertIsNotEnabled().tapEvenIfDisabled()
        compose.onNodeWithText("Cancel", substring = false).assertIsNotEnabled()
        compose.onNode(hasText("Medication") and hasAnyAncestor(isDialog())).assertIsNotEnabled()
        compose.waitUntil(10000) { compose.onAllNodesWithText("Log a dose change", substring = false).fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, writes().size)
        Assert.assertEquals(writes()[0].third, writes()[1].third)
        val body = JsonParser.parseString(writes()[1].third).asJsonObject
        Assert.assertEquals("Sertraline: 50 mg → 75 mg", body["notes"].asString)
        // Midday in the user's own zone, not a fixed 09:00 UTC — at UTC-10 the old constant put
        // the change on the PREVIOUS local day, which is the naive-local-as-UTC bug.
        Assert.assertEquals("2026-09-07T12:00+01:00", body["started_at"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("dose_change", body["kind"].asString)
        compose.waitUntilShowing(20_000) { reads() == before + 1 }
    }

    /**
     * The titration tracker was the one episode write left calling `repo.api.createEpisode`
     * directly, so offline it reported an error and lost the change while every other episode
     * write in the app queued. A dose change is exactly the note you make away from a desk.
     */
    @Test fun knownOfflineDoseChangeIsCapturedAndConfirmedInPlace() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        // Open the page online and lose the network with the form already filled — the real
        // journey, and the one that makes the old code's "couldn't save" visible. Rendering
        // from cold offline would only prove the vault can serve a regimen list.
        open(repo = repo, vault = vault)
        compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
        compose.onNodeWithText("Save", substring = false).performClick()

        // Capture first: the write is what was lost before, and asserting it before the chrome
        // keeps a rendering problem from reading as a data-loss problem.
        compose.waitUntil(20_000) {
            compose.runSessionIo { repo.offlineQueue()?.snapshot().orEmpty() }.isNotEmpty()
        }
        // The receipt is the only confirmation there is — the analysis below is server-computed,
        // so a captured change has nothing else to show for itself.
        compose.awaitText(OFFLINE_RECEIPT)
        compose.onNodeWithText("Pending").assertExists()
        compose.onNode(isDialog()).assertDoesNotExist()

        val queued = compose.runSessionIo { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals("episode", queued.kind)
        Assert.assertEquals("episodes", queued.pathSuffix)
        Assert.assertTrue(queued.idempotencyKey, queued.idempotencyKey.isNotBlank())
        val body = JsonParser.parseString(queued.bodyJson).asJsonObject
        Assert.assertEquals("dose_change", body["kind"].asString)
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("2026-09-07T12:00+01:00", body["started_at"].asString)
        Assert.assertEquals("Sertraline: 50 mg → 75 mg", body["notes"].asString)
        Assert.assertTrue(
            "a known-offline write reached the network: ${api.requests}",
            writes().isEmpty(),
        )
    }

    @Test fun accountChangeDropsTheOpenDoseChangeDraft() {
        open()
        compose.runOnIdle { session.value = session.value.copy(me = session.value.me.copy(id = "user-2")) }
        compose.waitUntil(5000) { compose.onAllNodesWithText("Log a dose change", substring = false).fetchSemanticsNodes().isEmpty() }
        Assert.assertTrue(writes().isEmpty())
    }

    @Test fun aCapturedDoseChangeRefreshesTheAnalysisAfterAcknowledgement() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        open(repo = repo, vault = vault)
        val before = reads()
        compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(OFFLINE_RECEIPT)
        val captured = compose.runSessionIo { repo.offlineQueue()!!.snapshot().single() }
        Assert.assertEquals(before, reads())
        compose.runOnIdle { OfflineState.markOnline() }
        compose.runSessionIo { repo.offlineQueue()!!.acknowledge(captured.idempotencyKey, "episode-1") }
        compose.waitUntilShowing(20_000) { reads() == before + 1 }
        compose.waitUntil(5000) { compose.onAllNodesWithText(OFFLINE_RECEIPT).fetchSemanticsNodes().isEmpty() }
        Assert.assertTrue(writes().isEmpty())
    }

    @Test fun anOlderAcknowledgementCannotHideANewerChangeOrKeepARefusalPending() {
        val vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        open(repo = repo, vault = vault)
        val before = reads()
        compose.runOnIdle { OfflineState.markOffline(1_788_851_100_000L) }
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(OFFLINE_RECEIPT)
        val queue = repo.offlineQueue()!!
        val newer = compose.runSessionIo { queue.snapshot().single() }
        compose.runOnIdle { OfflineState.markOnline() }
        compose.runSessionIo {
            val older = newer.copy(idempotencyKey = "older-dose-change")
            queue.enqueue(older)
            queue.acknowledge(older.idempotencyKey, "older-episode")
        }
        compose.waitUntilShowing(20_000) { reads() == before + 1 }
        compose.onNodeWithText("Pending").assertExists()
        compose.runSessionIo { queue.setFailure(newer.idempotencyKey, 422) }
        compose.awaitText("refused to sync")
        compose.onAllNodesWithText("Pending", substring = false).assertCountEquals(0)
        Assert.assertTrue(writes().isEmpty())
    }
}
