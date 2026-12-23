package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.ProgressBarRangeInfo
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.health.connect.client.HealthConnectClient
import androidx.health.connect.client.PermissionController
import androidx.health.connect.client.records.Record
import androidx.health.connect.client.records.SleepSessionRecord
import androidx.health.connect.client.records.WeightRecord
import androidx.health.connect.client.records.metadata.Metadata
import androidx.health.connect.client.request.ReadRecordsRequest
import androidx.health.connect.client.response.ReadRecordsResponse
import androidx.health.connect.client.units.Mass
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.HealthSourceCreate
import com.dossiermd.data.HealthSourceOut
import com.dossiermd.data.IntegrationOut
import com.dossiermd.data.MeasurementBatch
import com.dossiermd.data.MeasurementBatchOut
import com.dossiermd.data.MeasurementOut
import com.dossiermd.data.SleepEntryCreate
import com.dossiermd.data.SleepEntryOut
import com.dossiermd.health.HealthConnectManager
import com.dossiermd.ui.theme.Motion
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.NonCancellable
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import retrofit2.HttpException
import retrofit2.Response
import java.io.IOException
import java.lang.reflect.InvocationHandler
import java.lang.reflect.Proxy
import java.time.Duration
import java.time.Instant

/** Real Integrations reads: independent first-load shapes, motion and protected-state ownership. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class IntegrationsReadStateTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val apis = mutableListOf<FakeApi>()
    private val gates = mutableListOf<Gate>()

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        PendingOAuth.clear()
        api = newApi()
        install(api)
    }

    @After fun teardown() {
        gates.forEach { it.open() }
        compose.mainClock.autoAdvance = true
        ActivePerson.memberId = null
        PendingOAuth.clear()
        try {
            apis.forEach { it.assertNoUnmatchedRequests() }
        } finally {
            apis.asReversed().forEach { runCatching { it.stop() } }
        }
    }

    @Test fun pendingSlicesUseOneNonInteractiveCardEachAndKeepLocalSurfacesReal() {
        val source = gate()
        val connection = gate()
        val controls = Controls(source = source, connection = connection)
        val vm = testViewModel(repository(api, controls))
        var imports = 0
        compose.renderScreen {
            IntegrationsScreen(vm, session(), onOpenImport = { imports++ })
        }
        await(source, connection)
        assertReadCount(api, FAMILY_ID, 1)
        val initialSourceReads = api.requests.count { it == "GET families/$FAMILY_ID/health-sources" }

        compose.onNodeWithText("Where readings come from", substring = false).assertExists()
        compose.onNodeWithText("Apps feeding Health Connect", ignoreCase = true).assertExists()
        compose.onNodeWithText("Manage in Health Connect", substring = false).assertIsEnabled()
        compose.onNodeWithText("Import a file instead", substring = false).performClick()
        assertEquals(1, imports)
        compose.onNodeWithText("Connect apps and devices", substring = false)
            .performScrollTo().performClick()
        compose.awaitText("Hide connection setup")
        compose.onNodeWithText("Sync your health data automatically.", substring = true).assertExists()
        compose.onNodeWithText("Samsung Health", substring = false, ignoreCase = true)
            .performScrollTo().assertExists()
        // The real setup disclosure mounts HealthConnectSyncCard, which owns its own source
        // read and an ON_RESUME refresh. The resume may supersede its first read before dispatch.
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET families/$FAMILY_ID/health-sources" } > initialSourceReads
        }

        assertShape(SOURCE, manager = false)
        assertShape(CONNECTION, manager = true)
        compose.onAllNodes(hasProgressBarRangeInfo(ProgressBarRangeInfo.Indeterminate))
            .assertCountEquals(0)
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(OLD_CONNECTION, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Registered sources", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Connected", substring = false).assertDoesNotExist()
        source.open()
        connection.open()
        awaitLoaded()
        val setupSourceReads = api.requests.count { it == "GET families/$FAMILY_ID/health-sources" } - initialSourceReads
        assertTrue("Health Connect setup owns one source read plus at most one resume refresh", setupSourceReads in 1..2)
        assertEquals(1, api.requests.count { it == "GET families/$FAMILY_ID/integrations" })
        assertOnlyReads()
    }

    @Test fun viewerConnectionSkeletonDoesNotReserveManagerActions() {
        val source = gate()
        val connection = gate()
        val vm = testViewModel(repository(api, Controls(source, connection)))
        compose.renderScreen { IntegrationsScreen(vm, session("viewer")) }
        await(source, connection)
        assertShape(CONNECTION, manager = false)
        compose.onNodeWithText("Sync now", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Remove", substring = false).assertDoesNotExist()
        source.open()
        connection.open()
        awaitLoaded()
        assertOnlyReads()
    }

    @Test fun capturesLightPendingAndSourceLoadedPartialActuals() {
        val source = gate()
        val connection = gate()
        val vm = testViewModel(repository(api, Controls(source, connection)))
        compose.renderScreen { IntegrationsScreen(vm, session(), onOpenImport = {}) }
        await(source, connection)
        assertShape(SOURCE, manager = false)
        assertShape(CONNECTION, manager = true)

        frame(CONNECTION).performScrollTo()
        compose.capture("integrations-loading-light")

        transition(SOURCE, source, OLD_SOURCE) {}
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertExists()
        compose.onNodeWithText(
            "0 apps at the last phone sync · 1 registered source for this person",
            substring = false,
        ).assertExists()
        compose.onNodeWithContentDescription(description(CONNECTION)).assertExists()
        frame(CONNECTION).performScrollTo()
        compose.capture("integrations-source-loaded-connection-loading")

        connection.open()
        awaitLoaded()
        assertOnlyReads()
    }

    @Test fun capturesDarkLargePendingActual() {
        val source = gate()
        val connection = gate()
        val vm = testViewModel(repository(api, Controls(source, connection)))
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            IntegrationsScreen(vm, session(), onOpenImport = {})
        }
        await(source, connection)
        assertShape(SOURCE, manager = false)
        assertShape(CONNECTION, manager = true)
        frame(CONNECTION).performScrollTo()
        compose.capture("integrations-loading-dark-large")

        source.open()
        connection.open()
        awaitLoaded()
        assertOnlyReads()
    }

    @Test fun pendingSlicesMatchLoadedGeometryAtDefaultText() =
        pendingSlicesMatchLoadedGeometry(fontScale = 1f)

    @Test fun pendingSlicesMatchLoadedGeometryAtLargeText() =
        pendingSlicesMatchLoadedGeometry(fontScale = 2f)

    private fun pendingSlicesMatchLoadedGeometry(fontScale: Float) {
        val source = gate()
        val connection = gate()
        val vm = testViewModel(repository(api, Controls(source, connection)))
        compose.renderScreen(heightDp = 1_800, fontScale = fontScale) {
            IntegrationsScreen(vm, session())
        }
        await(source, connection)
        compose.onNodeWithText("While Oura is connected here", substring = true).assertDoesNotExist()

        val pendingFrames = listOf(SOURCE, CONNECTION).associateWith { slice ->
            frame(slice).performScrollTo().getUnclippedBoundsInRoot()
        }
        val pendingAction = compose
            .onNodeWithTag("$CONNECTION-loading-actions", useUnmergedTree = true)
            .getUnclippedBoundsInRoot()

        source.open()
        connection.open()
        awaitLoaded()
        compose.waitForIdle()
        compose.onNodeWithText("While Oura is connected here", substring = true).assertExists()
        // This fixture has a diagnostic but an active status, so it gets only the general note.
        compose.onNodeWithText("This connection is failing", substring = true).assertDoesNotExist()

        listOf(SOURCE, CONNECTION).forEach { slice ->
            val bounds = frame(slice).performScrollTo().getUnclippedBoundsInRoot()
            assertEquals(
                "$slice skeleton must reserve the loaded slice height at ${fontScale}x text",
                with(pendingFrames.getValue(slice)) { (bottom - top).value },
                (bounds.bottom - bounds.top).value,
                1f,
            )
        }
        val loadedFrame = frame(CONNECTION).getUnclippedBoundsInRoot()
        val loadedAction = compose
            .onNodeWithTag("integrations-connection-actions", useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val loadedActionTop = loadedAction.top.value
        val loadedActionBottom = loadedAction.bottom.value
        val pendingFrame = pendingFrames.getValue(CONNECTION)
        assertEquals(
            "Manager action skeleton must reserve the loaded action-row height at ${fontScale}x text",
            (pendingAction.bottom - pendingAction.top).value,
            loadedActionBottom - loadedActionTop,
            1f,
        )
        assertEquals(
            "Manager action skeleton must start where the loaded action row starts at ${fontScale}x text",
            (pendingAction.top - pendingFrame.top).value,
            loadedActionTop - loadedFrame.top.value,
            1f,
        )
        assertEquals(
            "Manager action skeleton must end where the loaded action row ends at ${fontScale}x text",
            (pendingAction.bottom - pendingFrame.top).value,
            loadedActionBottom - loadedFrame.top.value,
            1f,
        )
        assertOnlyReads()
    }

    @Test fun sourcesFinishTheir119msTransitionWhileConnectionsRemainPending() =
        independentTransitions(sourceFirst = true)

    @Test fun connectionsFinishTheir119msTransitionWhileSourcesRemainPending() =
        independentTransitions(sourceFirst = false)

    private fun independentTransitions(sourceFirst: Boolean) {
        val source = gate()
        val connection = gate()
        val vm = testViewModel(repository(api, Controls(source, connection)))
        compose.renderScreen { IntegrationsScreen(vm, session(), onOpenImport = {}) }
        await(source, connection)
        val sourceReadsBeforeSetup = api.requests.count {
            it == "GET families/$FAMILY_ID/health-sources"
        }
        openSetup()
        compose.awaitText("Samsung Health")
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET families/$FAMILY_ID/health-sources" } >
                sourceReadsBeforeSetup
        }
        compose.waitForIdle()
        val footer = compose.onNodeWithText("Import a file instead", substring = false)
            .getUnclippedBoundsInRoot()
        val local = compose.onNodeWithText("Manage in Health Connect", substring = false)
            .getUnclippedBoundsInRoot()
        val assertStableLocalSurfaces = {
            compose.onNodeWithText("Samsung Health", substring = false, ignoreCase = true)
                .assertExists()
            assertEquals(footer, compose.onNodeWithText("Import a file instead", substring = false)
                .getUnclippedBoundsInRoot())
            assertEquals(local, compose.onNodeWithText("Manage in Health Connect", substring = false)
                .getUnclippedBoundsInRoot())
        }
        val first = if (sourceFirst) SOURCE else CONNECTION
        val second = if (sourceFirst) CONNECTION else SOURCE
        transition(first, if (sourceFirst) source else connection,
            if (sourceFirst) OLD_SOURCE else OLD_CONNECTION, assertStableLocalSurfaces)
        compose.onNodeWithContentDescription(description(second)).assertExists()
        body(second).assertExists()
        assertStableLocalSurfaces()
        transition(second, if (sourceFirst) connection else source,
            if (sourceFirst) OLD_CONNECTION else OLD_SOURCE, assertStableLocalSurfaces)
        assertNoSkeletons()
        awaitLoaded()
        assertStableLocalSurfaces()
        val setupSourceReads = api.requests.count {
            it == "GET families/$FAMILY_ID/health-sources"
        } - sourceReadsBeforeSetup
        assertTrue("Health Connect setup owns one source read plus at most one resume refresh",
            setupSourceReads in 1..2)
        assertEquals(1, api.requests.count { it == "GET families/$FAMILY_ID/integrations" })
        assertOnlyReads()
    }

    private fun transition(
        slice: String,
        gate: Gate,
        loadedText: String,
        assertStableLocalSurfaces: () -> Unit,
    ) {
        assertEquals(120, Motion.SKELETON_MS)
        val initial = frame(slice).getUnclippedBoundsInRoot()
        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle { gate.open() }
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            compose.onAllNodesWithText(loadedText, substring = false).assertCountEquals(1)
            compose.onNodeWithContentDescription(description(slice)).assertDoesNotExist()
            body(slice).assertExists()
            // The next frame establishes animation playtime zero after installing the target.
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            val started = compose.mainClock.currentTime
            compose.mainClock.advanceTimeBy(119, ignoreFrameDuration = true)
            compose.waitForIdle()
            assertEquals(started + 119, compose.mainClock.currentTime)
            body(slice).assertExists()
            compose.onNodeWithContentDescription(description(slice)).assertDoesNotExist()
            val during = frame(slice).getUnclippedBoundsInRoot()
            assertEquals("Slice top must remain fixed through 119ms", initial.top.value, during.top.value, .01f)
            assertEquals("Slice bottom must remain fixed through 119ms", initial.bottom.value, during.bottom.value, .01f)
            assertStableLocalSurfaces()
            compose.mainClock.advanceTimeBy(1, ignoreFrameDuration = true)
            assertEquals(started + 120, compose.mainClock.currentTime)
            // AnimatedContent reaches its endpoint at 120 ms; Compose disposes the outgoing
            // semantics on the following scheduled frames (the same contract pinned by
            // DevicesListStateTest and HomeLoadingTransitionTest).
            compose.mainClock.advanceTimeByFrame()
            compose.mainClock.advanceTimeByFrame()
            compose.waitForIdle()
            body(slice).assertDoesNotExist()
            compose.onNodeWithText(loadedText, substring = false).assertExists()
            val finished = frame(slice).getUnclippedBoundsInRoot()
            assertEquals("Slice top must remain fixed at 120ms", initial.top.value, finished.top.value, .01f)
            assertEquals("Slice bottom must remain fixed at 120ms", initial.bottom.value, finished.bottom.value, .01f)
            assertStableLocalSurfaces()
        } finally {
            gate.open()
            compose.mainClock.autoAdvance = true
        }
    }

    @Test fun repositoryChangeDisposesMessagesSetupAndOldRows() = identityChange(Change.REPOSITORY)
    @Test fun accountChangeDisposesMessagesSetupAndOldRows() = identityChange(Change.ACCOUNT)
    @Test fun familyChangeDisposesMessagesSetupAndOldRows() = identityChange(Change.FAMILY)
    @Test fun activePersonChangeDisposesMessagesSetupAndOldRows() = identityChange(Change.PERSON)
    @Test fun selfPersonFallbackChangeDisposesMessagesSetupAndOldRows() = identityChange(Change.SELF)
    @Test fun lossOfManagementDisposesMessagesSetupAndOldRows() = identityChange(Change.MANAGE)
    @Test fun lossOfEditabilityDisposesSetupAndOldRows() = identityChange(Change.EDIT)

    @Test fun viewModelDeviceMessagesDoNotCrossAnAccountBoundaryWhenSetupReopens() {
        val vm = testViewModel(repository(api, Controls()))
        var currentSession by mutableStateOf(deviceSession())
        compose.renderScreen { IntegrationsScreen(vm, currentSession) }
        awaitLoaded()
        openSetup()
        compose.runOnIdle {
            vm.syncMessage = PRIVATE_HEALTH_MESSAGE
            vm.cgmMessage = PRIVATE_CGM_MESSAGE
            vm.screenTimeMessage = PRIVATE_SCREEN_TIME_MESSAGE
        }
        listOf(PRIVATE_HEALTH_MESSAGE, PRIVATE_CGM_MESSAGE, PRIVATE_SCREEN_TIME_MESSAGE).forEach {
            compose.waitUntil(5_000) {
                compose.onAllNodesWithText(it, substring = false, useUnmergedTree = true)
                    .fetchSemanticsNodes().isNotEmpty()
            }
        }

        hardCut(
            listOf(
                "Hide connection setup",
                PRIVATE_HEALTH_MESSAGE,
                PRIVATE_CGM_MESSAGE,
                PRIVATE_SCREEN_TIME_MESSAGE,
            ),
        ) {
            currentSession = currentSession.copy(me = currentSession.me.copy(id = "user-next"))
        }
        openSetup()
        listOf(PRIVATE_HEALTH_MESSAGE, PRIVATE_CGM_MESSAGE, PRIVATE_SCREEN_TIME_MESSAGE).forEach {
            compose.onAllNodesWithText(it, substring = false, useUnmergedTree = true)
                .assertCountEquals(0)
        }
    }

    @Test fun explicitSelectedPersonCannotMaskASelfMemberIdentityChange() {
        val vm = testViewModel(repository(api, Controls()))
        var currentSession by mutableStateOf(deviceSession())
        compose.renderScreen { IntegrationsScreen(vm, currentSession) }
        awaitLoaded()
        openSetup()
        compose.runOnIdle { vm.screenTimeMessage = PRIVATE_SCREEN_TIME_MESSAGE }
        compose.awaitText(PRIVATE_SCREEN_TIME_MESSAGE)

        hardCut(listOf("Hide connection setup", PRIVATE_SCREEN_TIME_MESSAGE)) {
            // ActivePerson deliberately remains mem-1. Self-scoped device setup must still reset.
            currentSession = currentSession.copy(selfMemberId = "mem-2")
        }
        compose.onNodeWithText("Connect apps and devices", substring = false).assertExists()
        openSetup()
        compose.onNodeWithText(PRIVATE_SCREEN_TIME_MESSAGE, substring = false).assertDoesNotExist()
    }

    @Test fun lateNonCancellableDeviceJobCannotRepublishAfterAccountBoundary() {
        val oldSession = deviceSession()
        val registration = gate(nonCancellable = true)
        val controls = Controls(healthRegistration = registration)
        // Force syncHealth through registration, where the controlled late failure lives.
        api.on("families/$FAMILY_ID/health-sources", "[]")
        val repo = repository(api, controls)
        runBlocking { repo.tokens.clear() }
        assertEquals(null, runBlocking { repo.tokens.healthSourceId() })
        val vm = testViewModel(repo)
        // The tokenless cold start ends in a session boundary, which would cancel the sync under test.
        compose.waitForSessionCondition(20_000) { vm.auth == AuthState.LoggedOut }
        val oldOwner = owner(vm, oldSession)
        compose.renderScreen {
            androidx.compose.material3.Text("owner harness · ${vm.syncing} · ${vm.syncMessage}")
        }

        compose.runOnIdle {
            vm.reconcileIntegrationsOwner(oldOwner)
            vm.syncHealth(oldSession, oldOwner)
        }
        val deadline = System.nanoTime() + 5_000_000_000L
        compose.waitUntil(6_000) {
            compose.waitForIdle()
            registration.entered.isCompleted || !vm.syncing || System.nanoTime() >= deadline
        }
        assertTrue(
            "Health registration gate was bypassed; syncing=${vm.syncing}, message=${vm.syncMessage}, requests=${api.requests}",
            registration.entered.isCompleted,
        )
        assertTrue(vm.syncing)

        compose.runOnIdle {
            vm.reconcileIntegrationsOwner(
                oldOwner.copy(accountId = "user-next"),
            )
        }
        assertEquals(false, vm.syncing)
        assertEquals(null, vm.syncMessage)

        registration.open()
        compose.waitUntil(5_000) { registration.exited.isCompleted }
        compose.waitForIdle()
        assertEquals("A late device failure must not republish into the next account", null, vm.syncMessage)
        assertEquals(false, vm.syncing)
    }

    @Test fun oauthCallbackFromPreviousAccountIsDiscardedAndCannotResurrect() =
        rejectedOauthBoundary(Change.ACCOUNT)

    @Test fun oauthCallbackFromPreviousFamilyIsDiscarded() =
        rejectedOauthBoundary(Change.FAMILY)

    @Test fun oauthCallbackAfterSelfMemberChangeIsDiscarded() =
        rejectedOauthBoundary(Change.SELF)

    @Test fun oauthCallbackAfterManagementLossIsDiscarded() =
        rejectedOauthBoundary(Change.MANAGE)

    private fun rejectedOauthBoundary(change: Change) {
        installOauthRoutes()
        if (change == Change.FAMILY) {
            install(api, family = NEXT_FAMILY, source = NEW_SOURCE, person = "Current person")
        }
        val vm = testViewModel(repository(api, Controls()))
        var currentSession by mutableStateOf(wearableSession())
        compose.renderScreen { IntegrationsScreen(vm, currentSession) }
        awaitLoaded()
        openSetup()
        compose.onNodeWithText("Reconnect Oura", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { PendingOAuth.provider == "oura" }
        assertOauthAuthorizeRequest()

        compose.runOnIdle {
            currentSession = when (change) {
                Change.ACCOUNT -> currentSession.copy(me = currentSession.me.copy(id = "user-next"))
                Change.FAMILY -> currentSession.copy(activeFamilyId = NEXT_FAMILY)
                Change.SELF -> currentSession.copy(selfMemberId = "mem-2")
                Change.MANAGE -> currentSession.copy(role = "member")
                else -> error("Unsupported OAuth boundary $change")
            }
        }
        compose.awaitText("Connect apps and devices")
        assertPendingOauthCleared()
        compose.runOnIdle { PendingOAuth.deliver("private-code", "signed-state") }
        compose.waitUntil(5_000) { PendingOAuth.code == null }
        assertEquals(0, api.requests.count { it == "POST $OAUTH_COMPLETE_PATH" })
        assertPendingOauthCleared()

        if (change == Change.ACCOUNT) {
            compose.runOnIdle {
                currentSession = currentSession.copy(me = currentSession.me.copy(id = "user-1"))
            }
            compose.waitForIdle()
            assertEquals(0, api.requests.count { it == "POST $OAUTH_COMPLETE_PATH" })
        }
    }

    @Test fun oauthRequestShapeAndSameOwnerCompletionRemainUnchanged() {
        installOauthRoutes()
        val vm = testViewModel(repository(api, Controls()))
        compose.renderScreen { IntegrationsScreen(vm, wearableSession()) }
        awaitLoaded()
        openSetup()
        compose.onNodeWithText("Reconnect Oura", substring = false).performScrollTo().performClick()
        compose.waitUntil(5_000) { PendingOAuth.provider == "oura" }
        assertOauthAuthorizeRequest()

        compose.runOnIdle { PendingOAuth.deliver("private-code", "signed-state") }
        compose.awaitText("Connected oura — pulled 271 reading(s).")
        assertEquals(1, api.requests.count { it == "POST $OAUTH_COMPLETE_PATH" })
        val request = api.requestBodies.single { it.first == "POST" && it.second == OAUTH_COMPLETE_PATH }
        val body = JsonParser.parseString(request.third).asJsonObject
        assertEquals("mem-1", body["member_id"].asString)
        assertEquals("private-code", body["code"].asString)
        assertEquals("signed-state", body["state"].asString)
        assertPendingOauthCleared()
    }

    private fun identityChange(change: Change) {
        if (change == Change.SELF) ActivePerson.memberId = null
        val controls = Controls()
        var vm by mutableStateOf(testViewModel(repository(api, controls)))
        var currentSession by mutableStateOf(session(if (change == Change.EDIT) "member" else "owner"))
        compose.renderScreen { IntegrationsScreen(vm, currentSession, onOpenImport = {}) }
        awaitLoaded()
        if (change != Change.EDIT) syncAndAwaitReceipt()
        openSetup()

        val nextSource = gate()
        val nextConnection = gate()
        val nextFamily = if (change == Change.FAMILY) "fam-next" else FAMILY_ID
        val nextMember = if (change == Change.PERSON || change == Change.SELF) "mem-2" else "mem-1"
        val nextApi = if (change == Change.REPOSITORY) newApi() else api
        install(nextApi, nextFamily, nextMember, NEW_SOURCE, "Current person")
        val nextControls = if (change == Change.REPOSITORY) Controls() else controls
        nextControls.source = nextSource
        nextControls.connection = nextConnection
        val nextVm = if (change == Change.REPOSITORY)
            testViewModel(repository(nextApi, nextControls)) else vm
        hardCut(listOf(OLD_SOURCE, OLD_CONNECTION, PRIVATE_ERROR, "Hide connection setup", SYNC_RECEIPT)) {
            when (change) {
                Change.REPOSITORY -> vm = nextVm
                Change.ACCOUNT -> currentSession = currentSession.copy(me = currentSession.me.copy(id = "user-next"))
                Change.FAMILY -> currentSession = currentSession.copy(activeFamilyId = nextFamily)
                Change.PERSON -> ActivePerson.memberId = nextMember
                Change.SELF -> currentSession = currentSession.copy(selfMemberId = nextMember)
                Change.MANAGE -> currentSession = currentSession.copy(role = "member")
                Change.EDIT -> currentSession = currentSession.copy(role = "viewer")
            }
        }
        await(nextSource, nextConnection)
        nextSource.open()
        nextConnection.open()
        compose.awaitText(NEW_SOURCE)
        compose.awaitText("Oura · Current person")
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SYNC_RECEIPT, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Hide connection setup", substring = false).assertDoesNotExist()
        if (change == Change.MANAGE || change == Change.EDIT) {
            compose.onNodeWithText("Remove", substring = false).assertDoesNotExist()
            compose.onNodeWithText("Sync now", substring = false).assertDoesNotExist()
        }
        assertTrue(nextApi.requestUrls.any { it.contains("/health-sources?member_id=$nextMember") })
    }

    @Test fun lateOldPersonSyncCannotRestoreItsMessageOrReloadTheNewPerson() {
        val oldSync = gate(nonCancellable = true)
        val controls = Controls(sync = oldSync)
        val vm = testViewModel(repository(api, controls))
        compose.renderScreen { IntegrationsScreen(vm, session()) }
        awaitLoaded()
        compose.onNodeWithText("Sync now", substring = false).performScrollTo().performClick()
        await(oldSync)
        compose.awaitText("Syncing Oura…")
        install(api, member = "mem-2", source = NEW_SOURCE, person = "Current person")
        hardCut(listOf(OLD_SOURCE, OLD_CONNECTION, "Syncing Oura…")) {
            ActivePerson.memberId = "mem-2"
        }
        compose.awaitText(NEW_SOURCE)
        compose.awaitText("Oura · Current person")
        val readsBeforeCompletion = api.requests.count { it.startsWith("GET ") }
        oldSync.open()
        compose.waitUntil(5_000) { oldSync.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(SYNC_RECEIPT, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Syncing Oura…", substring = false).assertDoesNotExist()
        compose.onNodeWithText(NEW_SOURCE, substring = false).assertExists()
        assertEquals(readsBeforeCompletion, api.requests.count { it.startsWith("GET ") })
        assertEquals(1, api.requests.count { it == "POST families/$FAMILY_ID/integrations/wear-1/sync" })
    }

    @Test fun mountedRemoteRemove403HardCutsWholeOwnerAndRetriesCleanly() {
        val remove = gate()
        val controls = Controls(remove = remove)
        val vm = testViewModel(repository(api, controls))
        api.onMethod(REMOTE_REMOVE_PATH, "DELETE", "{}", statusCode = 403)
        compose.renderScreen { IntegrationsScreen(vm, session()) }
        awaitLoaded()
        syncAndAwaitReceipt()
        openSetup()

        compose.onNodeWithText("Remove", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Remove connection", substring = false).performClick()
        await(remove)
        hardCut(
            listOf(OLD_SOURCE, OLD_CONNECTION, PRIVATE_ERROR, SYNC_RECEIPT, "Hide connection setup"),
        ) { remove.open() }
        compose.awaitText("Integration access was rejected")
        assertNoSkeletons()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        val deletes = api.requestBodies.filter {
            it.first == "DELETE" && it.second == REMOTE_REMOVE_PATH
        }
        assertEquals("Remove must issue one exact DELETE", 1, deletes.size)
        assertEquals("A Retrofit DELETE without @Body must send an empty body", "", deletes.single().third)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLoaded()
        assertNoSkeletons()
        compose.onNodeWithText("Connect apps and devices", substring = false).assertExists()
        compose.onNodeWithText(SYNC_RECEIPT, substring = false).assertDoesNotExist()
        compose.onNodeWithText("Sync now", substring = false).assertIsEnabled()
        compose.onNodeWithText("Remove", substring = false).assertIsEnabled()
        assertEquals("Retrying the owner read must not replay Remove", 1,
            api.requests.count { it == "DELETE $REMOTE_REMOVE_PATH" })
    }

    @Test fun mountedRemoteSyncWrapped401HardCutsTheSameWholeOwner() {
        val controls = Controls()
        val vm = testViewModel(repository(api, controls))
        compose.renderScreen { IntegrationsScreen(vm, session()) }
        awaitLoaded()
        syncAndAwaitReceipt()

        val sync = gate()
        controls.sync = sync
        controls.syncError = IOException(
            "Wrapped authorization rejection",
            HttpException(Response.error<String>(401, "{}".toResponseBody())),
        )
        val syncsBefore = api.requestBodies.count {
            it.first == "POST" && it.second == REMOTE_SYNC_PATH
        }
        compose.onNodeWithText("Sync now", substring = false).performScrollTo().performClick()
        await(sync)
        compose.awaitText("Syncing Oura…")
        openSetup()

        hardCut(
            listOf(
                OLD_SOURCE,
                OLD_CONNECTION,
                PRIVATE_ERROR,
                SYNC_RECEIPT,
                "Syncing Oura…",
                "Hide connection setup",
            ),
        ) { sync.open() }
        compose.awaitText("Integration access was rejected")
        assertNoSkeletons()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        val syncs = api.requestBodies.filter {
            it.first == "POST" && it.second == REMOTE_SYNC_PATH
        }
        assertEquals("Sync must issue one exact POST", syncsBefore + 1, syncs.size)
        assertEquals("A Retrofit POST without @Body must send an empty body", "", syncs.last().third)

        compose.onNodeWithText("Try again", substring = false).performClick()
        awaitLoaded()
        assertNoSkeletons()
        compose.onNodeWithText("Connect apps and devices", substring = false).assertExists()
        compose.onNodeWithText(SYNC_RECEIPT, substring = false).assertDoesNotExist()
        assertEquals(
            "Retrying the owner read must not replay Sync",
            syncsBefore + 1,
            api.requests.count { it == "POST $REMOTE_SYNC_PATH" },
        )
    }

    @Test fun healthConnectWrapped401ReportsOwnedDeviceAuthorizationFailure() {
        val registration = gate()
        val wrapped = IOException(
            "Wrapped authorization rejection",
            HttpException(Response.error<String>(401, "{}".toResponseBody())),
        )
        val controls = Controls(
            healthRegistration = registration,
            healthRegistrationError = wrapped,
        )
        api.on("families/$FAMILY_ID/health-sources", "[]")
        val repo = repository(api, controls)
        runBlocking { repo.tokens.clear() }
        val vm = testViewModel(repo)
        // The tokenless cold start ends in a session boundary, which would clear the sync under test.
        compose.waitForSessionCondition(20_000) { vm.auth == AuthState.LoggedOut }
        val actionOwner = owner(vm, session())
        val rejection = CompletableDeferred<Throwable>()
        compose.renderScreen {
            androidx.compose.material3.Text("device owner harness · ${vm.syncing}")
        }
        compose.runOnIdle {
            vm.reconcileIntegrationsOwner(actionOwner)
            vm.syncHealth(session(), actionOwner) { rejection.complete(it) }
        }
        val enteredDeadline = System.nanoTime() + 5_000_000_000L
        compose.waitUntil(6_000) {
            compose.waitForIdle()
            registration.entered.isCompleted || !vm.syncing || System.nanoTime() >= enteredDeadline
        }
        assertTrue(
            "Health registration gate was bypassed; syncing=${vm.syncing}, message=${vm.syncMessage}, requests=${api.requests}",
            registration.entered.isCompleted,
        )
        assertTrue(vm.syncing)

        registration.open()
        val rejectedDeadline = System.nanoTime() + 5_000_000_000L
        compose.waitUntil(6_000) {
            compose.waitForIdle()
            (registration.exited.isCompleted && rejection.isCompleted && !vm.syncing) ||
                System.nanoTime() >= rejectedDeadline
        }
        assertTrue("Owned authorization rejection callback was not delivered", rejection.isCompleted)
        assertTrue(
            com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(runBlocking { rejection.await() }),
        )
        assertEquals(null, vm.syncMessage)
        assertOnlyReads()
    }

    /**
     * Health Connect honesty. A sync can store no new reading and still have
     * lost something: here the one night it found failed to upload (a proxy's 503 while the server
     * restarts). The receipt was keyed on the accepted count alone, so a sleep-only user whose every
     * night failed was told "Up to date", or on a first sync that no app had written to Health
     * Connect, and the automatic sync on resume said nothing at all. `healthSyncFigure` names what
     * did not upload, so it is the receipt whenever there is anything to name.
     */
    @Test fun aSyncThatLostANightNeverReadsAsNothingToSync() {
        val receipts = listOf(false to false, true to false, true to true).associate { (cursor, auto) ->
            "${if (auto) "automatic" else "manual"} ${if (cursor) "incremental" else "first"} sync" to
                healthSyncReceipt(cursor = cursor, auto = auto, night = true, weighed = false)
        }
        val dishonest = receipts.filterValues { message ->
            message == null || message.contains("Up to date") || message.contains("no data yet") ||
                !message.contains("1 sleep session did not upload")
        }
        assertTrue(
            "a sync with a failed night must name it, never report nothing to sync: $dishonest",
            dishonest.isEmpty(),
        )
    }

    /** The same lie from the other side: every reading was sent and the server skipped them all
     *  (`/measurements/batch` skips per row and still answers 200). "Health Connect has no data yet"
     *  sends the user to fix a sharing setting that is already on. */
    @Test fun aSyncWhoseReadingsWereAllSkippedSaysSo() {
        val message = healthSyncReceipt(cursor = false, auto = false, night = false, weighed = true)
        assertEquals("Synced 0 of 1 reading from Health Connect.", message)
    }

    /**
     * "Re-import" whose wipe failed (a proxy's 503). The wipe used to be best effort, so the first
     * sync after it re-sent every reading with overwrite=false over rows never deleted, and the
     * receipt still said "Re-imported …, de-duplicated." Now nothing is sent and the user is told.
     */
    @Test fun aReImportWhoseDeleteFailedSaysSoAndSendsNothing() {
        val repo = newApi().repository()
        val uploads = java.util.concurrent.atomic.AtomicInteger()
        val vm = testViewModel(repo)
        awaitSignedOut(vm)
        runBlocking {
            repo.tokens.setHealthSourceId("src-1")
            repo.tokens.setHealthFirstSyncStarted(false)
            repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
        }
        val deletes = java.util.concurrent.atomic.AtomicInteger()
        try {
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun deleteMeasurementsBySource(
                    familyId: String, memberId: String, source: String, sourceId: String?,
                ) {
                    deletes.incrementAndGet()
                    throw HttpException(Response.error<Any>(503, "<html>Bad gateway</html>".toResponseBody("text/html".toMediaType())))
                }
                override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                    uploads.incrementAndGet()
                    return emptyList()
                }
                override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?): MeasurementBatchOut =
                    MeasurementBatchOut(batch(familyId, body), 0)
            })
            useHealthConnect(repo, night = false, weighed = true)
            compose.runOnIdle { vm.resyncHealth(session()) }
            compose.waitUntil(10_000) { idleMainLooper(); deletes.get() > 0 && !vm.syncing }
            assertEquals("Re-import failed.", vm.syncMessage)
            assertEquals("no reading may be re-sent over rows that were never deleted", 0, uploads.get())
        } finally {
            runBlocking { repo.tokens.clearLastSync(); repo.tokens.clear() }
        }
    }

    @Test fun aSignOutDuringASyncLeavesNoSpinnerOrMessage() {
        val repo = newApi().onMethod("auth/logout", "POST", "{}").repository()
        val vm = testViewModel(repo)
        awaitSignedOut(vm)
        val asked = java.util.concurrent.CountDownLatch(1)
        val answer = java.util.concurrent.CountDownLatch(1)
        runBlocking {
            repo.tokens.setHealthSourceId("src-1")
            repo.tokens.clearLastSync()
        }
        try {
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?): MeasurementBatchOut {
                    asked.countDown()
                    answer.await(10, java.util.concurrent.TimeUnit.SECONDS)
                    return MeasurementBatchOut(emptyList(), 0)
                }
            })
            useHealthConnect(repo, night = false, weighed = true)
            compose.runOnIdle { vm.syncHealth(session()) }
            compose.waitUntil(10_000) { idleMainLooper(); asked.count == 0L }
            assertTrue(vm.syncing)
            compose.runOnIdle { vm.logout() }
            compose.waitUntil(10_000) { idleMainLooper(); !vm.syncing }
            answer.countDown()
            compose.waitUntil(10_000) { idleMainLooper(); vm.auth == AuthState.LoggedOut }
            repeat(20) { Thread.sleep(25); idleMainLooper() }
            assertNull("the ended sync left a message for the next person", vm.syncMessage)
            assertEquals(false, vm.syncing)
            assertNull(runBlocking { repo.tokens.lastSync() })
        } finally {
            answer.countDown()
            runBlocking { repo.tokens.clearLastSync(); repo.tokens.clear() }
        }
    }

    /**
     * Run ONE Health Connect sync — the Integrations "Sync now" ([MainViewModel.syncHealth]) or the
     * resume sync ([MainViewModel.autoSyncHealth]) — over the real repository, and return the
     * receipt it published. Health Connect is a [HealthConnectClient] proxy behind the real
     * [HealthConnectManager] (the `HealthSyncCursorTest` seam), holding one night and/or one weight;
     * the server skips every reading and answers a night with a proxy's HTML 503.
     */
    private fun healthSyncReceipt(cursor: Boolean, auto: Boolean, night: Boolean, weighed: Boolean): String? {
        val repo = newApi().repository()
        val uploads = java.util.concurrent.atomic.AtomicInteger()
        // Settle the view model FIRST: with no session its restore() clears the whole token store,
        // Health Connect cursor and source id included, and would race the values set below.
        val vm = testViewModel(repo)
        awaitSignedOut(vm)
        runBlocking {
            repo.tokens.setHealthSourceId("src-1")
            repo.tokens.setHealthFirstSyncStarted(false)
            if (cursor) repo.tokens.setLastSync(Instant.now().minus(Duration.ofDays(1)).toString())
            else repo.tokens.clearLastSync()
            repo.tokens.setBgWifiOnly(false)
            repo.tokens.setBgJobHealth(true)
        }
        try {
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun batch(familyId: String, body: MeasurementBatch, backgroundWrite: String?): List<MeasurementOut> {
                    uploads.incrementAndGet()
                    return emptyList()
                }
                override suspend fun batchDevice(familyId: String, body: MeasurementBatch, backgroundWrite: String?): MeasurementBatchOut =
                    MeasurementBatchOut(batch(familyId, body), 0)
                override suspend fun sleepEntries(
                    familyId: String, memberId: String?, start: String?, end: String?, limit: Int?,
                ): List<SleepEntryOut> = emptyList()
                override suspend fun createSleep(familyId: String, idempotencyKey: String?, body: SleepEntryCreate): com.dossiermd.data.CreateReceipt {
                    uploads.incrementAndGet()
                    throw HttpException(Response.error<Any>(503, "<html>Bad gateway</html>".toResponseBody("text/html".toMediaType())))
                }
            })
            useHealthConnect(repo, night = night, weighed = weighed)
            compose.runOnIdle { if (auto) vm.autoSyncHealth(session()) else vm.syncHealth(session()) }
            try {
                compose.waitUntil(10_000) { idleMainLooper(); uploads.get() > 0 && !vm.syncing }
            } catch (error: ComposeTimeoutException) {
                throw AssertionError("the sync never finished: uploads=$uploads, syncing=${vm.syncing}, message=${vm.syncMessage}", error)
            }
            return vm.syncMessage
        } finally {
            runBlocking { repo.tokens.clearLastSync(); repo.tokens.clear() }
        }
    }

    /** The end of the cold start with no session. It once never came in a full run, so say what it was
     *  waiting for. */
    private fun awaitSignedOut(vm: MainViewModel) {
        try {
            compose.waitUntil(20_000) { idleMainLooper(); vm.auth == AuthState.LoggedOut }
        } catch (error: ComposeTimeoutException) {
            val cleared = vm.repo.tokens.reminderPublication.currentRetirement?.isFinished
            throw AssertionError("the cold start never ended: auth=${vm.auth}, restoreError=${vm.restoreError}, remindersCleared=$cleared", error)
        }
    }

    /**
     * Run the view model's pending Main work — never `compose.waitForIdle()` here. These tests set
     * no content, and with no compose root `waitForIdle` parks the main thread for two seconds in
     * `waitForComposeRoots` without turning the looper. Every Main hop of `restore()` (a DataStore
     * read that suspends, the sign-out clear's return from IO) then waited out those two seconds,
     * so the settle took 4-6 s against a 5 s wait and went red in the whole-module run, where one
     * more hop or a busier machine tipped it over. Measured, not guessed: the same restore settles
     * in milliseconds once the looper is pumped.
     */
    private fun idleMainLooper() = org.robolectric.shadows.ShadowLooper.idleMainLooper()

    private fun useHealthConnect(repo: DossierMDRepository, night: Boolean, weighed: Boolean) {
        val nightEnd = Instant.now().minus(Duration.ofHours(12))
        val grants = Proxy.newProxyInstance(
            PermissionController::class.java.classLoader, arrayOf(PermissionController::class.java),
        ) { _, method, _ ->
            when (method.name) {
                "getGrantedPermissions" -> repo.health.permissions
                "toString" -> "FakeGrants"
                "hashCode" -> 0
                "equals" -> false
                else -> throw UnsupportedOperationException(method.name)
            }
        } as PermissionController
        val handler = InvocationHandler { _, method, args ->
            when (method.name) {
                "getPermissionController" -> grants
                "readRecords" -> {
                    val records: List<Record> = when ((args!![0] as ReadRecordsRequest<*>).recordType) {
                        SleepSessionRecord::class -> if (!night) emptyList() else listOf(
                            SleepSessionRecord(nightEnd.minus(Duration.ofHours(8)), null, nightEnd, null, Metadata.manualEntry()),
                        )
                        WeightRecord::class -> if (!weighed) emptyList() else listOf(
                            WeightRecord(nightEnd, null, Mass.kilograms(70.0), Metadata.manualEntry()),
                        )
                        else -> emptyList()
                    }
                    // Kotlin-internal constructor; public in the bytecode.
                    ReadRecordsResponse::class.java.getConstructor(List::class.java, String::class.java)
                        .newInstance(records, null)
                }
                "toString" -> "FakeHealthConnect"
                "hashCode" -> 0
                "equals" -> false
                // Aggregates (daily totals): every caller already treats a failure as "no figure".
                else -> throw UnsupportedOperationException(method.name)
            }
        }
        val client = Proxy.newProxyInstance(
            HealthConnectClient::class.java.classLoader, arrayOf(HealthConnectClient::class.java), handler,
        ) as HealthConnectClient
        HealthConnectManager::class.java.getDeclaredField("client\$delegate")
            .apply { isAccessible = true }
            .set(repo.health, lazyOf(client))
    }

    @Test fun source401HardCutsBothSlicesAndSetupWithoutAFade() = rejection(source = true, status = 401, wrapped = false)
    @Test fun sourceWrapped403HardCutsBothSlicesAndSetupWithoutAFade() = rejection(source = true, status = 403, wrapped = true)
    @Test fun connection403HardCutsBothSlicesAndSetupWithoutAFade() = rejection(source = false, status = 403, wrapped = false)
    @Test fun connectionWrapped401HardCutsBothSlicesAndSetupWithoutAFade() = rejection(source = false, status = 401, wrapped = true)

    private fun rejection(source: Boolean, status: Int, wrapped: Boolean) {
        val controls = Controls()
        val vm = testViewModel(repository(api, controls))
        compose.renderScreen { IntegrationsScreen(vm, session()) }
        awaitLoaded()
        syncAndAwaitReceipt()
        openSetup()
        awaitPullReady()
        val rejected = gate()
        val other = gate(nonCancellable = true)
        val http = HttpException(Response.error<String>(status, "{}".toResponseBody()))
        val error = if (wrapped) IOException("Wrapped authorization rejection", http) else http
        controls.source = if (source) rejected else other
        controls.connection = if (source) other else rejected
        if (source) controls.sourceError = error else controls.connectionError = error
        pullDown()
        await(rejected, other)
        hardCut(listOf(OLD_SOURCE, OLD_CONNECTION, PRIVATE_ERROR, SYNC_RECEIPT, "Hide connection setup")) {
            rejected.open()
        }
        assertNoSkeletons()
        compose.onAllNodesWithText("Try again", substring = false).assertCountEquals(1)
        other.open()
        compose.waitUntil(5_000) { other.exited.isCompleted }
        compose.waitForIdle()
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertDoesNotExist()
        compose.onNodeWithText(OLD_CONNECTION, substring = false).assertDoesNotExist()
        compose.onNodeWithText(SYNC_RECEIPT, substring = false).assertDoesNotExist()
    }

    @Test fun retainedRefreshKeepsBothRowsWithoutReenteringEitherSkeleton() {
        val controls = Controls()
        val vm = testViewModel(repository(api, controls))
        compose.renderScreen { IntegrationsScreen(vm, session()) }
        awaitLoaded()
        assertNoSkeletons()
        val source = gate()
        val connection = gate()
        controls.source = source
        controls.connection = connection
        pullDown()
        await(source, connection)
        assertNoSkeletons()
        compose.onNodeWithText(OLD_SOURCE, substring = false).assertExists()
        compose.onNodeWithText(OLD_CONNECTION, substring = false).assertExists()
        source.open()
        connection.open()
        compose.waitUntil(5_000) { source.exited.isCompleted && connection.exited.isCompleted }
        compose.waitForIdle()
        assertNoSkeletons()
        assertReadCount(api, FAMILY_ID, 2)
        assertOnlyReads()
    }

    private fun assertShape(slice: String, manager: Boolean) {
        compose.onAllNodesWithContentDescription(description(slice)).assertCountEquals(1)
        compose.onAllNodesWithTag("$slice-loading-card", useUnmergedTree = true).assertCountEquals(1)
        val row = compose.onNodeWithTag("$slice-loading-row", useUnmergedTree = true)
        row.assertExists()
        val cardBounds = compose.onNodeWithTag("$slice-loading-card", useUnmergedTree = true)
            .getUnclippedBoundsInRoot()
        val rowBounds = row.getUnclippedBoundsInRoot()
        // Paragraphs wrap with font scale; count rows instead of imposing a compact-card ceiling.
        compose.onAllNodesWithTag("$slice-loading-row", useUnmergedTree = true).assertCountEquals(1)
        assertTrue("The real row needs a 44dp slot", (rowBounds.bottom - rowBounds.top).value >= 44f)
        assertTrue(rowBounds.top >= cardBounds.top && rowBounds.bottom <= cardBounds.bottom)
        compose.onAllNodes(hasClickAction() and hasAnyAncestor(hasTestTag("$slice-loading-body")),
            useUnmergedTree = true).assertCountEquals(0)
        val actions = compose.onNodeWithTag("$slice-loading-actions", useUnmergedTree = true)
        if (manager) {
            val bounds = actions.getUnclippedBoundsInRoot()
            assertTrue("Manager actions belong below connection metadata", bounds.top >= rowBounds.bottom)
            assertTrue((bounds.bottom - bounds.top).value >= 44f && bounds.bottom <= cardBounds.bottom)
        } else actions.assertDoesNotExist()
    }

    private fun hardCut(oldText: List<String>, change: () -> Unit) {
        compose.mainClock.autoAdvance = false
        try {
            compose.runOnIdle(change)
            val started = compose.mainClock.currentTime
            compose.mainClock.advanceTimeUntil(timeoutMillis = 119) {
                oldText.all { text -> compose.onAllNodesWithText(text, substring = false,
                    useUnmergedTree = true).fetchSemanticsNodes().isEmpty() }
            }
            assertTrue("Protected state must disappear before a 120ms outgoing fade",
                compose.mainClock.currentTime - started < 120)
            oldText.forEach { compose.onNodeWithText(it, substring = false).assertDoesNotExist() }
        } finally {
            compose.mainClock.autoAdvance = true
        }
    }

    private fun syncAndAwaitReceipt() {
        val syncsBefore = api.requestBodies.count {
            it.first == "POST" && it.second == REMOTE_SYNC_PATH
        }
        compose.onNodeWithText("Sync now", substring = false).performScrollTo().performClick()
        compose.awaitText(SYNC_RECEIPT)
        val syncs = api.requestBodies.filter {
            it.first == "POST" && it.second == REMOTE_SYNC_PATH
        }
        assertEquals("Sync must issue one exact POST", syncsBefore + 1, syncs.size)
        assertEquals("A Retrofit POST without @Body must send an empty body", "", syncs.last().third)
        compose.waitUntil(5_000) {
            api.requests.count { it == "GET families/$FAMILY_ID/health-sources" } >= 2 &&
                api.requests.count { it == "GET families/$FAMILY_ID/integrations" } >= 2
        }
        awaitPullReady()
    }

    private fun openSetup() {
        compose.onNodeWithText("Connect apps and devices", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Hide connection setup", substring = false).assertExists()
    }

    private fun pullDown() {
        awaitPullReady()
        compose.onNodeWithText("Manage in Health Connect", substring = false).performScrollTo()
        compose.onNodeWithTag(PULL_REFRESH_TAG).performTouchInput {
            swipe(percentOffset(.5f, .28f), percentOffset(.5f, .86f), durationMillis = 700)
        }
        compose.waitForIdle()
    }

    private fun awaitPullReady() {
        // Request receipt is not response completion: wait for both retained slice owners to
        // leave refreshing before arming another read or sending a gesture the UI would ignore.
        compose.waitUntil(5_000) {
            compose.onAllNodes(hasTestTag(PULL_REFRESH_TAG) and hasStateDescription("Pull to refresh"))
                .fetchSemanticsNodes().size == 1
        }
    }

    private fun awaitLoaded() {
        compose.awaitText(OLD_SOURCE)
        compose.awaitText(OLD_CONNECTION)
        compose.awaitText(PRIVATE_ERROR)
    }

    private fun assertNoSkeletons() {
        listOf(SOURCE, CONNECTION).forEach {
            compose.onNodeWithContentDescription(description(it)).assertDoesNotExist()
            body(it).assertDoesNotExist()
        }
    }

    private fun frame(slice: String) = compose.onNodeWithTag("$slice-frame", useUnmergedTree = true)
    private fun body(slice: String) = compose.onNodeWithTag("$slice-loading-body", useUnmergedTree = true)
    private fun description(slice: String) = if (slice == SOURCE) "Loading registered sources" else "Loading connections"
    private fun await(vararg waiting: Gate) = compose.waitUntil(5_000) { waiting.all { it.entered.isCompleted } }
    private fun gate(nonCancellable: Boolean = false) = Gate(nonCancellable).also { gates += it }
    private fun newApi() = FakeApi().strict().also { apis += it }

    private fun assertReadCount(api: FakeApi, family: String, count: Int) {
        listOf("health-sources", "integrations").forEach { endpoint ->
            assertEquals(count, api.requests.count { it == "GET families/$family/$endpoint" })
        }
    }

    private fun assertOnlyReads() {
        apis.forEach { assertTrue("Selection/loading must not write: ${it.requests}", it.requests.all { request -> request.startsWith("GET ") }) }
    }

    private fun session(role: String = "owner") = testSession(
        role = role,
        // Positive local surfaces need explicit policy: absent flags fail closed.
        featureFlags = TEST_FEATURE_FLAGS + mapOf(
            "integration_health_connect" to true,
            "integration_samsung_health" to true,
            "integration_file_import" to true,
        ) + listOf("libreview", "withings", "oura", "fitbit", "dexcom", "strava")
            .associate { "integration_$it" to false },
    )

    private fun owner(vm: MainViewModel, session: com.dossiermd.data.Session) = IntegrationsUiOwner(
        repository = vm.repo,
        accountId = session.me.id,
        familyId = session.activeFamilyId,
        activeMemberId = ActivePerson.memberId ?: session.selfMemberId,
        selfMemberId = session.selfMemberId,
        manageable = canManage(session),
        editable = canEdit(session),
    )

    private fun deviceSession() = session().copy(
        featureFlags = session().featureFlags + ("integration_libreview" to true),
    )

    private fun wearableSession() = session().copy(
        featureFlags = session().featureFlags + ("integration_oura" to true),
    )

    private fun installOauthRoutes() {
        api.onQuery(
            OAUTH_AUTHORIZE_PATH,
            mapOf("member_id" to "mem-1", "native" to "true"),
            """{"provider":"oura","authorize_url":"https://oura.example.test/authorize"}""",
        ).onMethod(OAUTH_COMPLETE_PATH, "POST", OAUTH_CONNECTION)
    }

    private fun assertOauthAuthorizeRequest() {
        assertEquals(1, api.requests.count { it == "GET $OAUTH_AUTHORIZE_PATH" })
        val url = api.requestUrls.single { it.contains(OAUTH_AUTHORIZE_PATH) }
        assertTrue(url.contains("member_id=mem-1"))
        assertTrue(url.contains("native=true"))
    }

    private fun assertPendingOauthCleared() {
        assertEquals(null, PendingOAuth.code)
        assertEquals(null, PendingOAuth.state)
        assertEquals(null, PendingOAuth.familyId)
        assertEquals(null, PendingOAuth.provider)
        assertEquals(null, PendingOAuth.memberId)
    }

    private fun install(api: FakeApi, family: String = FAMILY_ID, member: String = "mem-1",
        source: String = OLD_SOURCE, person: String = "Previous person") {
        val connection = """{"id":"wear-1","provider":"oura","member_id":"$member","member_name":"$person","status":"active","region":null,"last_synced_at":null,"last_error":"$PRIVATE_ERROR","reading_count":271}"""
        api.on("families/$family/members", """[{"id":"mem-1","display_name":"Previous person","is_self":true},{"id":"mem-2","display_name":"Current person","is_self":false}]""")
            .on("families/$family/health-sources", """[{"id":"source-1","member_id":"$member","kind":"google_health","label":"$source","external_id":null,"last_synced_at":null,"reading_count":42}]""")
            .on("families/$family/integrations", "[$connection]")
            .onMethod("families/$family/integrations/wear-1/sync", "POST", connection)
    }

    private fun repository(api: FakeApi, controls: Controls): DossierMDRepository {
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun healthSources(familyId: String, memberId: String?): List<HealthSourceOut> {
                val gate = controls.source
                val error = controls.sourceError
                val rows = raw.healthSources(familyId, memberId)
                gate?.hold()
                if (error != null) throw error
                return rows
            }
            override suspend fun integrations(familyId: String): List<IntegrationOut> {
                val gate = controls.connection
                val error = controls.connectionError
                val rows = raw.integrations(familyId)
                gate?.hold()
                if (error != null) throw error
                return rows
            }
            override suspend fun syncIntegration(familyId: String, integrationId: String): IntegrationOut {
                val gate = controls.sync
                val row = raw.syncIntegration(familyId, integrationId)
                gate?.hold()
                controls.syncError?.let { throw it }
                return row
            }
            override suspend fun deleteIntegration(familyId: String, integrationId: String) {
                val result = runCatching { raw.deleteIntegration(familyId, integrationId) }
                controls.remove?.hold()
                result.getOrThrow()
            }
            override suspend fun registerHealthSource(
                familyId: String,
                body: HealthSourceCreate,
            ): HealthSourceOut {
                val gate = controls.healthRegistration
                    ?: return raw.registerHealthSource(familyId, body)
                gate.hold()
                throw controls.healthRegistrationError ?: IOException("late private device failure")
            }
        })
        return repo
    }

    private class Controls(
        @Volatile var source: Gate? = null,
        @Volatile var connection: Gate? = null,
        @Volatile var sync: Gate? = null,
        @Volatile var healthRegistration: Gate? = null,
        @Volatile var remove: Gate? = null,
        @Volatile var syncError: Throwable? = null,
        @Volatile var healthRegistrationError: Throwable? = null,
    ) {
        @Volatile var sourceError: Throwable? = null
        @Volatile var connectionError: Throwable? = null
    }

    private class Gate(private val nonCancellable: Boolean) {
        val entered = CompletableDeferred<Unit>()
        val exited = CompletableDeferred<Unit>()
        private val release = CompletableDeferred<Unit>()
        suspend fun hold() {
            entered.complete(Unit)
            try {
                if (nonCancellable) withContext(NonCancellable) { release.await() }
                else release.await()
            } finally { exited.complete(Unit) }
        }
        fun open() { release.complete(Unit) }
    }

    private enum class Change { REPOSITORY, ACCOUNT, FAMILY, PERSON, SELF, MANAGE, EDIT }

    @Test fun beta_is_on_the_offer_and_the_connected_error_row() {
        val connection = """[{"id":"wear-1","provider":"oura","member_id":"mem-1","member_name":"Previous person","status":"error","reading_count":271,"beta":true}]"""
        api.on("families/$FAMILY_ID/integrations", connection)
        val vm = testViewModel(repository(api, Controls()))
        compose.renderScreen { IntegrationsScreen(vm, wearableSession()) }
        compose.awaitText("Oura · Previous person")
        compose.onAllNodesWithText("Beta", substring = false).assertCountEquals(1)
        openSetup()
        compose.onAllNodesWithText("Beta", substring = false).assertCountEquals(2)
        compose.onNodeWithText(betaNote("Oura"), substring = false).assertExists()
        assertOnlyReads()
    }

    @Test fun validated_row_has_no_beta_and_viewer_beta_stays_readable() {
        val connection = """[{"id":"wear-1","provider":"libreview","member_id":"mem-1","member_name":"Previous person","status":"active","reading_count":271,"beta":false}]"""
        api.on("families/$FAMILY_ID/integrations", connection)
        val vm = testViewModel(repository(api, Controls()))
        var displayed by mutableStateOf(session(role = "viewer"))
        compose.renderScreen { IntegrationsScreen(vm, displayed) }
        compose.awaitText("Libreview · Previous person")
        compose.onAllNodesWithText("Beta", substring = false).assertCountEquals(0)
        api.on("families/$FAMILY_ID/integrations", connection.replace(
            "\"beta\":false", "\"beta\":true",
        ).replace("libreview", "polar"))
        compose.runOnIdle { displayed = displayed.copy(me = displayed.me.copy(id = "beta-viewer")) }
        compose.awaitText("Polar · Previous person")
        compose.onAllNodesWithText("Beta", substring = false).assertCountEquals(1)
        compose.onNodeWithText("Sync now", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Remove", substring = false).assertDoesNotExist()
        assertOnlyReads()
    }

    private companion object {
        const val PULL_REFRESH_TAG = "dossier-pull-to-refresh"
        const val SOURCE = "integrations-source"
        const val CONNECTION = "integrations-connection"
        const val OLD_SOURCE = "Previous private phone source"
        const val NEW_SOURCE = "Current private phone source"
        const val OLD_CONNECTION = "Oura · Previous person"
        const val PRIVATE_ERROR = "Previous private connector diagnostic"
        const val SYNC_RECEIPT = "Synced — 271 readings."
        const val PRIVATE_HEALTH_MESSAGE = "Previous account Health Connect receipt"
        const val PRIVATE_CGM_MESSAGE = "Previous account glucose receipt"
        const val PRIVATE_SCREEN_TIME_MESSAGE = "Previous account screen-time receipt"
        const val NEXT_FAMILY = "fam-next"
        const val REMOTE_SYNC_PATH = "families/$FAMILY_ID/integrations/wear-1/sync"
        const val REMOTE_REMOVE_PATH = "families/$FAMILY_ID/integrations/wear-1"
        const val OAUTH_AUTHORIZE_PATH = "families/$FAMILY_ID/integrations/oauth/oura/authorize"
        const val OAUTH_COMPLETE_PATH = "families/$FAMILY_ID/integrations/oauth/oura/complete"
        const val OAUTH_CONNECTION =
            """{"id":"oauth-1","provider":"oura","member_id":"mem-1","member_name":"Previous person","status":"active","region":null,"last_synced_at":null,"last_error":null,"reading_count":271}"""
    }
}
