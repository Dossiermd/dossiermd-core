package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.semantics.SemanticsProperties
import com.dossiermd.MutableRetryClock
import com.dossiermd.data.IntimacyLogCreate
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.VaultDatasets
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The owner's own reproduction: "logging intimacy offline hangs on the modal and freezes
 * instead of saving instantly and syncing later".
 *
 * The dialog used to call `repo.api.logIntimacy` inside a `runCatching` and dismiss whatever
 * came back, so an offline tap lost the entry and a 422 looked like a save. It is now a
 * quick log: known-offline it is captured durably with an idempotency key and says so in
 * place, a rejection keeps its durable receipt parked with review/retry/discard, and the entry
 * belongs to the signed-in person rather than whichever profile happened to be selected.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class IntimacyQuickLogTest {
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var vault: OfflineVault
    // The keyed form stamps its attempt with the SYSTEM clock (production's queue shares it), and the
    // queue refuses to replay ("clock") an entry captured after its own clock's now. This queue's clock is
    // frozen when the class is built, so it starts ahead of every stamp the test makes; a stale
    // `wall` made the capture sit parked with no request and no refusal.
    private val clock = MutableRetryClock(wall = System.currentTimeMillis() + 10 * 60_000L)
    private val base = "families/$FAMILY_ID"
    private val session = testSession()

    /** The day the dialog opens on, read the way the dialog reads it (account timezone). */
    private fun today() = java.time.LocalDate.now(displayZone()).toString()

    private val loggedDay =
        """{"id":"c1","member_id":"mem-1","logged_on":"${java.time.LocalDate.now().minusDays(1)}","sexual_activity":"protected"}"""

    @Before fun setup() {
        OfflineState.markOnline()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
        api = FakeApi()
        vault = OfflineVault(temp.root, { SecretKeySpec(ByteArray(32) { 5 }, "AES") }, retryClock = clock)
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
    }

    @After fun teardown() {
        OfflineState.markOnline()
        api.stop()
        ActivePerson.memberId = null
        PendingAdd.target = null
        PendingNav.route = null
    }

    private var dismissed = false

    private fun inDialog(matcher: SemanticsMatcher) = compose.onNode(matcher and hasAnyAncestor(isDialog()))

    /** The dialog's own hint starts "Saved in Intimacy…", so the receipt must be
     *  waited for as exact text — a substring wait passes before the save has landed. */
    private fun awaitExactly(text: String) = compose.waitUntilShowing(20_000) {
        compose.onAllNodesWithText(text, substring = false).fetchSemanticsNodes().isNotEmpty()
    }

    private fun openDialog(repo: com.dossiermd.data.DossierMDRepository = api.signedInRepository(vault)): com.dossiermd.data.DossierMDRepository {
        compose.renderScreen {
            IntimacyDialog(repo, FAMILY_ID, "mem-1", onDismiss = { dismissed = true })
        }
        compose.onNodeWithText("Log intimacy").assertExists()
        return repo
    }

    /** Case B — already known offline. The entry is captured, not lost, and the dialog
     *  says so where the user is looking instead of closing as if it had been sent. */
    @Test fun knownOfflineIntimacyIsCapturedWithAKeyAndSaysSoInPlace() {
        OfflineState.markOffline(1_788_851_100_000L)
        val repo = openDialog()

        inDialog(hasText("Protected", substring = false) and hasClickAction()).performClick()
        compose.awaitText(OFFLINE_RECEIPT)

        // Nothing went near the wire, and the dialog is still there carrying the receipt.
        Assert.assertTrue("a known-offline capture started a request: ${api.requests}", api.requests.isEmpty())
        compose.onNode(isDialog()).assertExists()
        Assert.assertFalse("the dialog must not close itself on an offline capture", dismissed)

        val queued = runBlocking { repo.offlineQueue()!!.snapshot() }
        Assert.assertEquals(1, queued.size)
        val write = queued.single()
        Assert.assertEquals("intimacy", write.kind)
        Assert.assertEquals("intimacy-log", write.pathSuffix)
        Assert.assertEquals("POST", write.method)
        Assert.assertTrue(
            "a queued write needs a replayable idempotency key: ${write.idempotencyKey}",
            write.idempotencyKey.matches(Regex("[A-Za-z0-9_-]{8,64}")),
        )
        val body = JsonParser.parseString(write.bodyJson).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(today(), body["logged_on"].asString)
        Assert.assertEquals("protected", body["sexual_activity"].asString)

        // The receipt is the end of the flow: acknowledging it is what closes the dialog.
        inDialog(hasText("Done", substring = false) and hasClickAction()).performClick()
        Assert.assertTrue(dismissed)
    }

    @Test fun quickLogNamesItsHistoryAndProvidesAWayToOpenIt() {
        var viewed = false
        val repo = api.repository(vault)
        compose.renderScreen {
            IntimacyDialog(repo, FAMILY_ID, "mem-1",
                onDismiss = {}, onViewHistory = { viewed = true })
        }
        inDialog(hasText("Saved in Intimacy, and never included in reports or shares.")).assertExists()
        inDialog(hasText("View intimacy history") and hasClickAction()).performClick()
        Assert.assertTrue(viewed)
    }

    @Test fun intimacyHistoryShowsDaysWithoutPeriodDataOrCycleTools() {
        api.on("$base/cycle-logs", "[$loggedDay]")
        val vm = testViewModel(api.repository(vault))
        compose.renderScreen {
            CycleScreen(vm,
                session.copy(featureFlags = mapOf("cycle" to false, "intimacy_log" to true)),
                preselectMemberId = "mem-1", intimacyOnly = true)
        }
        compose.awaitText("Protected")
        compose.onNodeWithText("Your logged intimacy days.").assertExists()
        compose.onNodeWithText("Log a day").assertDoesNotExist()
        Assert.assertTrue(api.requestUrls.any { it.contains("intimacy_only=true") })
        Assert.assertTrue(api.requests.none { it.contains("cycle-preference") || it.contains("pregnancies") })
    }

    @Test fun intimacyPageLogsADayItselfAndHidesTheButtonFromAViewer() {
        api.on("$base/cycle-logs", "[$loggedDay]")
        val vm = testViewModel(api.repository(vault))
        val off = session.copy(featureFlags = mapOf("cycle" to false, "intimacy_log" to true))
        compose.renderScreen { CycleScreen(vm, off, preselectMemberId = "mem-1", intimacyOnly = true) }
        compose.awaitText("Protected")
        compose.onNodeWithText("Log intimacy").performClick()
        inDialog(hasText("Unprotected") and hasClickAction()).assertExists()
    }

    @Test fun intimacyPageOffersNoLogButtonToAReadOnlyViewer() {
        api.on("$base/cycle-logs", "[$loggedDay]")
        val vm = testViewModel(api.repository(vault))
        val viewer = testSession(role = "viewer").copy(featureFlags = mapOf("cycle" to false, "intimacy_log" to true))
        compose.renderScreen { CycleScreen(vm, viewer, preselectMemberId = "mem-1", intimacyOnly = true) }
        compose.awaitText("Protected")
        compose.onNodeWithText("Log intimacy").assertDoesNotExist()
    }

    @Test fun aDamagedDayIsListedAndIsTheOnlyOneThisPageDeletes() {
        api.on("$base/cycle-logs", """[$loggedDay,{"id":"bad","member_id":"mem-1","logged_on":"2026-06-01","updated_at":"2026-06-01T08:00:00Z","unreadable":"damaged"}]""")
        api.onMethod("$base/cycle-logs/bad", "DELETE", "", statusCode = 204)
        val off = session.copy(featureFlags = mapOf("cycle" to false, "intimacy_log" to true))
        compose.renderScreen { CycleScreen(testViewModel(api.repository(vault)), off, preselectMemberId = "mem-1", intimacyOnly = true) }
        compose.awaitText(JournalUnreadableCopy.DAMAGED)
        compose.onNodeWithContentDescription("Delete entry").performScrollTo().performClick()
        inDialog(hasText(CYCLE_DAMAGED_DELETE)).assertExists()
        inDialog(hasText("Delete day") and hasClickAction()).performClick()
        compose.waitUntil(5_000) { api.requests.any { it.startsWith("DELETE") && it.contains("cycle-logs/bad") } }
    }

    @Test fun acceptedIntimacyStillShowsSavedWhenTheHistoryReadFails() {
        api.onMethod("$base/intimacy-log", "POST", loggedDay, statusCode = 201)
        api.on("$base/cycle-logs", """{"detail":"Try later"}""", statusCode = 503)
        val repo = api.repository(vault)
        // MainViewModel.restore() signs a token-less app out, and signing out wipes the vault and
        // its queue (CycleDayCaptureTest has the same note). A stored session is what the real
        // app has here; the token store is process-global, so it is cleared again at the end.
        runBlocking { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        try {
            val vm = testViewModel(repo)
            val queue = repo.offlineQueue()!!
            runBlocking {
                repo.logIntimacy(FAMILY_ID, IntimacyLogCreate(
                    member_id = "mem-1",
                    logged_on = java.time.LocalDate.now().minusDays(1).toString(),
                    sexual_activity = "protected",
                ))
            }
            compose.waitUntilShowing(10_000) {
                queue.openedProjection().orEmpty().any { it.confirmedId == "c1" }
            }
            compose.renderScreen {
                CycleScreen(vm, session,
                    preselectMemberId = "mem-1", intimacyOnly = true)
            }
            compose.awaitText("Try again")
            compose.onNodeWithText("Saved", substring = false).assertExists()
            compose.onNodeWithText("Protected", substring = false).assertExists()
            compose.onNodeWithText("Waiting to send", substring = false).assertDoesNotExist()
            Assert.assertFalse(runBlocking { queue.projectionSnapshot() }.single().willReplay)
        } finally {
            runBlocking { repo.tokens.clear() }
        }
    }

    /** A server rejection (a future day is a 422) must never read as a save. */
    @Test fun rejectedIntimacyKeepsTheDialogOpenWithTheErrorAndQueuesNothing() {
        api.onMethod("$base/intimacy-log", "POST", """{"detail":"logged_on is in the future"}""", statusCode = 422)
        val repo = openDialog()

        inDialog(hasText("Unprotected", substring = false) and hasClickAction()).performClick()
        compose.awaitText("logged_on is in the future")

        compose.onNode(isDialog()).assertExists()
        Assert.assertFalse("a rejected write must not dismiss the dialog", dismissed)
        Assert.assertEquals(1, api.requests.count { it == "POST $base/intimacy-log" })
        val refused = runBlocking { repo.offlineQueue()!!.snapshot() }.single()
        Assert.assertEquals(422, refused.failureStatus)
        Assert.assertFalse("a refused capture must not automatically replay", refused.willReplay)
        compose.awaitText("Retry sync") // RefusedEntryActions reads its queue row off the main thread first.
        inDialog(hasText("Retry sync")).assertIsEnabled()
        inDialog(hasText("Discard", substring = false)).assertIsEnabled()
        // The choice is still offered — the draft day is intact and the write can be retried.
        inDialog(hasText("Unprotected", substring = false) and hasClickAction()).assertIsEnabled()

        api.onMethod("$base/intimacy-log", "POST", loggedDay, statusCode = 201)
        inDialog(hasText("Unprotected", substring = false) and hasClickAction()).performClick()
        awaitExactly("Saved")
        inDialog(hasText("Done", substring = false)).performClick()
        Assert.assertTrue(dismissed)
        // A tap after a refusal is a NEW intent: it goes out under its own key (`replaceReviewed`;
        // iOS twin does the same) and replaces the refused copy, whose key is never resent.
        val keys = api.requestIdempotencyKeys.filter { it.first == "$base/intimacy-log" }.map { it.second }
        Assert.assertEquals(2, keys.size)
        Assert.assertEquals(refused.idempotencyKey, keys[0])
        Assert.assertNotEquals("a new intent must not resend the refused key", refused.idempotencyKey, keys[1])
        val posts = api.requestBodies.filter { it.first == "POST" && it.second == "$base/intimacy-log" }
        Assert.assertEquals(2, posts.size)
        Assert.assertEquals(posts[0].third, posts[1].third)
        val after = runBlocking { repo.offlineQueue()!!.projectionSnapshot() }
        Assert.assertEquals(listOf(keys[1]), after.map { it.idempotencyKey })
        Assert.assertEquals("c1", after.single().confirmedId)
    }

    @Test fun reopeningFindsTheStoredRefusalAndReviewsOnlyThisPersonsOriginalDraft() {
        val started = System.currentTimeMillis()
        val repo = api.signedInRepository(vault)
        val day = java.time.LocalDate.now(displayZone()).minusDays(1).toString()
        val body = """{"member_id":"mem-1","logged_on":"$day","sexual_activity":"unprotected"}"""
        val queue = repo.offlineQueue()!!
        val capturedAt = clock.wall - 1_000
        val other = OfflineQueue.PendingWrite("other-person", "intimacy", FAMILY_ID, "intimacy-log",
            body.replace("mem-1", "mem-2"), clock.wall - 2_000, failureStatus = 422,
            failureBody = """{"detail":"Another person's refusal"}""")
        runBlocking {
            queue.enqueue(OfflineQueue.PendingWrite("intimacy-review", "intimacy", FAMILY_ID, "intimacy-log", body, capturedAt))
            queue.setFailure("intimacy-review", 422, """{"detail":"Review this date"}""")
            queue.enqueue(other)
        }
        queue.forget()
        api.onMethod("$base/intimacy-log", "POST", loggedDay, statusCode = 201)
        openDialog(repo)
        compose.awaitText("Review this date")
        compose.onNodeWithText("Another person's refusal").assertDoesNotExist()
        inDialog(hasText("Review entry", substring = false)).performClick()
        inDialog(hasText("Unprotected", substring = false) and hasClickAction()).performClick()
        awaitExactly("Saved")
        val posted = api.requestBodies.single { it.first == "POST" && it.second == "$base/intimacy-log" }.third
        Assert.assertEquals(JsonParser.parseString(body), JsonParser.parseString(posted))
        // Review then tap is a new intent (`replaceReviewed`; the iOS twin does the same): it is
        // captured under its OWN key and the reviewed refusal is replaced, so the original key is gone.
        val sentKey = api.requestIdempotencyKeys.single { it.first == "$base/intimacy-log" }.second
        Assert.assertNotEquals("intimacy-review", sentKey)
        val queued = runBlocking { queue.projectionSnapshot() }
        Assert.assertTrue("the refused copy was replaced", queued.none { it.idempotencyKey == "intimacy-review" })
        val confirmed = queued.single { it.idempotencyKey == sentKey }
        Assert.assertTrue("stamped when re-sent, not the refusal's old time", confirmed.capturedAtEpochMs >= started)
        Assert.assertEquals("c1", confirmed.confirmedId)
        // Another person's stored refusal is never touched.
        Assert.assertEquals(other, runBlocking { queue.snapshot() }.single { it.idempotencyKey == "other-person" })
    }

    /** Re-sending a reviewed EXPIRED refusal never replays the expired capture: the choice is a new intent
     *  (`replaceReviewed`; iOS twin the same), sent once under a fresh key and capture time while
     *  the expired copy is replaced. The draft day and choice are the user's own and carry over. */
    @Test fun reopeningAnExpiredRefusalSendsTheDraftAsAFreshEntryAndReplacesTheExpiredCopy() {
        val repo = api.signedInRepository(vault)
        val body = """{"member_id":"mem-1","logged_on":"${today()}","sexual_activity":"unprotected"}"""
        val queue = repo.offlineQueue()!!
        val original = OfflineQueue.PendingWrite("expired-intimacy", "intimacy", FAMILY_ID, "intimacy-log",
            body, clock.wall - 358L * 86_400_000, failureStatus = 422,
            failureBody = """{"detail":"Review this date"}""")
        runBlocking { queue.enqueue(original) }
        queue.forget()
        api.onMethod("$base/intimacy-log", "POST", loggedDay, statusCode = 201)
        openDialog(repo)
        compose.awaitText("Review this date")
        inDialog(hasText("Review entry", substring = false)).performClick()
        inDialog(hasText("Unprotected", substring = false) and hasClickAction()).performClick()
        awaitExactly("Saved")
        Assert.assertEquals(1, api.requests.count { it == "POST $base/intimacy-log" })
        val sentKey = api.requestIdempotencyKeys.single { it.first == "$base/intimacy-log" }.second
        Assert.assertNotEquals("the expired capture's key must not be replayed", original.idempotencyKey, sentKey)
        val posted = api.requestBodies.single { it.first == "POST" && it.second == "$base/intimacy-log" }.third
        Assert.assertEquals(JsonParser.parseString(body), JsonParser.parseString(posted))
        val queued = runBlocking { queue.projectionSnapshot() }
        Assert.assertTrue("the expired copy was replaced", queued.none { it.idempotencyKey == original.idempotencyKey })
        val sent = queued.single()
        Assert.assertEquals(sentKey, sent.idempotencyKey)
        Assert.assertEquals("c1", sent.confirmedId)
        Assert.assertTrue("a fresh capture time", sent.capturedAtEpochMs > original.capturedAtEpochMs)
        Assert.assertNull(sent.retryBlockedReason)
    }

    /** The standalone intimacy log belongs to the signed-in person. Baseline passed
     *  `selfId` and the web twin mounts `LogIntimacyDialog member={self}`; the redesign had
     *  started writing it against whichever profile was selected, so a parent on a child's
     *  page recorded sexual activity in the child's cycle log. */
    @Test fun theShellLogsIntimacyForTheSignedInPersonNotTheSelectedProfile() {
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true},{"id":"mem-2","display_name":"Maya Ellison"}]""",
        )
        api.on("$base/members/mem-1", """{"id":"mem-1","display_name":"Robert Ellison","is_self":true}""")
        api.on("$base/notifications", "[]").on("$base/usage", "{}")
        api.on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
        api.onMethod("$base/intimacy-log", "POST", loggedDay, statusCode = 201)

        val vm = testViewModel(api.repository())
        compose.renderScreen {
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false)
            }
        }
        // The shell validates the selected person against the loaded roster
        // (`resolvedActivePerson`), so a value set before the roster arrives is discarded: wait
        // for it to settle on self, then select the child, as a user does by opening that
        // profile and coming back to Home.
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-1" }
        compose.settleFakeApi()
        compose.runOnIdle { ActivePerson.memberId = "mem-2" }
        compose.waitForIdle()

        compose.onNodeWithContentDescription("Add something").performClick()
        // The sheet names the person it is "for" — waiting on the CHILD's name is both the
        // readiness signal (the roster landed) and the precondition this regression is about.
        compose.awaitText("For Maya Ellison")
        compose.onNodeWithText("Intimacy", substring = false).performScrollTo().performClick()
        compose.awaitText("Log intimacy")
        // The sheet said "For Maya Ellison"; the dialog must say whose log this actually is.
        inDialog(hasText("Recording for Robert Ellison", substring = false)).assertExists()
        inDialog(hasText("Protected", substring = false) and hasClickAction()).performClick()

        compose.waitUntilShowing(10_000) {
            api.requestBodies.any { it.first == "POST" && it.second == "$base/intimacy-log" }
        }
        val body = JsonParser.parseString(
            api.requestBodies.single { it.first == "POST" && it.second == "$base/intimacy-log" }.third,
        ).asJsonObject
        Assert.assertEquals("mem-1", body["member_id"].asString)
        Assert.assertEquals(today(), body["logged_on"].asString)
        Assert.assertEquals("protected", body["sexual_activity"].asString)
    }

    @Test fun viewingHistoryFromIntimacyReturnsFocusToItsHeading() {
        api.on(
            "$base/members",
            """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
        )
        api.on("$base/notifications", "[]")
            .on("$base/usage", "{}")
            .on("$base/measurements/daily", """{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[]}""")
            .on("$base/cycle-logs", "[]")
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            DossierMDTheme(mode = ThemeMode.LIGHT) {
                MainShell(vm, AuthState.LoggedIn(session), foregroundServices = false)
            }
        }
        compose.waitUntilShowing(20_000) { ActivePerson.memberId == "mem-1" }
        compose.onNodeWithContentDescription("Add something").performClick()
        compose.awaitText("For Robert Ellison")
        compose.onNode(hasText("Intimacy", substring = false) and hasAnyAncestor(isDialog()))
            .performScrollTo().performClick()
        compose.awaitText("Log intimacy")
        compose.onNodeWithText("View intimacy history", substring = false).performClick()
        compose.awaitText("Your logged intimacy days.")
        compose.onNode(
            hasText("Intimacy", substring = false) and
                SemanticsMatcher.keyIsDefined(SemanticsProperties.Heading),
        ).assertIsFocused()
        Assert.assertTrue(api.requestBodies.none { it.first == "POST" })
    }

    /** The target is a write, so a read-only viewer never sees it; it is also gated on the
     *  domain flag and on the unit actually having a personal record to write against. */
    @Test fun noIntimacyTargetForAViewerADisabledDomainOrAUnitWithoutAPersonalRecord() {
        Assert.assertTrue(quickAddTargets(session, "mem-1").any { it.key == "intimacy" })
        Assert.assertTrue(quickAddTargets(testSession(role = "viewer"), "mem-1").isEmpty())
        Assert.assertTrue(
            quickAddTargets(testSession(featureFlags = emptyMap()), "mem-1").none { it.key == "intimacy" },
        )
        Assert.assertTrue(
            quickAddTargets(session.copy(featureFlags = mapOf("intimacy_log" to false)), "mem-1")
                .none { it.key == "intimacy" },
        )
        Assert.assertTrue(
            quickAddTargets(testSession(selfMemberId = null), "mem-1").none { it.key == "intimacy" },
        )
        Assert.assertTrue(
            quickAddTargets(session.copy(me = session.me.copy(hidden_features = listOf("intimacy_log"))), "mem-1")
                .none { it.key == "intimacy" },
        )
    }
}
