package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.dossiermd.data.NativeRefreshFixtures
import com.dossiermd.data.TokenPair
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import org.junit.After
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.junit.rules.TemporaryFolder
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MainViewModelOfflineRecoveryTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private var lastClockTick = System.nanoTime()

    // MockWebServer body delays use real time; advance Robolectric\'s paused main clock by
    // the same elapsed duration so retry/deadline handlers are exercised, not frozen.
    // [scale] > 1 runs the main clock that many times faster than the wall, so a 20 s deadline
    // can be exercised against a few seconds of real body delay.
    private fun pumpMainClock(scale: Long = 1) {
        val now = System.nanoTime()
        val elapsed = (now - lastClockTick) / 1_000_000L
        lastClockTick = now
        ShadowLooper.idleMainLooper(elapsed * scale, java.util.concurrent.TimeUnit.MILLISECONDS)
    }

    @Before fun setup() {
        OfflineState.markOnline()
        val session = testSession()
        api = FakeApi().strict()
            .on("me", Gson().toJson(session.me))
            .on(
                "families/$FAMILY_ID/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
            )
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        // No token is stored, so init settles before this test asks for an explicit live reload.
        vm = testViewModel(api.repository())
        compose.waitUntil(5_000) {
            pumpMainClock()
            vm.auth == AuthState.LoggedOut
        }
    }

    @After fun teardown() {
        try { sessionHarnessCleanup.close() } finally {
            OfflineState.markOnline()
            OfflineState.nowMs = System::currentTimeMillis
            if (::api.isInitialized) api.stop()
        }
    }

    // TWIN: iOS OfflineRecoveryTests.testAnsweredFlag404CannotRestoreSavedEnablement.
    @Test fun answeredFlag404CannotRestoreSavedEnablement() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        compose.runSessionIo {
            repo.tokens.save(TokenPair(access_token = "access", refresh_token = "refresh"))
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession().me))
            vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, "[]")
            vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{\"genetics\":true}")
            vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"rows":[],"complete":true}""")
            vault.queue("user-1").enqueueNow(OfflineQueue.PendingWrite("flag-refusal", "measurement", FAMILY_ID, "measurements", "{}", 1L))
        }
        val before = tmp.root.walkTopDown().filter { it.isFile }.associate {
            it.relativeTo(tmp.root).path to it.readBytes().toList()
        }
        api.on("feature-flags", "{\"detail\":\"feature not available\"}", statusCode = 404)
        vm = testViewModel(repo)
        compose.waitForSessionCondition { vm.restoreError != null || vm.auth is AuthState.LoggedIn }
        assertEquals(AuthState.Loading, vm.auth)
        assertEquals("Couldn't check which pages are available. Try again.", vm.restoreError)
        assertTrue(compose.runSessionIo { repo.hasSession() })
        val after = tmp.root.walkTopDown().filter { it.isFile }.associate {
            it.relativeTo(tmp.root).path to it.readBytes().toList()
        }
        assertTrue("A policy refusal must preserve encrypted snapshots and queued writes", before == after)
        assertFalse(api.requests.any { it.contains("usage") || it.contains("measurements") })
        api.assertNoUnmatchedRequests()
    }

    // TWIN: iOS OfflineRecoveryTests.testAnsweredFlag404RetiresRecoveredEnablement.
    @Test fun answeredFlag404RetiresRecoveredEnablement() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        compose.runSessionIo {
            repo.tokens.save(TokenPair(access_token = "access", refresh_token = "refresh"))
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession().me))
            vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, "[]")
            vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{\"genetics\":true}")
            vault.queue("user-1").enqueueNow(OfflineQueue.PendingWrite("flag-recovery", "measurement", FAMILY_ID, "measurements", "{}", 1L))
        }
        api.on("feature-flags", "{}", statusCode = 503)
        vm = testViewModel(repo)
        compose.waitForSessionCondition { vm.auth is AuthState.LoggedIn }
        assertTrue((vm.auth as AuthState.LoggedIn).session.flag("genetics"))
        // Finish an initial preference publication and fence any older queued ME write.
        compose.runSessionIo { repo.persistDisplayPrefs((vm.auth as AuthState.LoggedIn).session.me) }
        val before = tmp.root.walkTopDown().filter { it.isFile }.associate { it.path to it.readBytes().toList() }
        api.on("feature-flags", "{\"detail\":\"feature not available\"}", statusCode = 404)
        compose.runOnIdle { vm.onAppForegrounded(); vm.reloadSession() }
        compose.waitForSessionCondition {
            (vm.auth as? AuthState.LoggedIn)?.session?.flagResolution == com.dossiermd.data.FlagResolution.ERROR
        }
        val current = (vm.auth as AuthState.LoggedIn).session
        assertFalse(current.flag("genetics"))
        assertFalse(current.featureFlagsLive)
        assertTrue(compose.runSessionIo { repo.hasSession() })
        val after = tmp.root.walkTopDown().filter { it.isFile }.associate { it.path to it.readBytes().toList() }
        assertTrue("A policy refusal must preserve encrypted snapshots and queued writes", before == after)
        assertFalse(api.requests.any { it.contains("measurements") })
        api.assertNoUnmatchedRequests()
    }

    private fun signedIn() {
        vm = compose.loggedInTestViewModel(api.repository())
        compose.runOnIdle { vm.onAppForegrounded() }
    }

    // TWIN: iOS OfflineRecoveryTests.testOnlineSignalObservesTheAdoptedSession.
    @Test fun recoveryKeepsOfflineUntilSessionAdoptionFinishes() {
        signedIn()
        val publication = vm.repo.tokens.reminderPublication
        compose.runSessionIo { vm.awaitReminderTeardown() }
        compose.runOnIdle {
            assertTrue(publication.bind(
                com.dossiermd.notify.ReminderScope("user-1", FAMILY_ID),
                checkNotNull(vm.repo.tokens.reminderAdoptionIdentity()),
            ))
        }
        val entered = java.util.concurrent.atomic.AtomicBoolean()
        val release = java.util.concurrent.CountDownLatch(1)
        publication.delivery.beforeClear = {
            entered.set(true)
            check(release.await(10, java.util.concurrent.TimeUnit.SECONDS))
        }
        val retirement = publication.retire()
        var now = 1_000_000L
        OfflineState.nowMs = { now }
        val fresh = testSession(displayName = "Adopted account").me.copy(date_style = "mdy")
        api.on("me", Gson().toJson(fresh))
        val previousFormat = DateFormatPrefs.context
        try {
            compose.waitForSessionCondition { entered.get() }
            compose.runOnIdle { OfflineState.markOffline(1_234L); now += 60_000L; vm.reloadSession() }
            val version = OfflineState.recoveryVersion
            compose.waitForSessionCondition {
                api.requests.contains("GET families/$FAMILY_ID/usage") && !vm.recovering
            }
            assertFalse(retirement.isFinished)
            assertTrue("An online signal must not precede the adopted session", OfflineState.offline)
            assertEquals(version, OfflineState.recoveryVersion)
            assertEquals("Robert Ellison", (vm.auth as AuthState.LoggedIn).session.me.display_name)
            assertEquals(previousFormat, DateFormatPrefs.context)

            // Cancellation while adoption is suspended must not publish either profile or format.
            compose.runOnIdle { vm.onAppBackgrounded() }
            release.countDown()
            compose.runSessionIo { retirement.finish() }
            assertTrue(OfflineState.offline)
            assertEquals(version, OfflineState.recoveryVersion)
            assertEquals("Robert Ellison", (vm.auth as AuthState.LoggedIn).session.me.display_name)
            assertEquals(previousFormat, DateFormatPrefs.context)

            compose.runOnIdle { vm.onAppForegrounded() }
            compose.waitForSessionCondition { !OfflineState.offline }
            assertEquals("Adopted account", (vm.auth as AuthState.LoggedIn).session.me.display_name)
            assertEquals("mdy", DateFormatPrefs.dateStyle)
            assertEquals(version + 1, OfflineState.recoveryVersion)
        } finally {
            release.countDown()
            publication.delivery.beforeClear = null
            compose.runSessionIo { retirement.finish() }
        }
    }

    // TWIN: OfflineRecoveryTests.testEmptyRestoreFinishesItsOwnSessionCleanup.
    @Test fun emptyRestoreFinishesItsOwnSessionCleanup() {
        val restore = org.robolectric.util.ReflectionHelpers.getField<kotlinx.coroutines.Job>(vm, "restoreJob")
        compose.waitForSessionCondition { restore.isCompleted }
        assertFalse("Session teardown cancelled its own restore", restore.isCancelled)
        assertEquals(AuthState.LoggedOut, vm.auth)
        assertNull(vm.restoreError)
        assertFalse(vm.unlocking)
        assertTrue(compose.runSessionIo { vm.repo.tokens.credentialState() } is com.dossiermd.data.CredentialLoadState.Absent)
        assertTrue(api.requests.isEmpty())
    }

    private fun unlockWithRefreshOnly() = compose.runSessionIo {
        NativeRefreshFixtures.armPinSession(vm.repo.tokens, TokenPair("access", "sealed-refresh"))
        NativeRefreshFixtures.unlockPinSession(vm.repo.tokens)
        assertTrue(vm.repo.tokens.credentialState() is com.dossiermd.data.CredentialLoadState.RefreshOnly)
        assertTrue(vm.repo.tokens.rotationReady(requireNotNull(vm.repo.tokens.refreshOwner())))
    }

    @Test fun signedInHarnessReplacesPriorFixtureWithDurableCredentials() {
        signedIn()
        val previous = requireNotNull(vm.repo.tokens.refreshOwner())
        compose.runOnIdle { vm.onAppBackgrounded() }
        vm = compose.loggedInTestViewModel(vm.repo)
        assertTrue(vm.repo.tokens.refreshOwner()?.generation != previous.generation)
        val reopened = com.dossiermd.data.TokenStore(org.robolectric.RuntimeEnvironment.getApplication(), apiBase = { api.baseUrl })
        compose.runSessionIo {
            assertTrue(reopened.loadCredentials() is com.dossiermd.data.CredentialLoadState.Present)
            assertTrue(reopened.accessToken() == "access")
            assertTrue(reopened.refreshToken() == "refresh")
        }
        assertTrue(api.requests.isEmpty())
    }

    // TWIN: iOS OfflineRecoveryTests.testStyleSavePreservesRecoveryDatasetPublication.
    @Test fun styleSavePreservesRecoveryDatasetPublication() {
        val initial = testSession().me.copy(country = "GB", timezone = "UTC")
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.repository(vault)
        val gate = ControlledResponse()
        api.on("me", Gson().toJson(initial))
            .onMethodResponse("families/$FAMILY_ID/measurements", "GET") { gate.respond("[]") }
            .onMethodResponse("me", "PATCH") {
                val updated = Gson().toJson(initial.copy(date_style = "mdy"))
                api.on("me", updated)
                okhttp3.mockwebserver.MockResponse().setHeader("Content-Type", "application/json").setBody(updated)
            }
        vm = compose.loggedInTestViewModel(repo, testSession().copy(me = initial))
        compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        vault.setActiveScope(initial.id, FAMILY_ID)
        try {
            compose.runOnIdle { vm.onAppForegrounded(); vm.reloadSession() }
            compose.waitUntil(5_000) { pumpMainClock(); gate.isPending }
            assertNull(vault.read(initial.id, FAMILY_ID, VaultDatasets.MEASUREMENTS))
            // A confirmed PATCH is visible to the readiness refresh's subsequent /me read.
            // TWIN: iOS testStyleSavePreservesRecoveryDatasetPublication updates this GET too.
            api.on("me", Gson().toJson(initial.copy(date_style = "mdy")))
            compose.runOnIdle { vm.updateDateStyle("mdy") }
            compose.waitUntil(5_000) { pumpMainClock(); vm.formatSaveReceipt == "Saved" }
            compose.waitUntil(5_000) {
                pumpMainClock()
                vault.read(initial.id, FAMILY_ID, VaultDatasets.ME)?.first?.let {
                    Gson().fromJson(it, com.dossiermd.data.Me::class.java).date_style == "mdy"
                } == true
            }
            assertTrue(gate.isPending)
            assertNull(vault.read(initial.id, FAMILY_ID, VaultDatasets.MEASUREMENTS))
            gate.release()
            compose.waitUntil(5_000) { pumpMainClock(); vault.read(initial.id, FAMILY_ID, VaultDatasets.MEASUREMENTS) != null }
            assertEquals("[]", vault.read(initial.id, FAMILY_ID, VaultDatasets.MEASUREMENTS)?.first)
            assertEquals("mdy", Gson().fromJson(vault.read(initial.id, FAMILY_ID, VaultDatasets.ME)!!.first, com.dossiermd.data.Me::class.java).date_style)
        } finally { gate.release() }
    }

    @Test fun foregroundRecoversWhenServerReturnsWithoutAnotherLifecycleEvent() {
        signedIn()
        compose.renderScreen { OfflineBanner(onRetry = vm::reloadSession) }
        api.on("me", "{}", statusCode = 503)
        val foreground = org.robolectric.util.ReflectionHelpers.getField<androidx.compose.runtime.MutableState<Boolean>>(vm, "foreground\$delegate")
        compose.runOnIdle {
            assertTrue(vm.auth is AuthState.LoggedIn)
            assertFalse(vm.locked)
            assertTrue(foreground.value)
            // Commit apply notifications explicitly: this test owns the snapshot write,
            // while production snapshotFlow must still detect it and start recovery.
            androidx.compose.runtime.snapshots.Snapshot.withMutableSnapshot {
                OfflineState.markOffline(1_234L)
            }
        }
        try {
            compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError(
                "Automatic recovery did not start: auth=${vm.auth}, offline=${OfflineState.offline}, " +
                    "locked=${vm.locked}, foreground=${foreground.value}, " +
                    "recoveryJob=${org.robolectric.util.ReflectionHelpers.getField<kotlinx.coroutines.Job?>(vm, "recoveryJob")}, " +
                    "requests=${api.requests}",
                error,
            )
        }
        assertTrue(OfflineState.offline)
        api.on("me", Gson().toJson(testSession(displayName = "Recovered account").me))
        compose.waitUntil(15_000) {
            pumpMainClock()
            (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Recovered account" &&
                !OfflineState.offline
        }
    }

    /**
     * The offline flag used to flap on a slow link. One heavy read ran out its
     * vault attempt and flipped the app offline; recovery's three small reads answered a second
     * later; `markOnline` bumped `recoveryVersion`, every mounted read re-ran, the heavy one stalled
     * again — a ~12 s cycle, indefinitely, each lap tearing down Home and restarting the vault sweep.
     *
     * An automatic answer inside the minimum dwell must not end the episode. The dwell is measured
     * on [OfflineState.nowMs], so a frozen clock holds it open for as long as the test likes.
     */
    @Test fun recoveryCannotEndAnOfflineEpisodeYoungerThanTheMinimumDwell() {
        signedIn()
        var now = 1_000_000L
        OfflineState.nowMs = { now }
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        val version = OfflineState.recoveryVersion
        // The server answers at once — recovery's whole session read lands inside the dwell.
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET families/$FAMILY_ID/usage") }
        val until = System.nanoTime() + 1_000_000_000L
        compose.waitUntil(3_000) { pumpMainClock(); System.nanoTime() >= until }
        assertTrue("an automatic answer inside the dwell must not end the offline episode", OfflineState.offline)
        assertEquals("nor sweep every mounted read", version, OfflineState.recoveryVersion)

        now += 60_000L
        compose.waitUntil(10_000) { pumpMainClock(); !OfflineState.offline }
        assertEquals("the exit is still exactly one recovery sweep", version + 1, OfflineState.recoveryVersion)
        assertTrue(
            "the exit is backed by an answer from AFTER the dwell, not the one it waited out",
            api.requests.count { it == "GET me" } >= 2,
        )
    }

    /** Recovery has a live answer inside the minimum dwell when something else ends the episode, and
     *  no later read succeeds. */
    private fun anotherReadEndsTheEpisodeInsideTheDwell(meanwhile: () -> Unit = {}) {
        signedIn()
        OfflineState.nowMs = { 1_000_000L }
        api.on("me", Gson().toJson(testSession().me.copy(display_name = "Live account")))
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET families/$FAMILY_ID/usage") }
        val until = System.nanoTime() + 500_000_000L
        compose.waitUntil(3_000) { pumpMainClock(); System.nanoTime() >= until }
        assertTrue(OfflineState.offline)
        api.on("me", "{}", statusCode = 503)
        compose.runOnIdle { meanwhile(); OfflineState.markOnline() }
    }

    private fun shownName() = (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name

    // TWIN: iOS OfflineRecoveryTests.testAnAnswerInsideTheDwellIsUsedWhenSomethingElseEndsTheEpisode.
    @Test fun anAnswerInsideTheDwellIsUsedWhenSomethingElseEndsTheEpisode() {
        anotherReadEndsTheEpisodeInsideTheDwell()
        compose.waitUntil(10_000) { pumpMainClock(); shownName() == "Live account" }
        assertEquals("no second read was needed", 1, api.requests.count { it == "GET me" })
    }

    @Test fun anAnswerInsideTheDwellDoesNotReplaceANewerSession() {
        anotherReadEndsTheEpisodeInsideTheDwell {
            val session = checkNotNull((vm.auth as? AuthState.LoggedIn)?.session)
            org.robolectric.util.ReflectionHelpers.callInstanceMethod<Any>(vm, "publishSession",
                org.robolectric.util.ReflectionHelpers.ClassParameter.from(com.dossiermd.data.Session::class.java,
                    session.copy(me = session.me.copy(display_name = "Newer account"))))
        }
        compose.waitUntil(10_000) { pumpMainClock(); api.requests.count { it == "GET me" } > 1 }
        assertEquals("Newer account", shownName())
    }

    // TWIN: iOS OfflineRecoveryTests.testAReloadAskedForInsideTheDwellIsReadAgain.
    @Test fun aReloadAskedForInsideTheDwellIsReadAgain() {
        anotherReadEndsTheEpisodeInsideTheDwell {
            api.on("me", Gson().toJson(testSession().me.copy(display_name = "Changed account")))
            vm.reloadSession()
        }
        compose.waitUntil(10_000) { pumpMainClock(); shownName() == "Changed account" }
    }

    /**
     * ONE `RECOVERY_DEADLINE_MS` used to cover the token mint AND
     * `loadSession`'s four sequential reads, with the mint's own `RECOVERY_DEADLINE_MS` nested
     * inside that same budget where it could never fire first. On a link where every call takes
     * several seconds, each read succeeded while recovery — arithmetically — never could, attempt
     * after attempt, and the app stayed offline on a connection that was answering.
     *
     * The main clock runs [SLOW_LINK_SCALE]× faster than the wall here, so to the deadlines the mint
     * takes 2 s and each read 6 s: every call is well under its own 20 s, while the four reads
     * alone (24 s) are past the old single budget on every attempt. The mint is kept short because
     * it opens the connection, and a cold first call costs real time the scaled clock multiplies.
     */
    @Test fun recoverySucceedsWhenEachCallIsSlowButUnderItsOwnDeadline() {
        signedIn()
        unlockWithRefreshOnly()
        val call = 6_000L / SLOW_LINK_SCALE
        api.onMethod(
            "auth/refresh",
            "POST",
            """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""",
            bodyDelayMs = 2_000L / SLOW_LINK_SCALE,
        )
            .on("me", Gson().toJson(testSession(displayName = "Slow link").me), bodyDelayMs = call)
            .on(
                "families/$FAMILY_ID/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
                bodyDelayMs = call,
            )
            .on("feature-flags", "{}", bodyDelayMs = call)
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()), bodyDelayMs = call)
        // The exit dwell is not what this test is about: let it pass at once.
        var now = 1_000_000L
        OfflineState.nowMs = { now }
        pumpMainClock()
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession(); now += 60_000L }
        try {
            compose.waitUntil(20_000) {
                pumpMainClock(SLOW_LINK_SCALE)
                !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Slow link"
            }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError(
                "recovery never finished on a link where every call answered inside its own deadline: " +
                    "requests=${api.requests}",
                error,
            )
        }
        assertEquals("Slow link", (vm.auth as AuthState.LoggedIn).session.me.display_name)
        assertEquals("the first attempt was enough", 1, api.requests.count { it == "GET me" })
        assertEquals(1, api.requests.count { it == "POST auth/refresh" })
    }

    /**
     * The recovery loop's token mint is refused as `refresh_expired`. The user
     * must sign in again, but the entries they logged offline are kept for that sign-in rather than
     * wiped with the session, and the sign-in form says so.
     */
    @Test fun aRecoveryThatFindsTheRefreshExpiredKeepsTheQueue() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { it.toByte() }, "AES") }
        vm = compose.loggedInTestViewModel(api.repository(vault))
        // After the tokenless restore, which clears the device on its way to logged out.
        seedSavedVault(vault)
        compose.runSessionIo {
            vault.queue("user-1").enqueue(
                OfflineQueue.PendingWrite(
                    idempotencyKey = "queued-key-1",
                    kind = "measurement",
                    familyId = FAMILY_ID,
                    pathSuffix = "measurements",
                    bodyJson = """{"member_id":"mem-1","metric_type":"weight","value":71}""",
                    capturedAtEpochMs = 1_788_851_100_000L,
                ),
            )
        }
        // Unlocked offline: only the refresh token is in memory, so recovery has to mint first.
        unlockWithRefreshOnly()
        api.onMethod(
            "auth/refresh",
            "POST",
            """{"detail":{"code":"refresh_expired","message":"Please sign in again."}}""",
            statusCode = 401,
        )
        compose.runOnIdle { vm.onAppForegrounded() }
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }

        // The rejection path publishes LoggedOut first and picks the form's copy one IO hop later
        // (a sign-in started in that hop owns the form), so wait for the copy as well.
        compose.waitUntil(10_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut && vm.loginError != null }
        assertEquals(SESSION_EXPIRED_KEEPS_ENTRIES, vm.loginError)
        assertNull(compose.runSessionIo { vm.repo.tokens.refreshToken() })
        assertEquals("user-1", vault.heldUser())
        assertNull("held data is not served until the same user signs in", vault.activeScope())
        assertEquals(1, compose.runSessionIo { OfflineQueue(tmp.root, vault.key, "user-1").snapshot().size })
    }

    /**
     * The banner half. Its Retry used to be `enabled = !recovering`, and
     * `recovering` stayed true through the whole backoff wait — a permanently disabled "Retrying…"
     * for as long as the app was offline — and even when tapped it never armed
     * [OfflineState.retry], so it could not lift the exit dwell or let the next read through the
     * known-offline short-circuit.
     *
     * The dwell clock is frozen, so the episode can end only through the user's retry; the
     * main clock is not advanced after the failed attempt, so the loop is provably in its backoff
     * wait when the button is checked.
     */
    @Test fun theBannerRetryStaysTappableThroughTheBackoffAndEndsTheEpisodeAtOnce() {
        signedIn()
        OfflineState.nowMs = { 1_000_000L }
        api.on("me", """{"detail":"down"}""", statusCode = 503)
        compose.renderScreen { OfflineBanner(retrying = vm.recovering, onRetry = vm::reloadSession) }
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); api.requests.contains("GET me") }
        // Until the failed attempt has settled — not a fixed 500 ms, which a loaded machine can miss.
        // The main clock never advances here, so the loop cannot leave its backoff wait meanwhile.
        try {
            compose.waitUntil(5_000) {
                ShadowLooper.idleMainLooper()
                compose.onAllNodesWithText("Retry").fetchSemanticsNodes().isNotEmpty()
            }
        } catch (_: ComposeTimeoutException) { /* asserted just below, with the reason */ }
        assertEquals(
            "while recovery waits out its backoff the banner must offer Retry, not a dead \"Retrying…\"",
            1,
            compose.onAllNodesWithText("Retry").fetchSemanticsNodes().size,
        )
        compose.onNodeWithText("Retry").assertIsEnabled()

        api.on("me", Gson().toJson(testSession(displayName = "Back on").me))
        compose.onNodeWithText("Retry").performClick()
        try {
            compose.waitUntil(5_000) {
                ShadowLooper.idleMainLooper()
                !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Back on"
            }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError(
                "the banner's Retry must end the episode at once, dwell or not: requests=${api.requests}",
                error,
            )
        }
        assertEquals("Back on", (vm.auth as AuthState.LoggedIn).session.me.display_name)
    }

    /**
     * The stuck attempt. Each session read is bounded on its own, but an attempt
     * is several of them end to end, so it can still run for far longer than one round trip's
     * [com.dossiermd.data.offline.OfflinePolicy.RECOVERY_DEADLINE_MS] with every read inside its own
     * bound. The banner showed a disabled "Retrying…" for all of it, and a tap or a network return
     * only woke a loop still inside that attempt, so the app stayed offline after the link came back.
     * Past one round trip's deadline the banner takes a tap again, and the tap starts a fresh attempt
     * instead.
     *
     * The first read answers after half a deadline and the second stalls, so at the moment the tap
     * lands no read has run out its own bound: only the attempt-level backstop can let it through.
     * The dwell clock is frozen, so only the user's retry can end the episode.
     */
    @Test fun anAttemptStuckPastOneRoundTripsDeadlineCanBeRetried() {
        signedIn()
        OfflineState.nowMs = { 1_000_000L }
        val deadline = com.dossiermd.data.offline.OfflinePolicy.RECOVERY_DEADLINE_MS
        val members = "families/$FAMILY_ID/members"
        api.on("me", Gson().toJson(testSession(displayName = "Stuck").me), bodyDelayMs = 3_000)
            .on(members, """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""", bodyDelayMs = 9_000)
        compose.renderScreen { OfflineBanner(retrying = vm.recovering, onRetry = vm::reloadSession) }
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); api.requests.contains("GET me") }
        // A young attempt keeps the short-circuit: the tap would only wake a loop that is already reading.
        compose.onNodeWithText("Retrying…").assertIsNotEnabled()

        // Half a deadline passes while `me` is still on the wire; it then answers, and `members` starts
        // its own full deadline from there.
        ShadowLooper.idleMainLooper(deadline / 2, java.util.concurrent.TimeUnit.MILLISECONDS)
        assertFalse("`me` answered before the clock moved; the test proves nothing", api.requests.contains("GET $members"))
        assertTrue("`me` never answered", waitInRealTime(5_000) { api.requests.contains("GET $members") })

        ShadowLooper.idleMainLooper(deadline / 2 + 1_000L, java.util.concurrent.TimeUnit.MILLISECONDS)
        compose.onNodeWithText("Retry").assertIsEnabled()

        api.on("me", Gson().toJson(testSession(displayName = "Back on").me))
            .on(members, """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""")
        compose.onNodeWithText("Retry").performClick()
        try {
            compose.waitUntil(5_000) {
                ShadowLooper.idleMainLooper()
                !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Back on"
            }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError("the tap never replaced the stuck attempt: requests=${api.requests}", error)
        }
        assertEquals("Back on", (vm.auth as AuthState.LoggedIn).session.me.display_name)
        assertEquals("one stuck attempt, one fresh attempt", 2, api.requests.count { it == "GET me" })
    }

    /**
     * Each session read is bounded on ITS OWN: recovery passes
     * [com.dossiermd.data.offline.OfflinePolicy.RECOVERY_DEADLINE_MS] to `loadSession` as a per-call
     * deadline. Their sum used to be the only bound, so one read could take all four reads' share and
     * still count: the attempt adopted an answer 20 s late while every other read was instant. Now
     * that read fails the attempt at its own deadline, though the attempt as a whole is nowhere near
     * the old sum, and the loop backs off and reads again.
     *
     * Virtual time only moves when the test moves it, so the late answer lands (in real time) after
     * the main clock has passed the deadline. The server is down for any attempt after the first, so
     * only that late answer could end the episode. The dwell is past, so adopting it would end the
     * episode at once.
     */
    @Test fun aSingleReadPastItsOwnDeadlineFailsTheAttemptThoughTheTotalIsSmall() {
        signedIn()
        var now = 1_000_000L
        OfflineState.nowMs = { now }
        api.on("me", Gson().toJson(testSession(displayName = "Late").me), bodyDelayMs = 3_000)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession(); now += 60_000L }
        assertTrue("recovery never asked", waitInRealTime(5_000) { api.requests.contains("GET me") })
        // The first request already has its late answer; any attempt after it finds the server down.
        api.on("me", """{"detail":"down"}""", statusCode = 503)

        ShadowLooper.idleMainLooper(
            com.dossiermd.data.offline.OfflinePolicy.RECOVERY_DEADLINE_MS + 1_000L,
            java.util.concurrent.TimeUnit.MILLISECONDS,
        )
        // Past the moment the late `me` would have answered, in real time, with the main clock held.
        waitInRealTime(4_500) { false }
        assertTrue(
            "recovery adopted a read that answered after its own deadline: requests=${api.requests}",
            OfflineState.offline,
        )
        assertEquals("Robert Ellison", (vm.auth as AuthState.LoggedIn).session.me.display_name)

        api.on("me", Gson().toJson(testSession(displayName = "Back on").me))
        compose.runOnIdle { vm.reloadSession() }
        try {
            compose.waitUntil(5_000) {
                ShadowLooper.idleMainLooper()
                !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Back on"
            }
        } catch (error: ComposeTimeoutException) {
            throw AssertionError("the loop never read again after the failed attempt: requests=${api.requests}", error)
        }
        assertEquals("Back on", (vm.auth as AuthState.LoggedIn).session.me.display_name)
    }

    /** Wait in REAL time while running what is due on the main looper WITHOUT moving its clock.
     *  `compose.waitUntil` advances the main clock a frame per poll, so over a few seconds a backoff
     *  or a deadline the test means to hold still would run out behind its back. */
    private fun waitInRealTime(timeoutMs: Long, condition: () -> Boolean): Boolean {
        val until = System.nanoTime() + timeoutMs * 1_000_000L
        while (System.nanoTime() < until) {
            ShadowLooper.idleMainLooper()
            if (condition()) return true
            Thread.sleep(10)
        }
        ShadowLooper.idleMainLooper()
        return condition()
    }

    @Test fun retryMintsMissingAccessBeforeFetchingSession() {
        signedIn()
        unlockWithRefreshOnly()
        api.onMethod("auth/refresh", "POST", """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""")
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        // 10 s: an instant answer now waits out OfflineState.MIN_DWELL_MS and is read again.
        compose.waitUntil(10_000) {
            pumpMainClock()
            !OfflineState.offline
        }
        assertEquals("POST auth/refresh", api.requests.first())
        assertEquals("new-access", compose.runSessionIo { vm.repo.tokens.accessToken() })
        compose.runSessionIo {
            NativeRefreshFixtures.unlockPinSession(vm.repo.tokens)
            assertTrue(vm.repo.tokens.credentialState() is com.dossiermd.data.CredentialLoadState.RefreshOnly)
            assertTrue(vm.repo.tokens.refreshToken() == "new-refresh")
            assertTrue(vm.repo.tokens.rotationReady(requireNotNull(vm.repo.tokens.refreshOwner())))
        }
    }

    @Test fun bareSessionRead401PreservesCredentialsBecauseRefreshMayBeUnreachable() {
        signedIn()
        api.on("me", "{}", statusCode = 401)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.count { it == "GET me" } >= 2 }
        assertTrue(vm.auth is AuthState.LoggedIn)
        assertTrue(OfflineState.offline)
        assertTrue(compose.runSessionIo { vm.repo.hasSession() })
    }

    @Test fun confirmedRefreshRejectionEndsOnlyTheCurrentSession() {
        signedIn()
        unlockWithRefreshOnly()
        api.onMethod("auth/refresh", "POST", "{}", statusCode = 403)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut }
        assertFalse(compose.runSessionIo { vm.repo.hasSession() })
    }

    @Test fun explicitSessionRead403EndsTheCurrentSession() {
        signedIn()
        api.on("me", "{}", statusCode = 403)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut }
        assertFalse(compose.runSessionIo { vm.repo.hasSession() })
    }

    @Test fun repeatedRetriesShareOneInFlightSessionLoadAndAllowSlowSuccess() {
        signedIn()
        api.on("me", Gson().toJson(testSession(displayName = "Slow receipt").me), bodyDelayMs = 4_500)
        compose.runOnIdle {
            OfflineState.markOffline(1_234L)
            repeat(5) { vm.reloadSession(); vm.refreshAccessIfMissing() }
        }
        compose.waitUntil(10_000) {
            pumpMainClock()
            (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Slow receipt" && !OfflineState.offline
        }
        assertEquals(1, api.requests.count { it == "GET me" })
    }

    // TWIN: iOS OfflineRecoveryTests.testAReloadEndedByAnotherReadIsTriedAgain.
    @Test fun aReloadEndedByAnotherReadIsTriedAgain() {
        signedIn()
        for (offline in listOf(true, false)) {
            val name = "Fresh account, offline $offline"
            api.on("me", Gson().toJson(testSession(displayName = name).me), bodyDelayMs = 500)
            val before = api.requests.count { it == "GET me" }
            compose.runOnIdle { if (offline) OfflineState.markOffline(1_234L); vm.reloadSession() }
            compose.waitUntil(5_000) { pumpMainClock(); api.requests.count { it == "GET me" } > before }
            vm.repo.invalidateFeatureFlags()
            compose.waitUntil(15_000) {
                pumpMainClock()
                !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == name
            }
        }
    }

    @Test fun recoveryAllowsATokenRefreshLongerThanTheStartupUiBudget() {
        signedIn()
        unlockWithRefreshOnly()
        api.onMethod("auth/refresh", "POST", """{"access_token":"new-access","refresh_token":"new-refresh","token_type":"bearer"}""", bodyDelayMs = 4_500)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(10_000) { pumpMainClock(); !OfflineState.offline }
        assertEquals(1, api.requests.count { it == "POST auth/refresh" })
        assertEquals("new-access", compose.runSessionIo { vm.repo.tokens.accessToken() })
    }

    @Test fun logoutDuringTokenMintCannotPublishOldCredentials() {
        signedIn()
        unlockWithRefreshOnly()
        api.onMethod("auth/refresh", "POST", """{"access_token":"old-access","refresh_token":"old-refresh","token_type":"bearer"}""", bodyDelayMs = 500)
        api.onMethod("auth/logout", "POST", "{}")
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("POST auth/refresh") }
        compose.runOnIdle { vm.logout() }
        compose.waitUntil(5_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut }
        val until = System.nanoTime() + 700_000_000L
        compose.waitUntil(2_000) { pumpMainClock(); System.nanoTime() >= until }
        assertFalse(compose.runSessionIo { vm.repo.hasSession() })
        assertNull(compose.runSessionIo { vm.repo.tokens.accessToken() })
    }

    @Test fun logoutCancelsAnInFlightRecoveryInsteadOfRestoringOldAccount() {
        signedIn()
        api.on("me", Gson().toJson(testSession(displayName = "Old account").me), bodyDelayMs = 1_000)
        api.onMethod("auth/logout", "POST", "{}")
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        compose.runOnIdle { vm.logout() }
        compose.waitUntil(5_000) { pumpMainClock(); vm.auth == AuthState.LoggedOut }
        // Let the delayed network response finish; it must not reopen the old account.
        val until = System.nanoTime() + 1_500_000_000L
        compose.waitUntil(3_000) { pumpMainClock(); System.nanoTime() >= until }
        assertEquals(AuthState.LoggedOut, vm.auth)
        assertFalse(compose.runSessionIo { vm.repo.hasSession() })
    }

    @Test fun backgroundCancelsRecoveryAndForegroundResumesIt() {
        signedIn()
        api.on("me", Gson().toJson(testSession(displayName = "Fresh account").me), bodyDelayMs = 1_000)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        compose.runOnIdle { vm.onAppBackgrounded() }
        val until = System.nanoTime() + 1_500_000_000L
        compose.waitUntil(3_000) { pumpMainClock(); System.nanoTime() >= until }
        assertTrue(OfflineState.offline)
        assertEquals("Robert Ellison", (vm.auth as AuthState.LoggedIn).session.me.display_name)
        api.on("me", Gson().toJson(testSession(displayName = "Fresh account").me))
        compose.runOnIdle { vm.onAppForegrounded() }
        compose.waitUntil(5_000) {
            pumpMainClock()
            !OfflineState.offline && (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Fresh account"
        }
        assertEquals("Fresh account", (vm.auth as AuthState.LoggedIn).session.me.display_name)
    }

    @Test fun recoveryCannotReplaceADifferentAccountAdoptedWhileRequestWasInFlight() {
        signedIn()
        api.on("me", Gson().toJson(testSession(displayName = "Old account").me), bodyDelayMs = 1_000)
        compose.runOnIdle { OfflineState.markOffline(1_234L); vm.reloadSession() }
        compose.waitUntil(5_000) { pumpMainClock(); api.requests.contains("GET me") }
        val replacement = testSession().let { it.copy(me = it.me.copy(id = "other-user", display_name = "Other account")) }
        compose.runOnIdle {
            org.robolectric.util.ReflectionHelpers.getField<androidx.compose.runtime.MutableState<AuthState>>(vm, "auth\$delegate").value = AuthState.LoggedIn(replacement)
        }
        val until = System.nanoTime() + 1_500_000_000L
        compose.waitUntil(3_000) { pumpMainClock(); System.nanoTime() >= until }
        assertEquals("Other account", (vm.auth as AuthState.LoggedIn).session.me.display_name)
        assertTrue(OfflineState.offline)
    }

    @Test fun successfulFullSessionReloadClearsOfflineBanner() {
        signedIn()
        OfflineState.markOffline(1_234L)
        compose.renderScreen { OfflineBanner() }
        compose.onNodeWithText("Offline", substring = true).assertExists()

        vm.reloadSession()

        // 10 s: an instant answer now waits out OfflineState.MIN_DWELL_MS and is read again.
        compose.waitUntil(10_000) {
            pumpMainClock()
            vm.auth is AuthState.LoggedIn && !OfflineState.offline
        }
        assertFalse(OfflineState.offline)
        assertNull(OfflineState.snapshotAt)
        compose.onNodeWithText("Offline", substring = true).assertDoesNotExist()
        api.assertNoUnmatchedRequests()
    }

    @Test fun retryUsesLiveApiInsteadOfTheKnownOfflineSnapshot() {
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        val vault = OfflineVault(tmp.root) { key }.also {
            it.setActiveScope("user-1", FAMILY_ID)
            it.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession(displayName = "Saved account").me))
            it.write(
                "user-1",
                FAMILY_ID,
                VaultDatasets.MEMBERS,
                """[{"id":"mem-1","display_name":"Saved person","is_self":true}]""",
            )
            it.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
        }
        vm = compose.loggedInTestViewModel(api.repository(vault))
        compose.runSessionIo { vm.repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        compose.runOnIdle { vm.onAppForegrounded() }
        OfflineState.markOffline(1_234L)

        vm.reloadSession()

        // 10 s: an instant answer now waits out OfflineState.MIN_DWELL_MS and is read again.
        compose.waitUntil(10_000) {
            pumpMainClock()
            (vm.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Robert Ellison" &&
                !OfflineState.offline
        }
        assertFalse(OfflineState.offline)
        org.junit.Assert.assertTrue(api.requests.contains("GET me"))
        api.assertNoUnmatchedRequests()
    }

    @Test fun coldStartWithoutCredentialsWipesAnOrphanedVault() {
        val vault = savedVault()

        vm = testViewModel(api.repository(vault))

        compose.waitUntil(5_000) {
            pumpMainClock()
            vm.auth == AuthState.LoggedOut
        }
        assertNull("Logged-out startup retained another account's offline vault", vault.activeScope())
    }

    @Test fun authenticatorClearWipesTheVaultWithoutAViewModelOwner() {
        val vault = savedVault()
        val repoWithoutViewModel = api.repository(vault)
        assertNotNull(vault.activeScope())

        // TokenAuthenticator's real path after DossierMD's own refresh 401/403 (Network.kt):
        // rejectRefresh on the owner it refreshed for. The default refusal (UNKNOWN) wipes.
        compose.runSessionIo { repoWithoutViewModel.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        repoWithoutViewModel.tokens.rejectRefresh(repoWithoutViewModel.tokens.refreshOwner()!!)

        assertNull("Background rejection retained the offline vault", vault.activeScope())
    }

    @Test fun authenticatorClearLogsOutTheActiveUiAndWipesTheVault() {
        val vault = savedVault()
        val repo = api.repository(vault)
        vm = compose.loggedInTestViewModel(repo)
        seedSavedVault(vault)
        assertNotNull(vault.activeScope())

        // TokenAuthenticator's real path after DossierMD's own refresh 401/403 (Network.kt):
        // rejectRefresh on the owner it refreshed for. The default refusal (UNKNOWN) wipes.
        compose.runSessionIo { repo.tokens.save(com.dossiermd.data.TokenPair("access", "refresh")) }
        repo.tokens.rejectRefresh(repo.tokens.refreshOwner()!!)

        compose.waitUntil(5_000) {
            pumpMainClock()
            vm.auth == AuthState.LoggedOut
        }
        assertNull("Rejected session retained the offline vault", vault.activeScope())
    }

    @Test fun sessionLoadRequiresTheMemberIdentityRead() = compose.runSessionIo {
        val failing = FakeApi().strict()
            .on("me", Gson().toJson(testSession().me))
            .on("families/$FAMILY_ID/members", """{"detail":"down"}""", statusCode = 503)
            .on("feature-flags", "{}")
        try {
            val failure = runCatching { failing.repository().loadSession() }.exceptionOrNull()
            assertNotNull("A partial session was accepted without its member identity", failure)
        } finally {
            failing.stop()
        }
    }

    @Test fun sessionLoadRequiresTheFeatureFlagRead() = compose.runSessionIo {
        val failing = FakeApi().strict()
            .on("me", Gson().toJson(testSession().me))
            .on(
                "families/$FAMILY_ID/members",
                """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true}]""",
            )
            .on("feature-flags", """{"detail":"down"}""", statusCode = 503)
        try {
            val failure = runCatching { failing.repository().loadSession() }.exceptionOrNull()
            assertNotNull("A partial session was accepted with fail-open feature flags", failure)
        } finally {
            failing.stop()
        }
    }

    private fun savedVault() = OfflineVault(tmp.root) {
        SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
    }.also {
        seedSavedVault(it)
    }

    private fun seedSavedVault(vault: OfflineVault) {
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.ME, Gson().toJson(testSession().me))
        vault.write(
            "user-1",
            FAMILY_ID,
            VaultDatasets.MEMBERS,
            """[{"id":"mem-1","display_name":"Saved person","is_self":true}]""",
        )
        vault.write("user-1", FAMILY_ID, VaultDatasets.FEATURE_FLAGS, "{}")
    }

    private companion object {
        /** How much faster than the wall the slow-link test runs the main clock. Low enough that
         *  a loaded build machine's per-call overhead stays small next to the body delays. */
        const val SLOW_LINK_SCALE = 4L
    }
}
