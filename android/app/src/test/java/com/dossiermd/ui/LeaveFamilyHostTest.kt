package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.Session
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UnitDto
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import com.google.gson.JsonObject
import java.io.File
import java.util.concurrent.TimeUnit
import javax.crypto.spec.SecretKeySpec
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.Assert.*
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class LeaveFamilyHostTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var previousEnvironment: ApiEnv
    private val preview = "auth/close-account/preview"
    private val leave = "families/$FAMILY_ID/leave"
    private val statusPath = "erasure-requests/leave-1"
    private val gson = Gson()
    private val family = """{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":false,"candidates":[]}"""
    @Before fun setup() {
        // Settings shows the configured host under its title; pin a fixed one so the committed golden never
        // carries a developer's BuildConfig DEV URL (all actual requests still go to FakeApi).
        previousEnvironment = ApiEnvironment.current
        ApiEnvironment.set(ApiEnv.PROD_EU)
        OfflineState.markOnline(); ActivePerson.memberId = "mem-1"
        PendingNav.route = null; PendingAdd.target = null; WelcomeWizard.forceOpen = false
        api = FakeApi().on(preview, """{"erase":[],"shared":[$family]}""")
            .on("auth/2fa/status", """{"enabled":false}""")
            .on("families/$FAMILY_ID/usage", "{}")
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
        api.on("families/fam-2/members", gson.toJson(listOf(MemberDto("mem-2", "Robert", is_self = true))))
        api.on("families/fam-2/usage", "{}").on("feature-flags", "{}")
        status("accepted")
    }
    @After fun teardown() {
        if (::repo.isInitialized) compose.clearSessionStore(repo.tokens)
        api.stop(); ActivePerson.memberId = null; PendingNav.route = null; PendingAdd.target = null
        WelcomeWizard.forceOpen = false; OfflineState.markOnline()
        ApiEnvironment.set(previousEnvironment)
        val context = RuntimeEnvironment.getApplication()
        File(context.cacheDir, "exports").deleteRecursively()
        context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE).edit().clear().commit()
    }
    private fun status(value: String) = api.on(statusPath,
        """{"id":"leave-1","scope":"person","status":"$value","accepted_at":"2026-10-04T00:00:00Z","completed_at":null}""")
    private fun render(destination: String = "settings", claimed: Boolean = true,
                       repo: DossierMDRepository = api.repository(),
                       session: Session = testSession(role = "viewer", selfMemberId = if (claimed) "mem-1" else null)): MainViewModel {
        val vm = compose.loggedInTestViewModel(repo, session)
        this.repo = repo
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        compose.renderScreen {
            MainShell(vm, vm.auth as AuthState.LoggedIn, foregroundServices = false, initialDestination = destination)
        }
        return vm
    }
    private fun openFromSettings() {
        compose.openSettingsSection("family")
        compose.awaitText("Shared household")
        compose.onNodeWithText("Leave family…").performScrollTo().performClick()
        compose.awaitText("Leave Shared household?")
    }
    private fun submit() {
        compose.onNodeWithText("Your password").performScrollTo().performTextInput("test-password")
        compose.onNodeWithText("Leave family", substring = false).performClick()
    }
    private fun payloads() = api.requestBodies.filter { it.first == "POST" && it.second == leave }
    private fun awaitAccountRefresh(vm: MainViewModel) {
        compose.waitUntil(10000) {
            // Adoption now belongs to the ViewModel's Main looper, outside the form's clock.
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            !vm.leaveSessionRefreshing && (vm.auth as AuthState.LoggedIn).session.activeFamilyId == "fam-2"
        }
    }

    private fun reauthRefusalKeepsSession(detail: String, message: String) {
        api.on(leave, """{"detail":"$detail"}""", statusCode = 400)
        val vm = render(); openFromSettings(); submit()
        compose.awaitText(message)
        assertTrue(vm.auth is AuthState.LoggedIn)
        assertNull(vm.acceptedLeave)
        runBlocking { assertTrue(repo.tokens.hasSession()) }
        compose.onNodeWithText("Leave Shared household?").assertExists()
        assertEquals(1, payloads().size)
    }

    @Test fun wrongPassword400KeepsSessionAndLeaveDialog() =
        reauthRefusalKeepsSession("current password is incorrect", "That password didn't match.")

    @Test fun missingFactor400KeepsSessionAndLeaveDialog() =
        reauthRefusalKeepsSession("two-factor code is required", "Enter the 6-digit code from your app or a recovery code.")

    @Test fun invalidFactor400KeepsSessionAndLeaveDialog() =
        reauthRefusalKeepsSession("invalid two-factor code", "Invalid code. Try again.")

    @Test fun wrongPassword400KeepsLeaveDialogOpen() {
        api.on(leave, """{"detail":"current password is incorrect"}""", statusCode = 400)
        render(); openFromSettings(); submit()
        compose.awaitText("That password didn't match.")
        assertEquals(1, payloads().size)
        compose.onNodeWithText("Leave family", substring = false).assertExists()
    }

    @Test fun invalidFactor400KeepsLeaveDialogOpen() {
        api.on(leave, """{"detail":"invalid two-factor code"}""", statusCode = 400)
        render(); openFromSettings(); submit()
        compose.awaitText("Invalid code. Try again.")
        assertEquals(1, payloads().size)
    }

    @Test fun unverifiedSuccessorRefusalShowsTheServerDetail() {
        api.on(preview, """{"erase":[],"shared":[{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":true,"candidates":[{"user_id":"next-owner","display_name":"Next owner","pending_role":"admin"}]}]}""")
        api.on(leave, """{"detail":"That person needs to verify their email address before they can become an owner."}""", statusCode = 422)
        render(); openFromSettings()
        compose.onNodeWithContentDescription("Next owner (invited as Admin, not confirmed yet)").performScrollTo().performClick()
        submit()
        compose.awaitText("That person needs to verify their email address before they can become an owner.")
        compose.onNodeWithText("That password didn't match.").assertDoesNotExist()
        assertEquals(1, payloads().size)
    }

    @Test fun fourSlowSequentialSessionReadsAdoptOnTheFirstAttempt() {
        val scale = 4L
        val responseDelay = 7000L / scale
        api.on(leave, "{}", statusCode = 202)
            .on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))), bodyDelayMs = responseDelay)
            .on("families/fam-2/members", gson.toJson(listOf(MemberDto("mem-2", "Robert", is_self = true))), bodyDelayMs = responseDelay)
            .on("feature-flags", "{}", bodyDelayMs = responseDelay)
            .on("families/fam-2/usage", "{}", bodyDelayMs = responseDelay)
        val vm = render(); openFromSettings(); submit()
        var tick = System.nanoTime()
        var advanced = 0L
        compose.waitUntil(15000) {
            val now = System.nanoTime()
            val elapsed = (now - tick) / 1_000_000L * scale
            tick = now
            advanced += elapsed
            // The responses use real time; accelerate the paused Main looper alongside them.
            ShadowLooper.idleMainLooper(elapsed, TimeUnit.MILLISECONDS)
            !vm.leaveSessionRefreshing && (vm.auth as AuthState.LoggedIn).session.activeFamilyId == "fam-2"
        }
        assertTrue("the four reads exceeded the old combined budget", advanced > 20000)
        assertFalse(vm.leaveSessionRefreshFailed)
        for (path in listOf("me", "families/fam-2/members", "feature-flags", "families/fam-2/usage")) {
            assertEquals("one successful read of $path", 1, api.requests.count { it == "GET $path" })
        }
        assertEquals(1, payloads().size)
    }

    @Test fun aResultWithoutAPhraseCanDismissWhileRecoveryContinues() {
        api.on(leave, "{}", statusCode = 202).on("me", "{}", statusCode = 503)
        val vm = render(); openFromSettings(); submit()
        compose.awaitText("You have left the family")
        assertTrue(vm.leaveSessionRefreshing)
        compose.onNodeWithText("Done", substring = false).assertIsEnabled().performClick()
        assertNull(vm.acceptedLeave)
        compose.onNodeWithText("You have left the family").assertDoesNotExist()
        compose.waitUntil(10000) {
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            vm.leaveSessionRefreshFailed && !vm.leaveSessionRefreshing
        }
        assertEquals(3, api.requests.count { it == "GET me" })
        compose.awaitText("Couldn't refresh your account. Try again.")
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
        compose.runOnIdle { OfflineState.markOffline(1234L) }
        compose.awaitText("Offline")
        // Exercise the existing shell banner's real vm.reloadSession callback.
        compose.onNodeWithText("Retry", substring = false).performClick()
        awaitAccountRefresh(vm)
        assertFalse("the successful banner retry restores live reads", OfflineState.offline)
        assertFalse(vm.leaveSessionRefreshFailed)
        assertEquals(4, api.requests.count { it == "GET me" })
        assertEquals(1, payloads().size)
    }

    @Test fun anAcknowledgedPhraseCanDismissFailedAdoptionAndRetryFromSettings() {
        api.on(leave, """{"recovery_code":"one two three four"}""", statusCode = 202)
            .on("me", "{}", statusCode = 503)
        val vm = render(); openFromSettings(); submit()
        compose.awaitText("Copy recovery phrase")
        compose.waitUntil(10000) {
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            vm.leaveSessionRefreshFailed
        }
        compose.onNodeWithText("one", substring = false).assertExists()
        compose.onNodeWithText("I've written it down").assertIsEnabled().performClick()
        assertNull(vm.acceptedLeave)
        compose.onNodeWithText("Copy recovery phrase").assertDoesNotExist()
        // Re-enter the root Settings screen, rather than relying on the departed result host.
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.awaitText("Settings")
        compose.awaitText("Couldn't refresh your account. Try again.")
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
        compose.onNodeWithText("Retry account refresh").performScrollTo().performClick()
        awaitAccountRefresh(vm)
        assertFalse(vm.leaveSessionRefreshFailed)
        assertEquals(4, api.requests.count { it == "GET me" })
        assertEquals(1, payloads().size)
    }

    @Test fun viewerLeaveResultAndRecoveryPhraseSurviveSessionAdoption() {
        api.on(leave, """{"request_id":"leave-1","copy_family_id":"fam-2","recovery_code":"one two three four"}""", statusCode = 202)
        val vm = render(); openFromSettings()
        compose.onNodeWithContentDescription("Nothing stays — remove me completely").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Take a copy into a new personal family").performScrollTo().performClick()
        submit()
        awaitAccountRefresh(vm)
        compose.awaitText("Deleting…")
        compose.captureDialog("leave-family-result")
        compose.onNodeWithText("Copy recovery phrase").performScrollTo().assertIsDisplayed().performClick()
        val clipboard = org.robolectric.RuntimeEnvironment.getApplication()
            .getSystemService(android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
        assertEquals("one two three four", clipboard.primaryClip?.getItemAt(0)?.text?.toString())
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
        compose.onNodeWithText("one", substring = false).assertExists()
        assertEquals("viewer", (vm.auth as AuthState.LoggedIn).session.role)
        val body = gson.fromJson(payloads().single().third, JsonObject::class.java)
        assertEquals("nothing", body["stays"].asString); assertTrue(body["take_copy"].asBoolean)
        assertEquals("test-password", body["password"].asString)
        compose.onNodeWithText("Your data has been deleted according to your choice.").assertDoesNotExist()
        status("completed"); compose.advanceVirtualTime(3000); compose.awaitText("Deleted")
        compose.awaitText("Your data has been deleted according to your choice.")
        compose.onNodeWithText("I've written it down", substring = false).performClick()
        assertNull(vm.acceptedLeave)
        compose.onNodeWithText("Copy recovery phrase").assertDoesNotExist()
        val polls = api.requests.count { it == "GET $statusPath" }
        compose.advanceVirtualTime(9000)
        assertEquals(polls, api.requests.count { it == "GET $statusPath" })
    }

    @Test fun unclaimedViewerCanLeaveWithoutCopyAndNeverClaimsDeletion() {
        api.on(leave, "{}", statusCode = 202)
        render(claimed = false); openFromSettings(); submit()
        compose.awaitText("You have left the family")
        assertFalse(gson.fromJson(payloads().single().third, JsonObject::class.java)["take_copy"].asBoolean)
        compose.onNodeWithText("Deleted", substring = false).assertDoesNotExist()
    }

    @Test fun nothingToCopyRefusalKeepsChoicesEditable() {
        api.on(leave, """{"detail":"nothing_to_copy"}""", statusCode = 422)
        render(claimed = false); openFromSettings()
        compose.onNodeWithContentDescription("Take a copy into a new personal family").performScrollTo().performClick()
        submit(); compose.awaitText("Turn off the copy option to leave.")
        compose.onNodeWithContentDescription("Take a copy into a new personal family").performScrollTo().performClick()
        api.on(leave, "{}", statusCode = 202)
        compose.onNodeWithText("Leave family", substring = false).performClick()
        compose.awaitText("You have left the family")
        assertEquals(2, payloads().size)
        assertFalse(gson.fromJson(payloads().last().third, JsonObject::class.java)["take_copy"].asBoolean)
    }

    @Test fun viewerOwnProfileOffersLeaveWithoutWritePermission() {
        val member = MemberDto("mem-1", "Robert", user_id = "user-1", is_self = true)
        api.on("families/$FAMILY_ID/members", gson.toJson(listOf(member)))
        api.on("families/$FAMILY_ID/members/mem-1", gson.toJson(member))
        api.on(leave, """{"request_id":"leave-1"}""", statusCode = 202)
        val vm = render(destination = "person/mem-1")
        compose.awaitText("Manage")
        compose.onNodeWithText("Ask assistant", substring = false).assertExists()
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.onNodeWithText("Leave family…").performClick()
        compose.awaitText("Leave Ellison household?")
        compose.awaitText("Your password")
        submit()
        awaitAccountRefresh(vm)
        compose.awaitText("Deleting…")
    }

    @Test fun profileDepartureNavigatesBackOnlyAfterResultAcknowledged() {
        val member = MemberDto("mem-1", "Robert", user_id = "user-1", is_self = true)
        api.on("families/$FAMILY_ID/members", gson.toJson(listOf(member)))
        api.on("families/$FAMILY_ID/members/mem-1", gson.toJson(member))
        api.on(leave, """{"request_id":"leave-1"}""", statusCode = 202)
        repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, testSession(role = "viewer"))
        runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
        var back = 0
        compose.renderScreen {
            PersonScreen(vm, (vm.auth as AuthState.LoggedIn).session, "mem-1", { back++ }, showHouseholdRail = false)
            LeaveFamilyResultHost(vm)
        }
        compose.awaitText("Manage")
        compose.onNodeWithText("Manage", substring = false).performClick()
        compose.onNodeWithText("Leave family…").performClick()
        compose.awaitText("Your password")
        submit()
        compose.awaitText("Deleting…")
        assertEquals(0, back)
        awaitAccountRefresh(vm)
        compose.onNodeWithText("Done", substring = false).performClick()
        assertEquals(1, back)
    }

    @Test fun lastOwnerMustChooseSuccessorAndSuppliesTotp() {
        api.on(preview, """{"erase":[],"shared":[{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":true,"candidates":[{"user_id":"next-owner","display_name":"Next owner"}]}]}""")
        api.on("auth/2fa/status", """{"enabled":true}""")
        api.on(leave, """{"request_id":"leave-1"}""", statusCode = 202)
        render(); openFromSettings()
        compose.awaitText("Authentication code")
        compose.captureDialog("leave-family-choices")
        compose.onNodeWithText("Your password").performScrollTo().performTextInput("test-password")
        compose.onNodeWithText("Leave family", substring = false).assertIsNotEnabled()
        compose.onNodeWithContentDescription("Next owner").performScrollTo().performClick()
        compose.awaitText("Authentication code")
        compose.onNodeWithText("Leave family", substring = false).assertIsNotEnabled()
        compose.onNodeWithText("Authentication code").performScrollTo().performTextInput("123456")
        compose.onNodeWithText("Leave family", substring = false).performClick()
        compose.awaitText("Deleting…")
        val body = gson.fromJson(payloads().single().third, JsonObject::class.java)
        assertEquals("next-owner", body["new_owner_user_id"].asString)
        assertEquals("123456", body["totp_code"].asString)
    }

    @Test fun leavingAFamilyWithNoOwnerIsWarnedAboutAndAccepted() {
        api.on(leave, """{"detail":"no_owner_left"}""", statusCode = 409)
        render(); openFromSettings()
        compose.onNodeWithText(noOwnerWarning("Shared household")).assertDoesNotExist()
        // The family lost its last possible owner since the choices were read.
        api.on(preview, """{"erase":[],"shared":[{"family_id":"$FAMILY_ID","name":"Shared household","is_last_owner":false,"left_without_owner":true,"candidates":[]}]}""")
        submit()
        compose.awaitText(ErasureCopy.NO_OWNER_LEFT)
        compose.awaitText(noOwnerWarning("Shared household"))
        api.on(leave, """{"request_id":"leave-1"}""", statusCode = 202)
        compose.onNodeWithText("Leave family", substring = false).performClick()
        compose.awaitText("You have left the family")
        assertEquals(listOf(false, true), payloads().map { gson.fromJson(it.third, JsonObject::class.java)["accept_no_owner"].asBoolean })
    }

    @Test fun soleLoginRefusalShowsEraseGuidanceWithoutClaimingLeave() {
        api.on(leave, """{"detail":"sole_login"}""", statusCode = 409)
        render(); openFromSettings(); submit()
        compose.awaitText("Use Delete this family in Your data to remove it.")
        compose.onNodeWithText("You have left the family").assertDoesNotExist()
    }

    @Test fun leaveAdoptsReprovisionedFamilyEvenWhenAnExistingPersonalFamilyIsFirst() {
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(
            UnitDto("old-personal", "Existing", is_personal = true, role = "owner"),
            UnitDto("fam-2", "Fresh", is_personal = true, role = "owner"),
        ))))
        api.on("families/old-personal/members", "[]").on("families/old-personal/usage", "{}")
        api.on(leave, """{"request_id":null,"new_family_id":"fam-2"}""", statusCode = 202)
        val vm = render()
        openFromSettings(); submit()
        awaitAccountRefresh(vm)
    }

    @Test fun unreadableAcceptedResponseShowsUnknownOutcomeAndKeepsTheDraft() {
        api.on(leave, "", statusCode = 202)
        render(); openFromSettings(); submit()
        compose.awaitText("We couldn't confirm whether you left. Check your families before trying again.")
        compose.onNodeWithText("Leave family", substring = false).assertIsEnabled()
        compose.onNodeWithText("You have left the family").assertDoesNotExist()
        assertEquals(1, payloads().size)
    }

    private fun vaultedRepository(): Pair<OfflineVault, DossierMDRepository> {
        val key = SecretKeySpec(ByteArray(32) { it.toByte() }, "AES")
        val vault = OfflineVault(tmp.newFolder("vault")) { key }
        val base = api.repository()
        return vault to DossierMDRepository(base.rawApi, base.tokens, base.health,
            vault = vault, appContext = RuntimeEnvironment.getApplication())
    }

    private fun seedVault(vault: OfflineVault, familyId: String) {
        val user = testSession().me.id
        vault.setActiveScope(user, familyId)
        vault.write(user, familyId, VaultDatasets.ME, gson.toJson(testSession().me))
        runBlocking {
            vault.queue(user).enqueue(OfflineQueue.PendingWrite(
                "pending-1", "measurement", familyId, "measurements", "{}", 1_788_851_100_000L,
            ))
        }
    }

    @Test fun retainedFamilyQueueAndSnapshotSurviveLeavingAnotherFamily() {
        api.on(leave, "{}", statusCode = 202)
        val retained = UnitDto("fam-2", "Remaining family", is_personal = true, role = "viewer")
        val session = testSession(role = "viewer").let {
            it.copy(me = it.me.copy(units = listOf(retained, it.me.units.single())),
                activeFamilyId = retained.id, selfMemberId = "mem-2")
        }
        val (vault, repo) = vaultedRepository()
        val vm = render(repo = repo, session = session)
        // Seed after the harness's token-free cold start has settled.
        seedVault(vault, retained.id)
        val queued = runBlocking { vault.queue(session.me.id).snapshot() }
        val exports = File(RuntimeEnvironment.getApplication().cacheDir, "exports").apply { mkdirs() }
        val archive = File(exports, "retained.zip").apply { writeText("synthetic archive") }
        openFromSettings(); submit()
        compose.awaitText("You have left the family")
        awaitAccountRefresh(vm)
        assertEquals(queued, runBlocking { vault.queue(session.me.id).snapshot() })
        assertNotNull(vault.read(session.me.id, retained.id, VaultDatasets.ME))
        assertEquals(session.me.id to retained.id, vault.activeScope())
        assertTrue(archive.exists())
        assertEquals(1, payloads().size)
    }

    @Test fun departedFamilyExportsUseTheDurableGuardedCleanup() {
        api.on(leave, "{}", statusCode = 202)
        val (vault, repo) = vaultedRepository()
        val vm = render(repo = repo)
        seedVault(vault, FAMILY_ID)
        val context = RuntimeEnvironment.getApplication()
        val exports = File(context.cacheDir, "exports").apply { mkdirs() }
        File(exports, "archive.zip").writeText("synthetic archive")
        File(exports, "nested").mkdirs()
        File(exports, "nested/export.json").writeText("{}")
        val unrelated = File(context.cacheDir, "unrelated.txt").apply { writeText("keep") }
        val prefs = context.getSharedPreferences("export_cleanup", android.content.Context.MODE_PRIVATE)
        var markerObserved = false
        repo.beforeExportCleanupAcknowledged = {
            markerObserved = prefs.getLong("pending_export_cleanup_generation", 0) > 0
        }
        openFromSettings(); submit()
        awaitAccountRefresh(vm)
        assertTrue(markerObserved)
        assertTrue(exports.listFiles().orEmpty().isEmpty())
        assertFalse(prefs.contains("pending_export_cleanup_generation"))
        assertTrue(prefs.getLong("export_cleanup_generation", 0) > 0)
        assertNull(vault.read(testSession().me.id, FAMILY_ID, VaultDatasets.ME))
        assertTrue(unrelated.exists())
        unrelated.delete()
        assertEquals(1, payloads().size)
    }

    @Test fun failedSessionReadRetriesWithoutRepostingAndKeepsTheRecoveryPhraseVisible() {
        api.on(leave, """{"request_id":"leave-1","copy_family_id":"fam-2","recovery_code":"one two three four"}""", statusCode = 202)
        api.on("me", "{}", statusCode = 503)
        val vm = render(); openFromSettings(); submit()
        compose.awaitText("Copy recovery phrase")
        compose.waitUntil(5000) { api.requests.count { it == "GET me" } == 1 }
        compose.onNodeWithText("one", substring = false).assertExists()
        assertEquals(FAMILY_ID, (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
        val accepted = vm.acceptedLeave
        compose.waitUntil(10000) {
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            assertSame(accepted, vm.acceptedLeave)
            compose.onNodeWithText("one", substring = false).assertExists()
            !vm.leaveSessionRefreshing && (vm.auth as AuthState.LoggedIn).session.activeFamilyId == "fam-2"
        }
        compose.onNodeWithText("Copy recovery phrase").assertExists()
        compose.onNodeWithText("one", substring = false).assertExists()
        assertEquals(2, api.requests.count { it == "GET me" })
        assertEquals(1, payloads().size)
    }

    @Test fun exhaustedSessionRetriesOfferAnAccountRefreshWithoutRepostingLeave() {
        api.on(leave, """{"request_id":"leave-1","recovery_code":"one two three four"}""", statusCode = 202)
        api.on("me", "{}", statusCode = 503)
        val vm = render(); openFromSettings(); submit()
        compose.awaitText("Copy recovery phrase")
        compose.waitUntil(5000) { api.requests.contains("GET me") }
        compose.waitUntil(10000) {
            ShadowLooper.idleMainLooper(50, TimeUnit.MILLISECONDS)
            vm.leaveSessionRefreshFailed
        }
        compose.awaitText("Couldn't refresh your account. Try again.")
        assertEquals(3, api.requests.count { it == "GET me" })
        compose.advanceVirtualTime(10000)
        assertEquals(3, api.requests.count { it == "GET me" })
        compose.onNodeWithText("one", substring = false).assertExists()
        compose.onNodeWithText("I've written it down", substring = false).assertIsEnabled()
        api.on("me", gson.toJson(testSession().me.copy(units = listOf(UnitDto("fam-2", "Remaining family", role = "viewer")))))
        compose.onNodeWithText("Retry account refresh", substring = false).performScrollTo().performClick()
        awaitAccountRefresh(vm)
        compose.onNodeWithText("one", substring = false).assertExists()
        compose.onNodeWithText("I've written it down", substring = false).assertIsEnabled()
        assertEquals(4, api.requests.count { it == "GET me" })
        assertEquals(1, payloads().size)
    }
}
