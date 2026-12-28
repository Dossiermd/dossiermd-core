package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.SupplementIntakeCreate
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.Shadows
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowToast

/**
 * The two already-queued quick-logs that used to dismiss as saved whatever the server said:
 * the person-screen dose form and the reminder "Taken as prescribed"
 * dialog. A 4xx must keep the form open with the error and queue nothing; a transport failure
 * must queue with an idempotency key and show the one shared offline receipt in place; a
 * failed dose delete must say so instead of silently refreshing.
 *
 * It also pins the two halves of "one receipt, not two": a captured dose stays
 * VISIBLE in the section it was logged in, tagged Queued — the section used to say
 * "Saved on this device…" and "No doses logged." at the same time — and the repository's system
 * toast is reserved for the callers with no screen of their own (the widget, the reminder
 * action), so a screen showing the in-place receipt does not get a second, differently-worded
 * one off-canvas.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class QuickLogRejectionTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"
    private val session = testSession()
    private val receipt = "Saved on this device — it will send when you're back online."
    /** Fixed, because the queued dose row renders the capture date into a golden. */
    private val CAPTURED_AT = "2026-09-07T08:00:00Z"

    private val insulinDose =
        """{"id":"d1","member_id":"mem-1","taken_at":"2026-09-07T08:00:00Z","kind":"insulin","name":"Insulin rapid","amount":6,"unit":"units"}"""
    private val metformin =
        """[{"id":"metformin","member_id":"mem-1","kind":"medication","active":true,"name":"Metformin","dose":500,"dose_unit":"mg","frequency":"twice_daily","target_per_day":2,"started_on":"2026-08-01","timing":"evening","reminder_times":["08:00","18:00"]}]"""
    private val reminder =
        """[{"id":"n1","kind":"reminder","title":"Take Metformin","member_id":"mem-1","member_name":"Robert Ellison","read":false,"due_on":"2026-09-07","event_type":"supplement","supplement_id":"metformin"}]"""

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        OfflineState.markOnline()
        ShadowToast.reset()
        api = FakeApi().strict()
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
    }

    @After fun teardown() {
        try { api.assertNoUnmatchedRequests() }
        finally { OfflineState.markOnline(); ShadowToast.reset(); api.stop(); ActivePerson.memberId = null }
    }

    /** A repository that CAN post the system toast: [FakeApi.repository] leaves `appContext`
     *  null, which makes every "no toast" assertion vacuous. */
    private fun toastingRepository(): com.dossiermd.data.DossierMDRepository {
        val ctx: android.content.Context = RuntimeEnvironment.getApplication()
        return com.dossiermd.data.DossierMDRepository(
            api.service(),
            com.dossiermd.data.TokenStore(ctx),
            com.dossiermd.health.HealthConnectManager(ctx),
            vault = vault,
            appContext = ctx,
        )
    }

    private fun latestToast(): String? {
        Shadows.shadowOf(android.os.Looper.getMainLooper()).idle()
        return ShadowToast.getTextOfLatestToast()
    }

    private fun inDialog(matcher: SemanticsMatcher) = compose.onNode(matcher and hasAnyAncestor(isDialog()))
    private fun noDialog() = compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }

    private fun openDoseForm(theme: ThemeMode = ThemeMode.LIGHT, scale: Float = 1f, height: Int = 900): com.dossiermd.data.DossierMDRepository {
        val repo = api.signedInRepository(vault)
        compose.renderScreen(theme = theme, fontScale = scale, heightDp = height) {
            // The name is what every host of this section passes (the person page and the
            // condition hub's insulin panel): the form has to say whose dose is being logged.
            // The capture instant is pinned because a queued dose renders its own date.
            DosesSection(
                repo, FAMILY_ID, "mem-1", editable = true, memberName = "Robert Ellison",
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText("No doses logged.")
        compose.onNodeWithText("Log dose", substring = false).performClick()
        compose.awaitText("Log a dose")
        inDialog(hasText("Name", substring = true) and hasSetTextAction()).performTextInput("Insulin rapid")
        return repo
    }

    @Test fun refusedDoseKeepsAnAccessibleDurableReceiptAfterTheFormCloses() {
        api.on("$base/doses", "[]")
        api.onMethod("$base/doses", "POST", """{"detail":"taken_at is in the future"}""", statusCode = 422)
        val repo = openDoseForm()
        inDialog(hasText("Amount", substring = true) and hasSetTextAction()).performTextInput("6")
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
        noDialog()
        compose.awaitText("Dose refused: Insulin rapid")
        compose.awaitText("taken_at is in the future")
        compose.onNodeWithText("Dose refused: Insulin rapid").assert(
            SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.LiveRegion,
                androidx.compose.ui.semantics.LiveRegionMode.Polite))
        compose.awaitText("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals(422, refused.failureStatus)
        Assert.assertFalse(refused.willReplay)
        val body = JsonParser.parseString(refused.bodyJson).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals("Insulin rapid", body["name"].asString)
        Assert.assertEquals(6.0, body["amount"].asDouble, 0.0)
        Assert.assertEquals("insulin", body["kind"].asString)
        Assert.assertEquals(1, api.requests.count { it == "POST $base/doses" })
        compose.waitForIdle()
        compose.onNodeWithText("Dose refused: Insulin rapid").assertExists()
        // Exercise the receipt's real Retry action, then the same worker handoff it schedules.
        api.onMethod("$base/doses", "POST", insulinDose, statusCode = 201)
        api.on("me", """{"detail":"session refresh unavailable"}""", statusCode = 503)
        api.on("feature-flags", "{}")
        api.on("$base/members", "[]")
        api.on("$base/usage", "{}")
        compose.onNodeWithText("Retry sync").performClick()
        compose.waitUntil(5_000) { runBlocking { repo.offlineQueue()!!.snapshot().single().willReplay } }
        runBlocking {
            repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh"))
            com.dossiermd.data.offline.drainOfflineQueue(repo) {}
        }
        compose.waitUntil(5_000) { runBlocking { repo.offlineQueue()!!.projectionSnapshot().any { it.confirmedId == "d1" } } }
        val sent = api.requestBodies.filter { it.first == "POST" && it.second == "$base/doses" }
        Assert.assertEquals(2, sent.size)
        Assert.assertEquals(JsonParser.parseString(refused.bodyJson), JsonParser.parseString(sent.last().third))
        Assert.assertEquals(listOf(refused.idempotencyKey, refused.idempotencyKey), api.requestIdempotencyKeys.filter { it.first == "$base/doses" }.map { it.second })
        compose.awaitText("Saved")
        compose.onNodeWithText("Dose refused: Insulin rapid").assertDoesNotExist()
        runBlocking { repo.tokens.clear() }
    }

    @Test fun refusedDoseReceiptReadsInDarkLargeText() {
        api.on("$base/doses", "[]")
        api.onMethod("$base/doses", "POST", "{}", statusCode = 422)
        openDoseForm(theme = ThemeMode.DARK, scale = 2f, height = 1200)
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
        noDialog()
        compose.awaitText("Dose refused: Insulin rapid")
        compose.awaitText("Retry sync")
        compose.onNodeWithText("Retry sync").assertIsDisplayed()
        compose.onNodeWithText("Discard", substring = false).assertIsDisplayed()
    }

    @Test fun aSlowServerDoesNotKeepTheDoseFormOpenAfterDurableCapture() {
        api.on("$base/doses", "[]")
        api.onMethod("$base/doses", "POST", insulinDose, statusCode = 201, bodyDelayMs = 4_000)
        val repo = openDoseForm()
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
        noDialog()
        compose.awaitText("Saved — will sync")
        Assert.assertEquals("dose", runBlocking { repo.offlineQueue()!!.snapshot() }.single().kind)
        compose.waitUntil(10_000) { api.requests.count { it == "POST $base/doses" } == 1 }
        compose.waitUntil(10_000) { runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty() }
        Assert.assertEquals(1, api.requests.count { it == "POST $base/doses" })
    }

    @Test fun repeatedSaveTapsDuringDurableEnqueueCaptureOnlyOnce() {
        val entered = java.util.concurrent.CountDownLatch(1)
        val release = java.util.concurrent.CountDownLatch(1)
        val stall = java.util.concurrent.atomic.AtomicBoolean(false)
        vault = OfflineVault(java.io.File(temp.root, "held-enqueue")) {
            if (stall.get()) { entered.countDown(); release.await() }
            SecretKeySpec(ByteArray(32) { 7 }, "AES")
        }
        vault.setActiveScope("user-1", FAMILY_ID)
        api.on("$base/doses", "[]")
        api.onMethod("$base/doses", "POST", insulinDose, statusCode = 201)
        val repo = openDoseForm()
        try {
            stall.set(true)
            inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
            compose.waitUntil(5_000) { entered.count == 0L }
            val save = inDialog(hasText("Saving…", substring = false) and hasClickAction())
            save.assertIsNotEnabled()
            repeat(3) { save.tapEvenIfDisabled() }
            compose.onNode(isDialog()).assertExists()
            Assert.assertFalse(api.requests.contains("POST $base/doses"))
            release.countDown()
            noDialog()
            compose.waitUntil(5_000) { runBlocking { repo.offlineQueue()!!.projectionSnapshot().any { it.confirmedId == "d1" } } }
            Assert.assertEquals(1, api.requests.count { it == "POST $base/doses" })
            Assert.assertEquals(1, runBlocking { repo.offlineQueue()!!.projectionSnapshot() }.size)
        } finally { release.countDown() }
    }

    @Test fun invalidLocalDoseAmountKeepsTheFormOpenAndSendsNothing() {
        api.on("$base/doses", "[]")
        val repo = openDoseForm()
        inDialog(hasText("Amount", substring = true) and hasSetTextAction()).performTextInput("-6")
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
        inDialog(hasSetTextAction() and hasText("Amount", substring = false)).assert(
            SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.Error, "Enter a positive amount."),
        )
        compose.onNode(isDialog()).assertExists()
        inDialog(hasText("Amount", substring = true) and hasSetTextAction()).assert(hasText("-6"))
        Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty())
        Assert.assertFalse(api.requests.contains("POST $base/doses"))
    }

    @Test fun offlineDoseIsQueuedWithAKeyAndTheSectionShowsTheReceipt() {
        vault.write("user-1", FAMILY_ID, VaultDatasets.DOSES, "[]")
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = openDoseForm()
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()
        compose.awaitText(receipt)
        compose.onNode(isDialog()).assertDoesNotExist()

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals("dose", queued.kind)
        Assert.assertEquals("doses", queued.pathSuffix)
        Assert.assertTrue(queued.idempotencyKey, queued.idempotencyKey.matches(Regex("[0-9a-f]{8}-[0-9a-f-]{27}")))
        Assert.assertEquals("mem-1", JsonParser.parseString(queued.bodyJson).asJsonObject["member_id"].asString)
        // The tap stamps the dose, so the queued row (and this golden) carry a fixed date.
        Assert.assertEquals(CAPTURED_AT, JsonParser.parseString(queued.bodyJson).asJsonObject["taken_at"].asString)
        Assert.assertTrue("known-offline write reached the network: ${api.requests}", api.requests.isEmpty())

        // The captured dose stays VISIBLE where it was logged, tagged Queued — the section used
        // to show the receipt above "No doses logged.", which is the same entry described as
        // both saved and absent.
        compose.awaitText("Insulin rapid")
        compose.onNodeWithText("No doses logged.", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Queued", substring = false).assertIsDisplayed()
        // Nothing to delete on the server yet, so the row offers no delete affordance.
        compose.onNode(hasText("Insulin rapid", substring = true) and hasClickAction()).assertDoesNotExist()
        compose.onNodeWithContentDescription("Delete", substring = true).assertDoesNotExist()
        compose.waitForIdle()
        compose.capture("doses-saved-offline")
    }

    /**
     * One receipt, not two: the screen says it in place, so the repository's
     * system toast is not also fired; the headless callers — the Meds widget's tap-to-tick and
     * the reminder notification's "Taken" action, neither of which has a screen — still get it.
     */
    @Test fun theScreenReceiptReplacesTheToastWhileAHeadlessQuickLogKeepsIt() {
        vault.write("user-1", FAMILY_ID, VaultDatasets.DOSES, "[]")
        OfflineState.markOffline(1_788_851_100_000L)
        // A repository WITH an app context, so a toast genuinely could be posted here.
        val repo = toastingRepository()
        compose.renderScreen {
            DosesSection(
                repo, FAMILY_ID, "mem-1", editable = true, memberName = "Robert Ellison",
                captureInstant = { CAPTURED_AT },
            )
        }
        compose.awaitText("No doses logged.")
        compose.onNodeWithText("Log dose", substring = false).performClick()
        compose.awaitText("Log a dose")
        inDialog(hasText("Name", substring = true) and hasSetTextAction()).performTextInput("Insulin rapid")
        inDialog(hasText("Save dose", substring = false) and hasClickAction()).performClick()

        compose.awaitText(receipt)
        Assert.assertEquals(1, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
        Assert.assertNull("A screen showing the in-place receipt must not also toast", latestToast())

        // The same capture from a headless caller — the widget/notification path — is confirmed
        // the only way it can be.
        runBlocking {
            repo.logSupplementIntake(
                FAMILY_ID, "metformin", SupplementIntakeCreate(source = "manual"), confirmOffline = true,
            )
        }
        Assert.assertEquals(
            "Saved offline — will sync when you're back online",
            latestToast(),
        )
        Assert.assertEquals(2, runBlocking { repo.offlineQueue()!!.snapshot() }.size)
        Assert.assertTrue("known-offline writes reached the network: ${api.requests}", api.requests.isEmpty())
    }

    @Test fun failedDoseDeleteKeepsTheRowAndSaysSo() {
        api.on("$base/doses", "[$insulinDose]")
        api.onMethod("$base/doses/d1", "DELETE", "{}", statusCode = 500)
        val repo = api.repository(vault)
        compose.renderScreen { DosesSection(repo, FAMILY_ID, "mem-1", editable = true, memberName = "Robert Ellison") }
        compose.awaitText("Insulin rapid")
        compose.onNode(hasContentDescription("Delete Insulin rapid", substring = true)).performClick()
        compose.awaitText("Delete this dose?")
        inDialog(hasText("Delete", substring = false) and hasClickAction()).performClick()
        compose.awaitText("Couldn't delete this dose.")

        // The confirmation stays, the row stays, and the user is told what happened.
        compose.shows("Delete this dose?")
        compose.onNode(hasContentDescription("Delete Insulin rapid", substring = true)).assertExists()
        compose.captureDialog("dose-delete-failed")

        api.onMethod("$base/doses/d1", "DELETE", "{}", statusCode = 200)
        inDialog(hasText("Delete", substring = false) and hasClickAction()).performClick()
        noDialog()
        Assert.assertEquals(2, api.requests.count { it == "DELETE $base/doses/d1" })
    }

    private fun openReminderTake() {
        compose.awaitText("Take Metformin")
        compose.onNodeWithText("Take Metformin", substring = false).performClick()
        // The regimen loads inside the dialog; the title flips from the fallback to the name.
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Metformin", substring = false) and hasAnyAncestor(isDialog()))
                .fetchSemanticsNodes().isNotEmpty()
        }
    }

    @Test fun refusedReminderDoseKeepsItsReceiptAndNeverMarksTheReminderRead() {
        api.on("$base/notifications", reminder)
        api.on("$base/supplements", metformin)
        api.on("$base/supplement-intakes", "[]")
        api.onMethod("$base/notifications/n1/read", "POST", "{}")
        api.onMethod("$base/supplements/metformin/log", "POST", """{"detail":"taken_at is in the future"}""", statusCode = 422)
        val repo = api.signedInRepository(vault)
        compose.renderScreen { NotificationsScreen(repo, session, {}, {}) }
        openReminderTake()
        inDialog(hasText("Taken as prescribed", substring = false) and hasClickAction()).performClick()
        noDialog()
        compose.awaitText("Dose refused: Take Metformin")
        compose.awaitText("taken_at is in the future")
        compose.awaitText("Retry sync")
        compose.onNodeWithText("Retry sync").assertExists()
        compose.onNodeWithText("Discard", substring = false).assertExists()
        Assert.assertFalse(api.requests.contains("POST $base/notifications/n1/read"))
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals(422, refused.failureStatus)
        Assert.assertFalse(refused.willReplay)
    }

    @Test fun acceptedReminderCaptureMarksTheReminderExactlyOnceAfterAcknowledgement() {
        api.on("$base/notifications", reminder)
        api.on("$base/supplements", metformin)
        api.on("$base/supplement-intakes", "[]")
        api.onMethod("$base/notifications/n1/read", "POST", "{}")
        api.onMethod("$base/supplements/metformin/log", "POST",
            """{"id":"new","supplement_id":"metformin","member_id":"mem-1","taken_on":"2026-09-07"}""", statusCode = 201, bodyDelayMs = 4_000)
        val repo = api.signedInRepository(vault)
        compose.renderScreen { NotificationsScreen(repo, session, {}, {}) }
        openReminderTake()
        inDialog(hasText("Taken as prescribed", substring = false) and hasClickAction()).performClick()
        noDialog()
        compose.awaitText("Saved — will sync")
        Assert.assertFalse(api.requests.contains("POST $base/notifications/n1/read"))
        compose.waitUntil(10_000) { api.requests.contains("POST $base/notifications/n1/read") }
        compose.waitUntil(10_000) { api.requests.contains("GET $base/supplement-intakes") }
        compose.waitForIdle()
        Assert.assertEquals(1, api.requests.count { it == "POST $base/notifications/n1/read" })
        Assert.assertEquals(1, api.requests.count { it == "POST $base/supplements/metformin/log" })
    }

    @Test fun offlineReminderCannotAuthorizeATakeFromSavedNotifications() {
        vault.write("user-1", FAMILY_ID, VaultDatasets.NOTIFICATIONS, reminder)
        vault.write("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS, metformin)
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = api.repository(vault)
        compose.renderScreen { NotificationsScreen(repo, session, {}, {}) }
        compose.awaitText("Take Metformin")
        compose.onNodeWithText("Take Metformin", substring = false).performClick()
        // "current plus !loading && failure == null is latest-read authority."
        // Saved rows stay readable; they cannot choose a new reminder dose or mark it read.
        compose.onNode(isDialog()).assertDoesNotExist()
        Assert.assertTrue(runBlocking { repo.offlineQueue()!!.snapshot() }.isEmpty())
        Assert.assertTrue("a saved notification authorized a network request: ${api.requests}", api.requests.isEmpty())
        compose.onNodeWithText(receipt, substring = true).assertDoesNotExist()
        compose.onNodeWithText("Couldn't refresh your notifications.", substring = true).assertExists()
        compose.shows("Take Metformin")
    }
}
