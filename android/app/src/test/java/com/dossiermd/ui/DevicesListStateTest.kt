package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.DeviceOut
import com.dossiermd.data.FamilyKeyChange
import com.dossiermd.data.offline.KnownOfflineApi
import com.dossiermd.ui.theme.Motion
import kotlinx.coroutines.CompletableDeferred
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
import org.robolectric.shadows.ShadowLooper

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DevicesListStateTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val path = "me/devices"
    private val populated =
        """[{"id":"this","label":"Pixel phone","platform":"android","current":true,"ip_source":"unavailable","created_at":"2026-08-01T10:00:00Z","last_seen_at":"2026-09-08T10:00:00Z"}]"""

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().strict()
    }

    @After fun teardown() {
        OfflineState.markOnline()
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
        }
    }

    @Test fun delayedReadUsesListSkeletonWithoutSpinnerBeforeDataLands() {
        api.on(path, populated, bodyDelayMs = 2_500)

        render()
        compose.waitUntil(5_000) { api.requests.contains("GET $path") }

        compose.onNodeWithContentDescription("Loading signed-in devices").assertExists()
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onNodeWithText("Pixel phone", substring = false).assertDoesNotExist()

        compose.awaitText("Pixel phone")
        assertReads(1)
    }

    @Test fun loadedRowsReplaceSkeletonAfterCanonicalCrossfadeWithoutOverlap() {
        assertEquals(120, Motion.SKELETON_MS)
        val responseReady = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val repo = api.on(path, populated).repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun devices(): List<DeviceOut> {
                val rows = raw.devices()
                responseReady.complete(Unit)
                release.await()
                return rows
            }
        })
        val vm = compose.loggedInTestViewModel(repo)

        compose.renderScreen { DevicesScreen(vm) }
        compose.waitUntil(5_000) { responseReady.isCompleted }
        val safetyCopy = "Signing out another device ends its session immediately."
        val skeleton = compose.onNodeWithContentDescription("Loading signed-in devices")
        skeleton.assertExists()
        val initialSafetyTop =
            compose.onNodeWithText(safetyCopy).getUnclippedBoundsInRoot().top

        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { release.complete(Unit) }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            skeleton.assertExists()

            compose.mainClock.advanceTimeBy(
                (Motion.SKELETON_MS - 1).toLong(),
                ignoreFrameDuration = true,
            )
            compose.waitForIdle()
            skeleton.assertExists()
            val loadingBounds = skeleton.getUnclippedBoundsInRoot()
            val safetyBounds =
                compose.onNodeWithText(safetyCopy).getUnclippedBoundsInRoot()
            assertTrue(
                "Outgoing skeleton overlaps Devices safety copy",
                loadingBounds.bottom <= safetyBounds.top,
            )
            assertEquals(initialSafetyTop, safetyBounds.top)

            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            compose.mainClock.advanceTimeByFrame() // deferred state settles at the endpoint
            compose.mainClock.advanceTimeByFrame() // outgoing semantics dispose next
            compose.waitForIdle()
            skeleton.assertDoesNotExist()
            compose.onNodeWithText("Pixel phone", substring = false).assertExists()
            compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
                .assertCountEquals(0)
        } finally {
            release.complete(Unit)
            compose.mainClock.autoAdvance = true
        }
        assertReads(1)
    }

    @Test fun signingOutEverywhereSaysItDeletesAnUnsavedRecoveryPhrase() {
        api.on(path, populated).on("me/api-tokens", "[]")
        FamilyKeyChange.forget()
        try {
            render()
            compose.awaitText("Pixel phone")
            compose.onNodeWithText("Sign out everywhere").performScrollTo().performClick()
            compose.awaitText("Sign out everywhere?")
            compose.onNodeWithText(KeyChangeCopy.SIGN_OUT).assertDoesNotExist()
            compose.runOnIdle { publishUnsavedPhrase() }
            compose.awaitText(KeyChangeCopy.SIGN_OUT)
        } finally {
            FamilyKeyChange.forget()
        }
    }

    @Test fun failedReadExplainsSafetyAndRetryCanResolveToEmpty() {
        api.on(path, "{}", statusCode = 503)
        renderFailed()

        compose.onNodeWithText("The device list is unavailable right now. Nothing has been signed out.")
            .assertExists()
        compose.onNodeWithText("HTTP 503", substring = true).assertExists()
        compose.onAllNodesWithText("pull", substring = true, ignoreCase = true).assertCountEquals(0)

        api.on(path, "[]")
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()

        compose.awaitText("No signed-in devices recorded yet.")
        compose.awaitText("Devices appear here after this account is used to sign in.")
        compose.onNodeWithText("Could not load devices", substring = false).assertDoesNotExist()
        assertReads(2)
    }

    @Test fun failedReadRetryCanResolveToPopulatedRows() {
        api.on(path, "{}", statusCode = 503)
        renderFailed()

        api.on(path, populated)
        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()

        compose.awaitText("Pixel phone")
        // The section label; the row carries the same words as its tag.
        compose.onNode(hasText("This device", substring = false) and hasClickAction().not()).assertExists()
        compose.onNode(hasText("Pixel phone") and hasText("This device")).assertExists()
        compose.onNodeWithText("Could not load devices", substring = false).assertDoesNotExist()
        assertReads(2)
    }

    @Test fun enlargedFailureKeepsSafetyCopyAndRetryReachable() {
        api.on(path, "{}", statusCode = 503)
        render(fontScale = 2f)
        compose.awaitText("Could not load devices")

        compose.onNodeWithText("The device list is unavailable right now. Nothing has been signed out.")
            .performScrollTo()
            .assertIsDisplayed()
        api.on(path, "[]")
        compose.onNodeWithText("Try again", substring = false)
            .performScrollTo()
            .assertIsDisplayed()
            .assertIsEnabled()
            .performClick()

        compose.awaitText("No signed-in devices recorded yet.")
        assertReads(2)
    }

    @Test fun mountedOfflineDeviceListRefetchesWhenConnectivityRecovers() {
        val repo = api.on(path, populated).repository()
        repo.rebindApi(KnownOfflineApi.wrap(repo.rawApi))
        val vm = compose.loggedInTestViewModel(repo)
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.renderScreen { DevicesScreen(vm) }
        compose.awaitText("Could not load devices")
        assertReads(0)
        val version = OfflineState.recoveryVersion

        compose.runOnIdle { OfflineState.markOnline() }

        compose.awaitText("Pixel phone")
        compose.onNodeWithText("Could not load devices", substring = false).assertDoesNotExist()
        assertEquals(version + 1, OfflineState.recoveryVersion)
        assertReads(1)
    }

    @Test fun knownOfflineDeviceListRetryReachesTheNetwork() {
        val repo = api.on(path, populated).repository()
        repo.rebindApi(KnownOfflineApi.wrap(repo.rawApi))
        val vm = compose.loggedInTestViewModel(repo)
        compose.runOnIdle { OfflineState.markOffline(null) }
        compose.renderScreen { DevicesScreen(vm) }
        compose.awaitText("Could not load devices")
        assertReads(0)

        compose.onNodeWithText("Try again", substring = false).performScrollTo().performClick()

        compose.awaitText("Pixel phone")
        compose.onNodeWithText("Could not load devices", substring = false).assertDoesNotExist()
        assertTrue("A retry must not claim connectivity recovered", OfflineState.offline)
        assertReads(1)
    }

    @Test fun historyDatesHonorBothLondonTransitionsAndKathmanduPreferences() {
        val previousFormat = DateFormatPrefs.context
        val previousZone = DateFormatPrefs.timeZone
        val previousLocale = java.util.Locale.getDefault()
        val repo = api.repository()
        val screenVm = mutableStateOf<MainViewModel?>(null)
        try {
            java.util.Locale.setDefault(java.util.Locale.US)
            compose.renderScreen {
                screenVm.value?.let { vm -> key(vm) { DevicesScreen(vm) } }
            }
            val vectors = listOf(
                listOf("Europe/London", "dmy", "h24", "2026-03-29T00:30:00Z", "2026-03-29T01:30:00Z", "29/03/2026 00:30", "29/03/2026 02:30"),
                listOf("Europe/London", "dmy", "h24", "2026-10-25T00:30:00Z", "2026-10-25T01:30:00Z", "25/10/2026 01:30", "25/10/2026 01:30"),
                listOf("Asia/Kathmandu", "ymd", "h24", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "2026-10-19 02:15", "2026-10-19 02:15"),
                listOf("Asia/Kathmandu", "mdy", "h12", "2026-10-18T20:30:00Z", "2026-10-18T20:30:00Z", "10/19/2026 2:15 AM", "10/19/2026 2:15 AM"),
            )
            vectors.forEach { v ->
                // Enter with confirmed account preferences. The two Kathmandu
                // payloads are equal, so a background refresh need not recompose their date rows.
                val session = testSession().let {
                    it.copy(me = it.me.copy(date_style = v[1], time_style = v[2], timezone = v[0]))
                }
                // A login ends with its screens gone; one still up would read again for the next login.
                compose.runOnIdle { screenVm.value = null }
                val vm = compose.loggedInTestViewModel(repo, session)
                compose.waitUntil(5_000) {
                    ShadowLooper.idleMainLooper()
                    vm.dateStyle == v[1] && vm.timeStyle == v[2] &&
                        DateFormatPrefs.dateStyle == v[1] && DateFormatPrefs.timeStyle == v[2] &&
                        DateFormatPrefs.timeZone == v[0]
                }
                api.on(path, """[{"id":"history","label":"Laptop","current":true,"created_at":"${v[3]}","last_seen_at":"${v[4]}"}]""")
                compose.runOnIdle { screenVm.value = vm }
                compose.awaitText("First seen ${v[5]}")
                compose.onNodeWithText("Last active ${v[6]}", substring = true).assertExists()
                compose.onNodeWithText("OS/browser unavailable", substring = true).assertExists()
                compose.onNodeWithText("IP unavailable", substring = true).assertExists()
                compose.onNodeWithText("Device reference", substring = true).assertDoesNotExist()
            }
            assertReads(vectors.size)
        } finally {
            compose.runOnIdle { screenVm.value = null }
            java.util.Locale.setDefault(previousLocale)
            DateFormatPrefs.apply(AccountFormatPreferences(previousFormat.country, previousFormat.dateStyle, previousFormat.timeStyle, previousZone))
        }
    }

    private fun render(fontScale: Float = 1f) {
        val vm = compose.loggedInTestViewModel(api.repository())
        compose.renderScreen(fontScale = fontScale) { DevicesScreen(vm) }
    }

    private fun renderFailed() {
        render()
        compose.awaitText("Could not load devices")
    }

    private fun assertReads(count: Int) {
        assertEquals(List(count) { "GET $path" }, api.requests.toList())
    }
}
