package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DeviceOut
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.TokenPair
import com.dossiermd.data.TokenStore
import com.dossiermd.ui.theme.DossierMDTheme
import java.io.IOException
import java.util.concurrent.atomic.AtomicInteger
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import org.robolectric.util.ReflectionHelpers
import retrofit2.HttpException
import retrofit2.Response

/**
 * Devices' adaptive session-selection contract. [DevicesListStateTest] remains the owner of the
 * loading transition and ordinary list retry. This suite adds the 839/840 detail boundary,
 * stable-id reconciliation, complete authenticated-owner disposal, and exact sign-out actions.
 * Device sessions are account-wide, but this destination still belongs to the live repository,
 * account, family, and effective role that authorized it; none of those may retain old metadata.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DevicesAdaptiveTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<RevokeGate>()
    private val tokenStores = mutableSetOf<TokenStore>()

    @After
    fun teardown() {
        gates.forEach(RevokeGate::open)
        try {
            tokenStores.forEach { compose.clearSessionStore(it) }
            apis.forEach(FakeApi::assertNoUnmatchedRequests)
        } finally {
            apis.forEach(FakeApi::stop)
        }
    }

    @Test
    fun historyRowsAndDialogUseAccountDatesAndStableDuplicateReferences() {
        val oldFormat = DateFormatPrefs.context
        val oldZone = DateFormatPrefs.timeZone
        val oldLocale = java.util.Locale.getDefault()
        val rows = """[{"id":"00000000-0000-4000-8000-1234ABCDEF01","label":"Laptop","current":true,"created_at":"2026-03-29T00:30:00Z","last_seen_at":"2026-03-29T01:30:00Z","os_name":"Linux","browser_name":"Firefox","ip_source":"direct","last_ip":"2001:db8:1:2::7"},{"id":"00000000-0000-4000-8000-1234ABCDEF02","label":"Laptop","current":false,"created_at":"2026-03-29T00:30:00Z","last_seen_at":"2026-03-29T01:30:00Z"}]"""
        val api = install(newApi(), rows)
        val repo = api.repository()
        try {
            java.util.Locale.setDefault(java.util.Locale.US)
            val session = testSession().let {
                it.copy(
                    me = it.me.copy(date_style = "dmy", time_style = "h24", timezone = "Europe/London"),
                    featureFlags = mapOf("public_api" to false),
                )
            }
            val vm = compose.loggedInTestViewModel(repo, session)
            compose.waitUntil(5_000) {
                ShadowLooper.idleMainLooper()
                vm.dateStyle == "dmy" && vm.timeStyle == "h24"
            }
            compose.renderScreen(widthDp = 390, heightDp = 1100) { DevicesScreen(vm) }
            compose.awaitText("Device reference abcdef01")
            val currentRow = compose.onNodeWithText("Device reference abcdef01", substring = true)
            val otherRow = compose.onNodeWithText("Device reference abcdef02", substring = true)
            listOf(currentRow, otherRow).forEach { row ->
                row.assert(hasText("First seen 29/03/2026 00:30", substring = true))
                row.assert(hasText("Last active 29/03/2026 02:30", substring = true))
            }
            compose.onNodeWithText("Firefox on Linux", substring = true).assertExists()
            compose.onNodeWithText("IP 2001:db8:1:2::7", substring = true).assertExists()
            // The section label; the row carries the same words as its tag.
            compose.onNode(hasText("This device", substring = false) and hasClickAction().not()).assertExists()
            currentRow.assert(hasText("This device", substring = false))
            otherRow.assert(hasText("This device", substring = false).not())
            compose.capture("devices-history-phone")
            compose.onNodeWithText("Device reference abcdef02", substring = true).performClick()
            compose.onNode(hasText("Device reference abcdef02", substring = true) and hasAnyAncestor(isDialog())).assertExists()
            compose.onNode(hasText("OS/browser unavailable", substring = true) and hasAnyAncestor(isDialog())).assertExists()
            compose.onNode(hasText("First seen 29/03/2026 00:30") and hasAnyAncestor(isDialog())).assertExists()
            compose.onNode(hasText("Last active 29/03/2026 02:30") and hasAnyAncestor(isDialog())).assertExists()
            compose.onNodeWithContentDescription("Sign out Laptop, Device reference abcdef02").assertExists()
        } finally {
            java.util.Locale.setDefault(oldLocale)
            DateFormatPrefs.apply(AccountFormatPreferences(oldFormat.country, oldFormat.dateStyle, oldFormat.timeStyle, oldZone))
        }
    }

    @Test
    fun at839KeepsTheCurrentDialogAndCloseReturnsToTheListBeforeShellBack() {
        lateinit var activity: ComponentActivity
        var atDevices by mutableStateOf(true)
        val api = install(newApi())
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atDevices) { atDevices = false }
            if (atDevices) {
                DevicesScreen(vm)
            } else {
                androidx.compose.material3.Text("Outside devices")
            }
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_LABEL, substring = false).performClick()

        compose.onNode(isDialog()).assertExists()
        assertFirstRealDetail()
        compose.onNodeWithText("Sign out", substring = false).assertExists()

        compose.onNodeWithText("Close", substring = false).performClick()
        compose.onNode(isDialog()).assertDoesNotExist()
        compose.onNodeWithText(FIRST_LABEL, substring = false).assertExists()
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside devices", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RetainsTheListReplacesRealDetailAndBackLeavesTheDestination() {
        lateinit var activity: ComponentActivity
        var atDevices by mutableStateOf(true)
        val api = install(newApi())
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atDevices) { atDevices = false }
            if (atDevices) {
                DevicesScreen(vm)
            } else {
                androidx.compose.material3.Text("Outside devices")
            }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(CURRENT_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(CURRENT_LABEL) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Android", substring = false).assertExists()
        compose.onNodeWithText("IP $CURRENT_IP", substring = false).assertExists()
        compose.onNodeWithText("Last active ${fmtDateTime("2026-09-08T10:00:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("First seen ${fmtDateTime("2026-08-01T10:00:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("Sign out", substring = false).assertDoesNotExist()

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(CURRENT_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("IP $CURRENT_IP", substring = false).assertDoesNotExist()
        assertFirstRealDetail()

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("IP $FIRST_IP", substring = false).assertDoesNotExist()
        assertSecondRealDetail()
        compose.onNodeWithText(FIRST_LABEL, substring = false).assertExists()
        compose.onNode(isDialog()).assertDoesNotExist()

        val listLeft = compose.onNode(hasText(FIRST_LABEL) and isSelectable())
            .fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onNodeWithText("IP $SECOND_IP", substring = false)
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("device detail must be right of the retained device list", detailLeft > listLeft)

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside devices", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun at840RestoresAStableSelectedDeviceId() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = install(newApi())
        val vm = loggedInViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { DevicesScreen(vm) }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("IP $SECOND_IP", substring = false).assertExists()
        val readsBeforeRestore = deviceReads(api)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            deviceReads(api) > readsBeforeRestore && compose.countOf("IP $SECOND_IP") > 0
        }
        compose.onNodeWithText(FIRST_LABEL, substring = false).assertExists()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        assertSecondRealDetail()
        assertOnlyGets()
    }

    @Test
    fun at840RestorationRejectsASelectedIdMissingFromTheCurrentDeviceList() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val api = install(newApi())
        val vm = loggedInViewModel(api.repository())
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { DevicesScreen(vm) }
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("IP $SECOND_IP", substring = false).assertExists()
        val readsBeforeRestore = deviceReads(api)
        api.on(DEVICES_PATH, CURRENT_ONLY)
        restoration.emulateSavedInstanceStateRestore()

        compose.waitUntil(20_000) {
            deviceReads(api) > readsBeforeRestore &&
                compose.countOf(SECOND_LABEL) == 0 &&
                compose.countOf(CURRENT_LABEL) > 0
        }
        compose.onNode(hasText(CURRENT_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("IP $SECOND_IP", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
        assertOnlyGets()
    }

    @Test
    fun repositoryAccountFamilyAndRoleChangesHardCutSelectionConfirmationAndError() {
        val originalApi = install(newApi())
        originalApi.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 503)
        val replacementApi = install(
            newApi(),
            REPOSITORY_DEVICES,
            delayMs = OWNER_DELAY_MS,
        )
        val originalVm = loggedInViewModel(originalApi.repository())
        val replacementVm = loggedInViewModel(replacementApi.repository())
        var vm by mutableStateOf(originalVm)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        compose.awaitText(SIGN_OUT_ERROR)
        openEverywhereConfirmation()

        compose.runOnIdle { vm = replacementVm }

        assertGone(FIRST_LABEL, SECOND_LABEL, FIRST_IP, SIGN_OUT_ERROR, CONFIRM_ALL_TITLE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading signed-in devices").assertExists()
        compose.awaitText(REPOSITORY_LABEL)
        assertNoDeviceSelected(REPOSITORY_LABEL)

        selectAndOpenEverywhere(REPOSITORY_LABEL)
        replacementApi.on(DEVICES_PATH, ACCOUNT_DEVICES, bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle {
            setAuth(
                replacementVm,
                AuthState.LoggedIn(
                    testSession().copy(me = testSession().me.copy(id = "account-2"), featureFlags = mapOf("public_api" to false)),
                ),
            )
        }

        assertGone(REPOSITORY_LABEL, REPOSITORY_IP, CONFIRM_ALL_TITLE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading signed-in devices").assertExists()
        compose.awaitText(ACCOUNT_LABEL)
        assertNoDeviceSelected(ACCOUNT_LABEL)

        selectAndOpenEverywhere(ACCOUNT_LABEL)
        replacementApi.on(DEVICES_PATH, FAMILY_DEVICES, bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle {
            val current = (replacementVm.auth as AuthState.LoggedIn).session
            setAuth(
                replacementVm,
                AuthState.LoggedIn(current.copy(activeFamilyId = SECOND_FAMILY_ID)),
            )
        }

        assertGone(ACCOUNT_LABEL, ACCOUNT_IP, CONFIRM_ALL_TITLE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading signed-in devices").assertExists()
        compose.awaitText(FAMILY_LABEL)
        assertNoDeviceSelected(FAMILY_LABEL)

        selectAndOpenEverywhere(FAMILY_LABEL)
        replacementApi.on(DEVICES_PATH, ROLE_DEVICES, bodyDelayMs = OWNER_DELAY_MS)
        compose.runOnIdle {
            val current = (replacementVm.auth as AuthState.LoggedIn).session
            setAuth(replacementVm, AuthState.LoggedIn(current.copy(role = "admin")))
        }

        assertGone(FAMILY_LABEL, FAMILY_IP, CONFIRM_ALL_TITLE)
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithContentDescription("Loading signed-in devices").assertExists()
        compose.awaitText(ROLE_LABEL)
        assertNoDeviceSelected(ROLE_LABEL)

        assertTrue(
            "Owner transitions may only retain the one deliberate failed sign-out: " +
                allRequests().joinToString(),
            allRequests().all {
                it.startsWith("GET ") || it == "POST ${devicePath(FIRST_ID)}"
            },
        )
    }

    @Test fun lateReadCannotPublishAcrossAccountReplacement() = lateReadCannotPublish("account")
    @Test fun lateReadCannotPublishAcrossFamilyReplacement() = lateReadCannotPublish("family")
    @Test fun lateReadCannotPublishAcrossRoleReplacement() = lateReadCannotPublish("role")
    @Test fun lateReadCannotPublishAcrossRepositoryReplacement() = lateReadCannotPublish("repository")
    @Test fun lateReadCannotPublishAcrossSessionReplacement() = lateReadCannotPublish("session")

    private fun lateReadCannotPublish(boundary: String) {
        val api = install(newApi())
        val repo = api.repository()
        val raw = repo.rawApi
        val calls = AtomicInteger(0)
        val gate = RevokeGate().also { gates += it }
        repo.rebindApi(object : ApiService by raw {
            override suspend fun devices(): List<DeviceOut> {
                val rows = raw.devices()
                if (calls.incrementAndGet() == 1) gate.hold {}
                return rows
            }
        })
        val original = loggedInViewModel(repo)
        val sessionOwner = if (boundary == "session") saveSessionTokens(repo, "original") else null
        var vm by mutableStateOf(original)
        compose.renderScreen(widthDp = 840, heightDp = 1100) { DevicesScreen(vm) }
        await(gate)
        api.on(DEVICES_PATH, ACCOUNT_DEVICES)
        val replacement = if (boundary == "repository") {
            loggedInViewModel(install(newApi(), ACCOUNT_DEVICES).repository())
        } else null
        compose.runOnIdle {
            val session = (original.auth as AuthState.LoggedIn).session
            when (boundary) {
                "repository" -> vm = replacement!!
                "account" -> setAuth(original, AuthState.LoggedIn(session.copy(me = session.me.copy(id = "account-2"))))
                "family" -> setAuth(original, AuthState.LoggedIn(session.copy(activeFamilyId = SECOND_FAMILY_ID)))
                "role" -> setAuth(original, AuthState.LoggedIn(session.copy(role = "admin")))
                "session" -> {
                    val replacementOwner = saveSessionTokens(repo, "replacement")
                    assertTrue(replacementOwner.generation != sessionOwner!!.generation)
                    setAuth(original, AuthState.LoggedIn(session.copy(me = session.me.copy(email = "replacement@example.com"))))
                }
            }
        }
        compose.awaitText(ACCOUNT_LABEL)
        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(ACCOUNT_LABEL, substring = false).assertExists()
        compose.onNodeWithText(FIRST_LABEL, substring = false).assertDoesNotExist()
        compose.onNodeWithText(DEVICE_SIGNED_OUT, substring = false).assertDoesNotExist()
    }

    @Test
    fun loggedOutAuthHardCutsSelectedDetailAndEverywhereConfirmation() {
        val api = install(newApi())
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        selectAndOpenEverywhere(FIRST_LABEL)
        assertFirstRealDetail()
        compose.runOnIdle { setAuth(vm, AuthState.LoggedOut) }

        assertGone(
            CURRENT_LABEL,
            FIRST_LABEL,
            SECOND_LABEL,
            FIRST_IP,
            CONFIRM_ALL_TITLE,
            "Sign out everywhere",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertOnlyGets()
    }

    @Test
    fun lateSuccessfulRevokeKeepsItsOriginalIdAndCannotMutateTheReplacementOwner() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}")
        val gate = RevokeGate().also { gates += it }
        val vm = loggedInViewModel(repositoryHoldingRevoke(api, gate))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        await(gate)
        assertEquals(FIRST_ID, gate.targetId)

        api.on(DEVICES_PATH, ACCOUNT_DEVICES)
        compose.runOnIdle {
            setAuth(
                vm,
                AuthState.LoggedIn(
                    testSession().copy(me = testSession().me.copy(id = "account-2"), featureFlags = mapOf("public_api" to false)),
                ),
            )
        }
        compose.awaitText(ACCOUNT_LABEL)
        compose.onNode(hasText(ACCOUNT_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("IP $ACCOUNT_IP", substring = false).assertExists()

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        compose.onNode(hasText(ACCOUNT_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("IP $ACCOUNT_IP", substring = false).assertExists()
        compose.onNodeWithText(DEVICE_SIGNED_OUT, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SIGN_OUT_ERROR, substring = false).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST ${devicePath(ACCOUNT_ID)}" })
        assertEquals(2, deviceReads(api))
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 1)
    }

    @Test fun lateRevokeCannotPublishAcrossFamilyReplacement() = lateMutationCannotPublish("family", false)
    @Test fun lateRevokeCannotPublishAcrossRoleReplacement() = lateMutationCannotPublish("role", false)
    @Test fun lateRevokeCannotPublishAcrossRepositoryReplacement() = lateMutationCannotPublish("repository", false)
    @Test fun lateRevokeCannotPublishAcrossSessionReplacement() = lateMutationCannotPublish("session", false)
    @Test fun lateRevokeAllCannotLogoutAcrossFamilyReplacement() = lateMutationCannotPublish("family", true)
    @Test fun lateRevokeAllCannotLogoutAcrossRoleReplacement() = lateMutationCannotPublish("role", true)
    @Test fun lateRevokeAllCannotLogoutAcrossRepositoryReplacement() = lateMutationCannotPublish("repository", true)
    @Test fun lateRevokeAllCannotLogoutAcrossSessionReplacement() = lateMutationCannotPublish("session", true)

    private fun lateMutationCannotPublish(boundary: String, all: Boolean) {
        val api = install(newApi())
        val actionPath = if (all) REVOKE_ALL_PATH else devicePath(FIRST_ID)
        api.onMethod(actionPath, "POST", "{}")
        val gate = RevokeGate().also { gates += it }
        val repo = if (all) repositoryHoldingRevokeAll(api, gate) else repositoryHoldingRevoke(api, gate)
        val original = loggedInViewModel(repo)
        val sessionOwner = if (boundary == "session") saveSessionTokens(repo, "original") else null
        var vm by mutableStateOf(original)
        compose.renderScreen(widthDp = 840, heightDp = 1100) { DevicesScreen(vm) }
        compose.awaitText(FIRST_LABEL)
        if (all) {
            openEverywhereConfirmation()
            compose.onNode(hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog())).performClick()
        } else {
            compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
            compose.onNodeWithText("Sign out", substring = false).performClick()
        }
        await(gate)
        api.on(DEVICES_PATH, ACCOUNT_DEVICES)
        val replacement = if (boundary == "repository") {
            loggedInViewModel(install(newApi(), ACCOUNT_DEVICES).repository())
        } else null
        compose.runOnIdle {
            val session = (original.auth as AuthState.LoggedIn).session
            when (boundary) {
                "repository" -> vm = replacement!!
                "family" -> setAuth(original, AuthState.LoggedIn(session.copy(activeFamilyId = SECOND_FAMILY_ID)))
                "role" -> setAuth(original, AuthState.LoggedIn(session.copy(role = "admin")))
                "session" -> {
                    val replacementOwner = saveSessionTokens(repo, "replacement")
                    assertTrue(replacementOwner.generation != sessionOwner!!.generation)
                    setAuth(original, AuthState.LoggedIn(session.copy(me = session.me.copy(email = "replacement@example.com"))))
                }
            }
        }
        compose.awaitText(ACCOUNT_LABEL)
        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(ACCOUNT_LABEL, substring = false).assertExists()
        compose.onNodeWithText(DEVICE_SIGNED_OUT, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SIGN_OUT_ERROR, substring = false).assertDoesNotExist()
        compose.onNodeWithText(REVOKE_ALL_ERROR, substring = false).assertDoesNotExist()
        assertTrue(vm.auth is AuthState.LoggedIn)
        assertEquals(1, api.requests.count { it == "POST $actionPath" })
        assertEquals(0, allRequests().count { it == "POST $LOGOUT_PATH" })
    }

    @Test
    fun pendingRemoteSignOutFailureStaysOwnedByOriginalDeviceAfterSelectingAnother() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 503)
        val gate = RevokeGate().also { gates += it }
        val vm = loggedInViewModel(repositoryHoldingRevoke(api, gate))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        await(gate)
        assertEquals(FIRST_ID, gate.targetId)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("IP $SECOND_IP", substring = false).assertExists()
        compose.onNodeWithText("Signing out…", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Sign out", substring = false).assertExists()

        gate.open()
        compose.waitUntil(5_000) {
            gate.exited.isCompleted && compose.countOf("Sign out") > 0
        }
        compose.waitForIdle()

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        assertSecondRealDetail()
        compose.onNodeWithText(SIGN_OUT_ERROR, substring = false).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST ${devicePath(SECOND_ID)}" })
        assertEquals(1, deviceReads(api))
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 1)
    }

    @Test
    fun pendingRemoteSignOutSuccessDoesNotClearReplacementSelection() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}")
        val gate = RevokeGate().also { gates += it }
        val vm = loggedInViewModel(repositoryHoldingRevoke(api, gate))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        await(gate)
        assertEquals(FIRST_ID, gate.targetId)
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()

        api.on(DEVICES_PATH, CURRENT_AND_SECOND)
        gate.open()
        compose.waitUntil(20_000) {
            gate.exited.isCompleted &&
                deviceReads(api) >= 2 &&
                compose.countOf(FIRST_LABEL) == 0
        }
        compose.waitForIdle()

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        assertSecondRealDetail()
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST ${devicePath(SECOND_ID)}" })
        assertEquals(2, deviceReads(api))
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 1)
    }

    @Test
    fun signOutEverywhereConfirmationAlwaysShowsDestructiveWarningAfterDeviceReceipt() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}")
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        api.on(DEVICES_PATH, CURRENT_AND_SECOND)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        compose.awaitText(DEVICE_SIGNED_OUT)
        compose.waitUntil(20_000) {
            deviceReads(api) >= 2 && compose.countOf(FIRST_LABEL) == 0
        }
        openEverywhereConfirmation()

        compose.onNode(
            hasText(REVOKE_ALL_WARNING, substring = false) and hasAnyAncestor(isDialog()),
        ).assertExists()
        compose.onNode(
            hasText(DEVICE_SIGNED_OUT, substring = false) and hasAnyAncestor(isDialog()),
        ).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST $REVOKE_ALL_PATH" })
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 1)
    }

    @Test
    fun cancelledSignOutEverywhereFailureDoesNotRetargetSelectedDeviceDetail() {
        val api = install(newApi())
        api.onMethod(REVOKE_ALL_PATH, "POST", "{}", statusCode = 503)
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        assertSecondRealDetail()
        openEverywhereConfirmation()
        compose.onNode(
            hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.awaitText(REVOKE_ALL_ERROR)
        compose.onNodeWithText("Cancel", substring = false).performClick()
        compose.onAllNodes(isDialog()).assertCountEquals(0)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsSelected()
        assertSecondRealDetail()
        compose.onNodeWithText(REVOKE_ALL_ERROR, substring = false).assertDoesNotExist()
        assertEquals(1, api.requests.count { it == "POST $REVOKE_ALL_PATH" })
        assertEquals(0, api.requests.count { it == "POST $LOGOUT_PATH" })
        assertEquals(0, api.requests.count { it.contains("/revoke") && it != "POST $REVOKE_ALL_PATH" })
        assertEmptyBodies(api, "POST", REVOKE_ALL_PATH, count = 1)
    }

    @Test
    fun failedRemoteSignOutRetriesTheExactStableIdWithEmptyBodies() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 503)
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        compose.awaitText(SIGN_OUT_ERROR)

        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 200)
        api.on(DEVICES_PATH, CURRENT_AND_SECOND)
        compose.onNodeWithText("Sign out", substring = false).performClick()

        compose.awaitText(DEVICE_SIGNED_OUT)
        compose.waitUntil(20_000) {
            deviceReads(api) >= 2 && compose.countOf(FIRST_LABEL) == 0
        }
        compose.onNodeWithText(FIRST_LABEL, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SIGN_OUT_ERROR, substring = false).assertDoesNotExist()
        compose.onNode(hasText(CURRENT_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
        assertEquals(2, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST ${devicePath(SECOND_ID)}" })
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 2)
    }

    @Test
    fun successfulSignOutEverywhereDisposesDetailConfirmationErrorAndAcknowledgement() {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 503)
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()
        compose.awaitText(SIGN_OUT_ERROR)

        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = 200)
        api.on(DEVICES_PATH, CURRENT_AND_SECOND)
        compose.onNodeWithText("Sign out", substring = false).performClick()
        compose.awaitText(DEVICE_SIGNED_OUT)
        compose.waitUntil(20_000) {
            deviceReads(api) >= 2 && compose.countOf(FIRST_LABEL) == 0
        }

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        assertSecondRealDetail()
        openEverywhereConfirmation()
        assertTrue(compose.countOf(DEVICE_SIGNED_OUT) > 0)

        api.onMethod(REVOKE_ALL_PATH, "POST", "{}")
        api.onMethod(LOGOUT_PATH, "POST", "{}")
        val confirmEverywhere = compose.onNode(
            hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog()),
        )
        confirmEverywhere.assertIsEnabled()
        confirmEverywhere.performClick()

        compose.waitUntil(10_000) {
            api.requests.count { it == "POST $REVOKE_ALL_PATH" } == 1
        }
        compose.waitUntil(10_000) {
            api.requests.count { it == "POST $LOGOUT_PATH" } == 1
        }
        compose.waitUntil(10_000) {
            ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }

        compose.waitUntil(20_000) {
            compose.countOf(CURRENT_LABEL) == 0 &&
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
        assertGone(
            CURRENT_LABEL,
            SECOND_LABEL,
            SECOND_IP,
            SIGN_OUT_ERROR,
            DEVICE_SIGNED_OUT,
            CONFIRM_ALL_TITLE,
            "Sign out everywhere",
        )
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        assertEquals(2, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEquals(0, api.requests.count { it == "POST ${devicePath(SECOND_ID)}" })
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 2)
        assertEmptyBodies(api, "POST", REVOKE_ALL_PATH, count = 1)
        assertEmptyBodies(api, "POST", LOGOUT_PATH, count = 1)
    }

    @Test
    fun mountedWrappedRead403HardCutsAndRetryOnlyReplaysTheListRead() {
        val api = install(newApi())
        val vm = loggedInViewModel(repositoryRejectingSecondDeviceRead(api, statusCode = 403))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        assertFirstRealDetail()
        openEverywhereConfirmation()
        compose.runOnIdle { DevicesRefresh.bump() }

        compose.waitUntil(20_000) {
            compose.countOf("Could not load devices") > 0 &&
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
        assertGone(CURRENT_LABEL, FIRST_LABEL, SECOND_LABEL, FIRST_IP, CONFIRM_ALL_TITLE)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        assertEquals(2, deviceReads(api))

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(FIRST_LABEL)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
        assertEquals(3, deviceReads(api))
        assertTrue(
            "Authorization retry may only issue device reads: ${api.requests.joinToString()}",
            api.requests.all { it == "GET $DEVICES_PATH" },
        )
    }

    @Test
    fun mountedWrappedRevokeAll401HardCutsAndRetryDoesNotReplayOrLogout() {
        val api = install(newApi())
        api.onMethod(REVOKE_ALL_PATH, "POST", "{}", statusCode = 401)
        val vm = loggedInViewModel(repositoryWrappingRevokeAllFailure(api))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        openEverywhereConfirmation()
        compose.onNode(
            hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()

        compose.waitUntil(20_000) {
            compose.countOf("Could not load devices") > 0 &&
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
        assertGone(CURRENT_LABEL, FIRST_LABEL, SECOND_LABEL, SECOND_IP, CONFIRM_ALL_TITLE)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        assertEquals(1, api.requests.count { it == "POST $REVOKE_ALL_PATH" })
        assertEquals(0, api.requests.count { it == "POST $LOGOUT_PATH" })
        assertEmptyBodies(api, "POST", REVOKE_ALL_PATH, count = 1)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(SECOND_LABEL)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "POST $REVOKE_ALL_PATH" })
        assertEquals(0, api.requests.count { it == "POST $LOGOUT_PATH" })
        assertTrue(
            "Authorization retry must not replay revoke-all: ${api.requests.joinToString()}",
            api.requests.all {
                it == "GET $DEVICES_PATH" || it == "POST $REVOKE_ALL_PATH"
            },
        )
    }

    @Test
    fun lateNonCancellableRevokeAllCannotLogoutTheReplacementAccount() {
        val api = install(newApi())
        api.onMethod(REVOKE_ALL_PATH, "POST", "{}")
        val gate = RevokeGate().also { gates += it }
        val vm = loggedInViewModel(repositoryHoldingRevokeAll(api, gate))
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(SECOND_LABEL)

        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).performClick()
        openEverywhereConfirmation()
        compose.onNode(
            hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        await(gate)

        api.on(DEVICES_PATH, ACCOUNT_DEVICES)
        compose.runOnIdle {
            setAuth(
                vm,
                AuthState.LoggedIn(
                    testSession().copy(me = testSession().me.copy(id = "account-2"), featureFlags = mapOf("public_api" to false)),
                ),
            )
        }
        compose.awaitText(ACCOUNT_LABEL)
        compose.onNode(hasText(ACCOUNT_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("IP $ACCOUNT_IP", substring = false).assertExists()

        gate.open()
        compose.waitUntil(5_000) { gate.exited.isCompleted }
        compose.waitForIdle()

        val replacement = vm.auth as? AuthState.LoggedIn
        assertEquals("account-2", replacement?.session?.me?.id)
        compose.onNode(hasText(ACCOUNT_LABEL) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("IP $ACCOUNT_IP", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "POST $REVOKE_ALL_PATH" })
        assertEquals(0, api.requests.count { it == "POST $LOGOUT_PATH" })
        assertEmptyBodies(api, "POST", REVOKE_ALL_PATH, count = 1)
    }

    /**
     * one devices surface. Security used to render the roster inline as well as
     * registering the standalone screen, so the same list existed twice with different chrome and
     * only one of them could revoke from the row. Security now carries the way in and nothing else.
     */
    @Test
    fun securityLinksToTheDevicesScreenInsteadOfEmbeddingTheRoster() {
        val api = install(newApi())
            .on(TWO_FA_STATUS_PATH, """{"enabled":false}""")
            // The Security screen's own activity card, not the device roster.
            .on("me/security-activity", "[]")
            // Its Zero-knowledge custody card reads the account's vault keys and the server epoch;
            // an account with no family key yet renders no card. Neither is the device roster.
            .on("auth/vault-keys", """{"user_id":"user-1","has_secret_key":false,"family_keys":[],"vault_epoch":{}}""")
            .on("auth/vault-epoch", """{"epoch":{}}""")
        val session = testSession()
        val vm = loggedInViewModel(api.repository(), session)
        var opened = 0
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            SecurityScreen(vm, session, onOpenDevices = { opened++ })
        }
        compose.waitUntil(10_000) { allRequests().any { it == "GET $TWO_FA_STATUS_PATH" } }
        compose.waitForIdle()

        compose.onNodeWithText(FIRST_LABEL, substring = false).assertDoesNotExist()
        compose.onNodeWithText(CURRENT_LABEL, substring = false).assertDoesNotExist()
        assertTrue(
            "Security must not read the device roster: ${allRequests().joinToString()}",
            allRequests().none { it == "GET $DEVICES_PATH" },
        )

        compose.onNodeWithText("Signed-in devices", substring = false)
            .performScrollTo()
            .performClick()
        assertEquals(1, opened)
        assertOnlyGets()
    }

    @Test
    fun mountedRemoteSignOut401HardCutsAndScreenRetryDoesNotReplayIt() {
        remoteAuthorizationHardCut(401)
    }

    @Test
    fun mountedRemoteSignOut403HardCutsAndScreenRetryDoesNotReplayIt() {
        remoteAuthorizationHardCut(403)
    }

    private fun remoteAuthorizationHardCut(statusCode: Int) {
        val api = install(newApi())
        api.onMethod(devicePath(FIRST_ID), "POST", "{}", statusCode = statusCode)
        val vm = loggedInViewModel(api.repository())
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            DevicesScreen(vm)
        }
        compose.awaitText(FIRST_LABEL)

        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).performClick()
        compose.onNodeWithText("Sign out", substring = false).performClick()

        compose.waitUntil(20_000) {
            compose.countOf("Could not load devices") > 0 &&
                compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()
        }
        assertGone(CURRENT_LABEL, FIRST_LABEL, SECOND_LABEL, FIRST_IP, DEVICE_SIGNED_OUT)
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertEmptyBodies(api, "POST", devicePath(FIRST_ID), count = 1)

        compose.onNodeWithText("Try again", substring = false).performClick()
        compose.awaitText(FIRST_LABEL)
        compose.onNode(hasText(FIRST_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(SECOND_LABEL) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
        assertEquals(1, api.requests.count { it == "POST ${devicePath(FIRST_ID)}" })
        assertTrue(
            "Authorization retry may only replay the list read: ${api.requests.joinToString()}",
            api.requests.all {
                it == "GET $DEVICES_PATH" || it == "POST ${devicePath(FIRST_ID)}"
            },
        )
    }

    @Test fun signOutEverywhereMentionsALiveKey() = apiKeyNote(keys = LIVE_KEYS, expected = true)

    @Test fun signOutEverywhereMentionsAFutureKey() = apiKeyNote(
        keys = LIVE_KEYS.replace("\"expires_at\":null", "\"expires_at\":\"2999-01-01T00:00:00Z\""), expected = true,
    )

    @Test fun signOutEverywhereOmitsTheNoteWithNoKeys() = apiKeyNote(keys = "[]")

    @Test fun signOutEverywhereOmitsRevokedKeys() = apiKeyNote(
        keys = LIVE_KEYS.replace("\"revoked_at\":null", "\"revoked_at\":\"2026-01-01T00:00:00Z\""),
    )

    @Test fun signOutEverywhereOmitsExpiredKeys() = apiKeyNote(
        keys = LIVE_KEYS.replace("\"expires_at\":null", "\"expires_at\":\"2000-01-01T00:00:00Z\""),
    )

    @Test fun signOutEverywhereSilentlyOmitsFailedKeyReads() = apiKeyNote(keys = "{}", statusCode = 503)

    @Test fun signOutEverywhereOmitsRejectedKeyReads() = apiKeyNote(keys = "{}", statusCode = 401)

    @Test fun signOutEverywhereDoesNotReadKeysWhenTheirSettingsEntryIsOff() = apiKeyNote(keys = LIVE_KEYS, flag = false)

    @Test
    fun signOutEverywhereRemainsUsableWhileTheKeyReadIsPending() {
        val api = install(newApi()).on(API_KEYS_PATH, LIVE_KEYS, bodyDelayMs = 2_000)
        val vm = loggedInViewModel(api.repository(), testSession())
        compose.renderScreen { DevicesScreen(vm) }
        compose.awaitText(FIRST_LABEL)
        openEverywhereConfirmation()
        compose.onNodeWithText(API_KEYS_NOTE, substring = true).assertDoesNotExist()
        compose.onNode(hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog())).assertIsEnabled()
        compose.awaitText(API_KEYS_NOTE)
    }

    private fun apiKeyNote(keys: String, expected: Boolean = false, flag: Boolean = true, statusCode: Int = 200) {
        val api = install(newApi()).on(API_KEYS_PATH, keys, statusCode)
        val repo = api.repository()
        val raw = repo.rawApi
        val completed = CompletableDeferred<Unit>()
        repo.rebindApi(object : ApiService by raw {
            override suspend fun apiTokens(): List<com.dossiermd.data.ApiTokenOut> {
                return try { raw.apiTokens() } finally { completed.complete(Unit) }
            }
        })
        val vm = loggedInViewModel(repo, testSession().copy(featureFlags = mapOf("public_api" to flag)))
        compose.renderScreen { DevicesScreen(vm) }
        compose.awaitText(FIRST_LABEL)
        openEverywhereConfirmation()
        if (flag) {
            compose.waitUntil(10_000) { completed.isCompleted }
            compose.waitForIdle()
            assertEquals(1, api.requests.count { it == "GET $API_KEYS_PATH" })
        } else {
            compose.waitForIdle()
            assertEquals(0, api.requests.count { it == "GET $API_KEYS_PATH" })
        }
        if (expected) compose.awaitText(API_KEYS_NOTE)
        else compose.onNodeWithText(API_KEYS_NOTE, substring = true).assertDoesNotExist()
        compose.onNodeWithText(REVOKE_ALL_WARNING, substring = true).assertExists()
        compose.onNode(hasText("Sign out everywhere", substring = false) and hasAnyAncestor(isDialog())).assertIsEnabled()
        assertTrue(vm.auth is AuthState.LoggedIn)
        compose.onNodeWithText("Could not load devices").assertDoesNotExist()
    }

    private fun saveSessionTokens(repo: DossierMDRepository, prefix: String): TokenStore.RefreshOwner {
        tokenStores += repo.tokens
        // These fixtures have no app lock: refreshOwner reads persisted tokens, not unlock memory.
        runBlocking { repo.tokens.save(TokenPair("$prefix-access", "$prefix-refresh")) }
        return requireNotNull(repo.tokens.refreshOwner())
    }

    private fun loggedInViewModel(
        repo: DossierMDRepository,
        session: com.dossiermd.data.Session = testSession().copy(featureFlags = mapOf("public_api" to false)),
    ): MainViewModel {
        val vm = testViewModel(repo)
        compose.waitUntil(5_000) {
            ShadowLooper.idleMainLooper()
            vm.auth == AuthState.LoggedOut
        }
        compose.runOnIdle { setAuth(vm, AuthState.LoggedIn(session)) }
        return vm
    }

    private fun setAuth(vm: MainViewModel, state: AuthState) {
        ReflectionHelpers.getField<MutableState<AuthState>>(vm, "auth\$delegate").value = state
    }

    private fun install(
        api: FakeApi,
        devices: String = ALL_DEVICES,
        delayMs: Long = 0,
    ) = api.on(DEVICES_PATH, devices, bodyDelayMs = delayMs)

    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun repositoryHoldingRevoke(
        api: FakeApi,
        gate: RevokeGate,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun revokeDevice(deviceId: String) {
                gate.hold(deviceId) { raw.revokeDevice(deviceId) }
            }
        })
        return repo
    }

    private fun repositoryRejectingSecondDeviceRead(
        api: FakeApi,
        statusCode: Int,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        val calls = AtomicInteger(0)
        repo.rebindApi(object : ApiService by raw {
            override suspend fun devices(): List<DeviceOut> {
                val devices = raw.devices()
                if (calls.incrementAndGet() == 2) throw wrappedAuthorization(statusCode)
                return devices
            }
        })
        return repo
    }

    private fun repositoryWrappingRevokeAllFailure(api: FakeApi): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun revokeAllDevices() {
                try {
                    raw.revokeAllDevices()
                } catch (error: Exception) {
                    throw IOException("Wrapped revoke-all authorization rejection", error)
                }
            }
        })
        return repo
    }

    private fun repositoryHoldingRevokeAll(
        api: FakeApi,
        gate: RevokeGate,
    ): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun revokeAllDevices() {
                gate.hold { raw.revokeAllDevices() }
            }
        })
        return repo
    }

    private fun wrappedAuthorization(statusCode: Int): IOException = IOException(
        "Wrapped device authorization rejection",
        HttpException(Response.error<String>(statusCode, "{}".toResponseBody())),
    )

    private fun selectAndOpenEverywhere(label: String) {
        compose.onNode(hasText(label) and isSelectable()).performClick()
        openEverywhereConfirmation()
    }

    private fun openEverywhereConfirmation() {
        compose.onNodeWithText("Sign out everywhere", substring = false)
            .performScrollTo()
            .performClick()
        compose.onNodeWithText(CONFIRM_ALL_TITLE, substring = false).assertExists()
        compose.onNode(isDialog()).assertExists()
    }

    private fun assertNoDeviceSelected(row: String) {
        compose.onNode(hasText(row) and isSelectable()).assertIsNotSelected()
        compose.onNodeWithText("Select a device", substring = false).assertExists()
    }

    private fun assertFirstRealDetail() {
        compose.onNodeWithText("Web", substring = false).assertExists()
        compose.onNodeWithText("Last active ${fmtDateTime("2026-09-07T18:30:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("First seen ${fmtDateTime("2026-07-02T09:00:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("IP $FIRST_IP", substring = false).assertExists()
    }

    private fun assertSecondRealDetail() {
        compose.onNodeWithText("iPhone / iPad", substring = false).assertExists()
        compose.onNodeWithText("Last active ${fmtDateTime("2026-09-06T17:15:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("First seen ${fmtDateTime("2026-06-03T08:00:00Z")}", substring = false).assertExists()
        compose.onNodeWithText("IP $SECOND_IP", substring = false).assertExists()
        compose.onNodeWithText("Sign out", substring = false).assertExists()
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
        assertTrue(
            "Selection-only device requests must remain GET-only: ${allRequests().joinToString()}",
            allRequests().all { it.startsWith("GET ") },
        )
    }

    private fun assertEmptyBodies(api: FakeApi, method: String, path: String, count: Int) {
        val bodies = api.requestBodies
            .filter { (actualMethod, actualPath, _) ->
                actualMethod == method && actualPath == path
            }
            .map { it.third }
        assertEquals(List(count) { "" }, bodies)
    }

    private fun allRequests() = apis.flatMap { it.requests.toList() }

    private fun deviceReads(api: FakeApi) = api.requests.count { it == "GET $DEVICES_PATH" }

    private fun devicePath(id: String) = "$DEVICES_PATH/$id/revoke"

    private fun await(gate: RevokeGate) {
        compose.waitUntil(5_000) { gate.entered.isCompleted }
    }

    private class RevokeGate {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        @Volatile var targetId: String? = null
            private set

        suspend fun hold(deviceId: String, action: suspend () -> Unit) {
            targetId = deviceId
            hold(action)
        }

        suspend fun hold(action: suspend () -> Unit) {
            entered.complete(Unit)
            try {
                withContext(NonCancellable) {
                    release.await()
                    action()
                }
            } finally {
                exited.complete(Unit)
            }
        }

        fun open() {
            release.complete(Unit)
        }
    }

    private companion object {
        const val API_KEYS_PATH = "me/api-tokens"
        const val API_KEYS_NOTE = "This doesn't revoke your API keys — you can revoke them in Settings."
        const val LIVE_KEYS = """[{"id":"key-1","family_id":"fam-1","name":"Script","last_four":"1234","scopes":["measurements:read"],"read_only":true,"created_at":"2026-01-01T00:00:00Z","revoked_at":null,"expires_at":null}]"""
        const val DEVICES_PATH = "me/devices"
        const val REVOKE_ALL_PATH = "me/devices/revoke-all"
        const val LOGOUT_PATH = "auth/logout"
        const val TWO_FA_STATUS_PATH = "auth/2fa/status"
        const val SECOND_FAMILY_ID = "family-2"
        const val OWNER_DELAY_MS = 750L

        const val CURRENT_ID = "device-current"
        const val FIRST_ID = "device-laptop"
        const val SECOND_ID = "device-tablet"
        const val ACCOUNT_ID = "device-account"

        const val CURRENT_LABEL = "Pixel phone"
        const val FIRST_LABEL = "Family laptop browser"
        const val SECOND_LABEL = "Travel iPad"
        const val REPOSITORY_LABEL = "Repository-only browser"
        const val ACCOUNT_LABEL = "Account-two workstation"
        const val FAMILY_LABEL = "Family-two tablet"
        const val ROLE_LABEL = "Admin-role browser"

        const val CURRENT_IP = "198.51.100.10"
        const val FIRST_IP = "203.0.113.41"
        const val SECOND_IP = "203.0.113.52"
        const val REPOSITORY_IP = "203.0.113.61"
        const val ACCOUNT_IP = "203.0.113.62"
        const val FAMILY_IP = "203.0.113.63"

        const val SIGN_OUT_ERROR = "Could not sign out the device. Try again."
        const val REVOKE_ALL_ERROR = "Could not sign out everywhere. Try again."
        const val REVOKE_ALL_WARNING =
            "Every device — including this one — is signed out immediately. You'll need to sign in again."
        const val DEVICE_SIGNED_OUT = "Device signed out."
        const val CONFIRM_ALL_TITLE = "Sign out everywhere?"

        const val ALL_DEVICES =
            """[{"id":"$CURRENT_ID","label":"$CURRENT_LABEL","platform":"android","current":true,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z","ip_source":"direct","last_ip":"$CURRENT_IP"},{"id":"$FIRST_ID","label":"$FIRST_LABEL","platform":"web","current":false,"created_at":"2026-07-02T09:00:00Z","last_seen_at":"2026-09-07T18:30:00Z","ip_source":"direct","last_ip":"$FIRST_IP"},{"id":"$SECOND_ID","label":"$SECOND_LABEL","platform":"ios","current":false,"created_at":"2026-06-03T08:00:00Z","last_seen_at":"2026-09-06T17:15:00Z","ip_source":"direct","last_ip":"$SECOND_IP"}]"""

        const val CURRENT_ONLY =
            """[{"id":"$CURRENT_ID","label":"$CURRENT_LABEL","platform":"android","current":true,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z","ip_source":"direct","last_ip":"$CURRENT_IP"}]"""

        const val CURRENT_AND_SECOND =
            """[{"id":"$CURRENT_ID","label":"$CURRENT_LABEL","platform":"android","current":true,"created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z","ip_source":"direct","last_ip":"$CURRENT_IP"},{"id":"$SECOND_ID","label":"$SECOND_LABEL","platform":"ios","current":false,"created_at":"2026-06-03T08:00:00Z","last_seen_at":"2026-09-06T17:15:00Z","ip_source":"direct","last_ip":"$SECOND_IP"}]"""

        const val REPOSITORY_DEVICES =
            """[{"id":"device-repository","label":"$REPOSITORY_LABEL","platform":"web","current":false,"created_at":"2026-05-01T10:00:00Z","last_seen_at":"2026-09-01T10:00:00Z","ip_source":"direct","last_ip":"$REPOSITORY_IP"}]"""

        const val ACCOUNT_DEVICES =
            """[{"id":"$ACCOUNT_ID","label":"$ACCOUNT_LABEL","platform":"web","current":false,"created_at":"2026-05-02T10:00:00Z","last_seen_at":"2026-09-02T10:00:00Z","ip_source":"direct","last_ip":"$ACCOUNT_IP"}]"""

        const val FAMILY_DEVICES =
            """[{"id":"device-family","label":"$FAMILY_LABEL","platform":"ios","current":false,"created_at":"2026-05-03T10:00:00Z","last_seen_at":"2026-09-03T10:00:00Z","ip_source":"direct","last_ip":"$FAMILY_IP"}]"""

        const val ROLE_DEVICES =
            """[{"id":"device-role","label":"$ROLE_LABEL","platform":"web","current":false,"created_at":"2026-05-04T10:00:00Z","last_seen_at":"2026-09-04T10:00:00Z","ip_source":"direct","last_ip":"203.0.113.64"}]"""
    }
}
