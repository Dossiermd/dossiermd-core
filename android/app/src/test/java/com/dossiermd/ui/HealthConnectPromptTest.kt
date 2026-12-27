package com.dossiermd.ui

import androidx.activity.compose.LocalActivityResultRegistryOwner
import androidx.activity.result.ActivityResultRegistry
import androidx.activity.result.ActivityResultRegistryOwner
import androidx.activity.result.contract.ActivityResultContract
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.core.app.ActivityOptionsCompat
import androidx.health.connect.client.HealthConnectClient
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.LifecycleRegistry
import androidx.lifecycle.compose.LocalLifecycleOwner
import com.dossiermd.data.Session
import com.dossiermd.health.HealthConnectAccess
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.theme.ThemeMode
import java.lang.reflect.Proxy
import java.time.LocalDate
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Today's invitation to connect Health Connect, over a permission screen that answers as told. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HealthConnectPromptTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var vm: MainViewModel
    private val opened = mutableListOf<String>()
    private val steps = "android.permission.health.READ_STEPS"
    /** What the phone answers to the permission request, and the requests it saw. */
    private var allows = emptySet<String>()
    private val asked = java.util.concurrent.CopyOnWriteArrayList<Any?>()
    @Volatile private var access = access()
    private var offline by mutableStateOf(false)
    private val phone = object : ActivityResultRegistryOwner {
        override val activityResultRegistry = object : ActivityResultRegistry() {
            override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                asked += input
                dispatchResult(requestCode, allows)
            }
        }
    }

    private fun access(available: Boolean = true, needsUpdate: Boolean = false, sharing: Boolean = false) =
        HealthConnectAccess(available, needsUpdate, false, listOf("Steps" to sharing, "Weight" to false))
    private fun session(role: String = "owner", self: String? = "mem-1", onboarding: Map<String, String> = mapOf("welcome" to "done"), on: Boolean = true) =
        testSession(role = role, selfMemberId = self, onboarding = onboarding,
            featureFlags = TEST_FEATURE_FLAGS + ("integration_health_connect" to on))

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("families/$FAMILY_ID/sleep-entries", "[]")
            .on("families/$FAMILY_ID/nutrition-goal", """{"member_id":"mem-1"}""")
            .on("families/$FAMILY_ID/cycle-preference", """{"member_id":"mem-1"}""")
            .onMethod("me", "PATCH", "{}", 503)
    }
    @After fun teardown() { api.stop(); OfflineState.markOnline() }

    private fun show(session: Session = session(), theme: ThemeMode = ThemeMode.LIGHT, fontScale: Float = 1f) {
        vm = testViewModel(api.repository())
        compose.renderScreen(theme = theme, fontScale = fontScale) {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides phone) {
                HealthConnectPrompt(vm, session, offline, { access }) { opened += "details" }
            }
        }
        compose.settleFakeApi()
    }
    /** Puts a phone that has already allowed [granted] behind the real manager, whose client is a private lazy. */
    private fun phoneShares(granted: () -> Set<String>) {
        val client = Proxy.newProxyInstance(HealthConnectClient::class.java.classLoader, arrayOf(HealthConnectClient::class.java)) { _, method, _ ->
            if (method.name != "getPermissionController") throw UnsupportedOperationException(method.name)
            Proxy.newProxyInstance(method.returnType.classLoader, arrayOf(method.returnType)) { _, _, _ -> granted() }
        }
        HealthConnectManager::class.java.getDeclaredField("client\$delegate").apply { isAccessible = true }
            .set(vm.repo.health, lazyOf(client as HealthConnectClient))
    }
    private fun onboardingPatches() = api.requestBodies.filter { it.first == "PATCH" && it.second == "me" }.map { it.third }

    @Test fun todayLeadsWithIt() {
        vm = testViewModel(api.repository())
        val session = session(onboarding = mapOf("welcome" to "done", FIRST_STEPS_KEY to "done"))
        compose.renderScreen {
            TodayScreen(vm, session, LocalDate.of(2026, 9, 7), { opened += it }, { _, _ -> }, {}, healthAccess = { access })
        }
        compose.awaitText(HEALTH_PROMPT_TITLE)
        compose.awaitText("Good first steps")
        val prompt = compose.onNodeWithTag("health-prompt").assertIsDisplayed().fetchSemanticsNode().boundsInRoot
        assertTrue(prompt.bottom <= compose.onNodeWithTag("first-steps").fetchSemanticsNode().boundsInRoot.top)
        compose.capture("health-prompt-today")
    }

    @Test fun drawnLight() { show(); compose.awaitText(HEALTH_PROMPT_TITLE); compose.captureTagged("health-prompt", "health-prompt-light") }
    @Test fun drawnDarkAtDoubleText() {
        show(theme = ThemeMode.DARK, fontScale = 2f); compose.awaitText(HEALTH_PROMPT_TITLE)
        compose.captureTagged("health-prompt", "health-prompt-dark-large")
    }

    @Test fun notNowHidesItAndIsRemembered() {
        show(); compose.awaitText(HEALTH_PROMPT_TITLE)
        compose.onNodeWithText("Not now").performClick()
        compose.waitUntilShowing(10_000) { onboardingPatches().any { "\"health_prompt\":\"skipped\"" in it } }
        // The save was refused, and it still stays away.
        compose.onNodeWithText(HEALTH_PROMPT_TITLE).assertDoesNotExist()
    }

    @Test fun whoIsAsked() {
        assertTrue(wantsHealthPrompt(session()))
        assertFalse(wantsHealthPrompt(session(role = "viewer")))
        assertFalse(wantsHealthPrompt(session(self = null)))
        assertFalse(wantsHealthPrompt(session(on = false)))
        assertFalse(wantsHealthPrompt(session(onboarding = mapOf(HEALTH_PROMPT_ONBOARDING_KEY to "skipped"))))
        assertFalse(wantsHealthPrompt(session().let { it.copy(me = it.me.copy(is_demo = true)) }))
    }

    @Test fun aPhoneThatSharesAlreadyIsNotAsked() {
        access = access(sharing = true); show()
        compose.onNodeWithText(HEALTH_PROMPT_TITLE).assertDoesNotExist()
    }
    @Test fun aPhoneThatCannotRunHealthConnectIsNotAsked() {
        access = access(available = false); show()
        compose.onNodeWithText(HEALTH_PROMPT_TITLE).assertDoesNotExist()
    }
    @Test fun aPhoneWithoutTheAppIsSentToTheStore() {
        access = access(available = false, needsUpdate = true); show()
        compose.awaitText("Get Health Connect")
        compose.onNodeWithText("Set up Health Connect").assertDoesNotExist()
    }

    @Test fun allowingItSyncsAndSaysWhatCameIn() {
        allows = setOf(steps); show()
        compose.onNodeWithText("Set up Health Connect").performClick()
        compose.awaitText("Health Connect is connected")
        assertEquals(vm.repo.health.permissions, asked.single())
        compose.waitUntilShowing(10_000) { !vm.syncing }
        compose.runOnIdle { vm.syncMessage = "Synced 1284 readings and 31 sleep sessions from Health Connect." }
        compose.awaitText("Synced 1284 readings and 31 sleep sessions from Health Connect.")
        compose.captureTagged("health-prompt", "health-prompt-connected")
        compose.onNodeWithText("See details").performClick()
        assertEquals(listOf("details"), opened)
        compose.onNodeWithText("Done").performClick()
        compose.onNodeWithTag("health-prompt").assertDoesNotExist()
        assertTrue(onboardingPatches().isEmpty())
    }

    @Test fun allowingNothingSyncsNothingAndSaysHowToAllowIt() {
        // The history permission alone shares no reading.
        allows = setOf("android.permission.health.READ_HEALTH_DATA_HISTORY"); show()
        compose.onNodeWithText("Set up Health Connect").performClick()
        compose.awaitText(HEALTH_CONNECT_NOTHING_SHARED)
        compose.onNodeWithText("Open Health Connect").assertIsEnabled()
        assertFalse(vm.syncing)
        assertTrue(api.requests.none { "health-sources" in it })
        compose.captureTagged("health-prompt", "health-prompt-nothing-shared")
    }

    /** Back on the permission screen answers "nothing", also when some kinds were allowed long ago. */
    @Test fun backOnThePermissionScreenStillSyncsWhatIsShared() {
        show(); phoneShares { setOf(steps) }
        compose.onNodeWithText("Set up Health Connect").performClick()
        compose.awaitText("Health Connect is connected")
        compose.onNodeWithText(HEALTH_CONNECT_NOTHING_SHARED).assertDoesNotExist()
    }

    /** The background settings can turn the automatic sync off, so coming back must start this one by itself. */
    @Test fun allowingItInHealthConnectAfterANoSyncsOnReturn() {
        val screen = object : LifecycleOwner { override val lifecycle = LifecycleRegistry(this) }
        compose.runOnUiThread { screen.lifecycle.currentState = Lifecycle.State.RESUMED }
        var granted = emptySet<String>()
        lateinit var connect: HealthConnectStart
        val answers = mutableListOf<Boolean>()
        vm = testViewModel(api.repository()); phoneShares { granted }
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides phone, LocalLifecycleOwner provides screen) {
                connect = rememberHealthConnectStart(vm, session(), ExternalActivityAction()) { answers += it }
            }
        }
        compose.runOnIdle { connect.start() }
        compose.waitUntilShowing(10_000) { connect.nothingShared }
        assertTrue(api.requests.none { "health-sources" in it })
        granted = setOf(steps)
        compose.runOnUiThread { screen.lifecycle.currentState = Lifecycle.State.STARTED; screen.lifecycle.currentState = Lifecycle.State.RESUMED }
        compose.waitUntilShowing(10_000) { !connect.nothingShared && api.requests.any { "health-sources" in it } }
        assertEquals(listOf(false, true), answers)
    }

    /** Coming back from the permission screen also starts the automatic sync, which is silent by itself. */
    @Test fun aFailedFirstSyncIsSaidWhenTheAutomaticOneRanFirst() {
        val reached = java.util.concurrent.CountDownLatch(1)
        val goOn = java.util.concurrent.CountDownLatch(1)
        api.onMethodResponse("families/$FAMILY_ID/health-sources", "GET") {
            reached.countDown(); goOn.await(20, java.util.concurrent.TimeUnit.SECONDS)
            okhttp3.mockwebserver.MockResponse().setResponseCode(503).setBody("{}")
        }
        vm = testViewModel(api.repository()); phoneShares { setOf(steps) }
        kotlinx.coroutines.runBlocking {
            vm.repo.tokens.clearHealthSourceId(); vm.repo.tokens.setBgWifiOnly(false); vm.repo.tokens.setBgJobHealth(true)
        }
        compose.renderScreen { }
        try {
            compose.runOnIdle { vm.autoSyncHealth(session()) }
            compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); reached.count == 0L }
            assertTrue(vm.syncing)
            compose.runOnUiThread { vm.syncHealthIfShared(session(), null, {}, emptySet()) {} }
            org.robolectric.shadows.ShadowLooper.idleMainLooper()
        } finally { goOn.countDown() }
        compose.waitUntil(10_000) { org.robolectric.shadows.ShadowLooper.idleMainLooper(); !vm.syncing }
        assertNotNull(vm.syncMessage)
    }

    @Test fun theOfferWaitsForAConnectionButTheResultStays() {
        offline = true; show()
        compose.onNodeWithTag("health-prompt").assertDoesNotExist()
        compose.runOnIdle { offline = false }
        compose.awaitText(HEALTH_PROMPT_TITLE)
        phoneShares { setOf(steps) }
        compose.onNodeWithText("Set up Health Connect").performClick()
        compose.awaitText("Health Connect is connected")
        compose.runOnIdle { offline = true }
        compose.waitForIdle()
        compose.onNodeWithText("Health Connect is connected").assertIsDisplayed()
    }

    @Test fun anAnswerThatComesBackBehindTheAppLockWaitsForTheUnlock() {
        var hidden by mutableStateOf(false)
        val answers = mutableListOf<Boolean>()
        lateinit var connect: HealthConnectStart
        val waiting = object : ActivityResultRegistryOwner {
            override val activityResultRegistry = object : ActivityResultRegistry() {
                override fun <I, O> onLaunch(requestCode: Int, contract: ActivityResultContract<I, O>, input: I, options: ActivityOptionsCompat?) {
                    HiddenShell.cover(); hidden = true
                    dispatchResult(requestCode, setOf(steps))
                }
            }
        }
        vm = testViewModel(api.repository()); phoneShares { setOf(steps) }
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides waiting) {
                LockableShell(hidden) { connect = rememberHealthConnectStart(vm, session(), ExternalActivityAction()) { answers += it } }
            }
        }
        compose.runOnIdle { connect.start() }
        compose.waitUntilShowing(10_000) { hidden }
        repeat(10) { compose.waitForIdle(); Thread.sleep(50) }
        assertTrue(answers.isEmpty())
        compose.runOnIdle { hidden = false }
        compose.waitUntilShowing(10_000) { answers == listOf(true) }
    }

    @Test fun leavingTheScreenBeforeTheRequestDoesNotEndTheApp() {
        var shown by mutableStateOf(true)
        lateinit var start: () -> Unit
        vm = testViewModel(api.repository())
        compose.renderScreen {
            CompositionLocalProvider(LocalActivityResultRegistryOwner provides phone) {
                if (shown) start = rememberHealthConnectStart(vm, session(), ExternalActivityAction()).start
            }
        }
        compose.runOnIdle { shown = false }
        compose.waitForIdle()
        compose.runOnUiThread { start() }
        repeat(20) { compose.waitForIdle(); Thread.sleep(50) }
        assertTrue(asked.isEmpty())
    }
}
