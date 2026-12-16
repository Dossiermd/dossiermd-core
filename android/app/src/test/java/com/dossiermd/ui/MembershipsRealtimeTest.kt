package com.dossiermd.ui

import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.runtime.SideEffect
import androidx.compose.ui.test.*
import com.dossiermd.data.ApiService
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.RealtimeClient
import com.dossiermd.data.TokenPair
import com.dossiermd.data.UsageOut
import com.dossiermd.data.UnitDto
import com.google.gson.Gson
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.runBlocking
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowLooper

// Twins: iOS RealtimeClientTests + OfflineRecoveryTests.
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class MembershipsRealtimeTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    @Test fun everyResyncResourceUsesTheProductionMappingWithoutRefreshingPeople() {
        val expected = mapOf(
            "notifications" to setOf(RealtimeEffect.NOTIFICATIONS),
            "supplements" to setOf(RealtimeEffect.SUPPLEMENTS, RealtimeEffect.RECORD_EXPLANATIONS, RealtimeEffect.HUBS_DATA),
            "support" to setOf(RealtimeEffect.SUPPORT),
            "exports" to setOf(RealtimeEffect.EXPORTS),
            "import-runs" to setOf(RealtimeEffect.IMPORTS),
            "devices" to setOf(RealtimeEffect.DEVICES, RealtimeEffect.SESSION),
            "profile" to setOf(RealtimeEffect.SESSION),
            "measurements" to setOf(RealtimeEffect.MEASUREMENTS, RealtimeEffect.HUBS_DATA),
            "inbox" to setOf(RealtimeEffect.INBOX),
            "memberships" to setOf(RealtimeEffect.MEMBERSHIPS),
            "shares" to setOf(RealtimeEffect.SHARING),
        )
        assertEquals(expected.keys, RealtimeClient.RESYNC_RESOURCES.toSet())
        val members = MembersRefresh.version
        val memberships = MembershipsRefresh.version
        var sessionReads = 0
        realtimeEffects("memberships").forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = { sessionReads++ }, measurements = {}) }
        assertEquals(memberships + 1, MembershipsRefresh.version)
        assertEquals(0, sessionReads)
        RealtimeClient.RESYNC_RESOURCES.forEach { resource ->
            assertEquals(resource, expected[resource], realtimeEffects(resource))
            realtimeEffects(resource).forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = { sessionReads++ }, measurements = {}) }
            assertEquals(resource, members, MembersRefresh.version)
        }
        assertEquals(memberships + 2, MembershipsRefresh.version)
        assertEquals(2, sessionReads) // profile and devices reload the signed-in session.
        assertEquals(setOf(RealtimeEffect.DOCUMENTS, RealtimeEffect.RECORD_EXPLANATIONS, RealtimeEffect.SHARING), realtimeEffects("documents"))
        assertEquals(setOf(RealtimeEffect.RECORD_EXPLANATIONS, RealtimeEffect.HUBS_LAYOUT, RealtimeEffect.SHARING), realtimeEffects("records"))
        assertEquals(setOf(RealtimeEffect.RECORD_EXPLANATIONS, RealtimeEffect.HUBS_DATA), realtimeEffects("lab-panels"))
        assertEquals(setOf(RealtimeEffect.RECORD_EXPLANATIONS), realtimeEffects("record-explanations"))
        assertEquals(setOf(RealtimeEffect.HUBS_LAYOUT), realtimeEffects("hubs"))
        assertTrue(realtimeEffects("members").isEmpty())
        assertTrue(realtimeEffects("unknown").isEmpty())
    }

    @Test fun hubResourcesUseTheProductionSignalsAndKeepTheirOwnEffects() {
        val layout = HubsRefresh.layout
        val data = HubsRefresh.data
        val explanations = RecordExplanationsRefresh.version
        compose.runOnIdle {
            realtimeEffects("records").forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = {}, measurements = {}) }
        }
        compose.waitUntil(5_000) { ShadowLooper.idleMainLooper(); HubsRefresh.layout == layout + 1 }
        assertEquals(data + 1, HubsRefresh.data)
        assertEquals(explanations + 1, RecordExplanationsRefresh.version)
        var measurementRefreshes = 0
        val supplements = SupplementsRefresh.version
        compose.runOnIdle {
            for (resource in listOf("measurements", "supplements")) {
                realtimeEffects(resource).forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = {}, measurements = { measurementRefreshes++ }) }
            }
        }
        assertEquals(1, measurementRefreshes)
        assertEquals(supplements + 1, SupplementsRefresh.version)
        // Coroutine delay uses Robolectric's looper clock, not waitUntil's wall clock.
        ShadowLooper.idleMainLooper()
        assertEquals(data + 1, HubsRefresh.data)
        ShadowLooper.idleMainLooper(HUB_REFRESH_DEBOUNCE_MS + 1, java.util.concurrent.TimeUnit.MILLISECONDS)
        assertEquals(data + 2, HubsRefresh.data)
        assertEquals(layout + 1, HubsRefresh.layout)
    }

    @Test fun privacyEventsRefreshActiveLinksAndIncomingHistory() {
        for (resource in listOf("records", "documents", "shares")) {
            val before = SharingRefresh.version
            realtimeEffects(resource).forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = {}, measurements = {}) }
            assertEquals(resource, before + 1, SharingRefresh.version)
        }
    }

    @Test fun membershipAndProfileApplicationUseOnlyTheirOwnSignals() {
        val calls = mutableListOf<RealtimeEffect>()
        fun apply(effect: RealtimeEffect) = applyRealtimeEffect(
            effect,
            notifications = { calls += RealtimeEffect.NOTIFICATIONS },
            supplements = { calls += RealtimeEffect.SUPPLEMENTS },
            memberships = { calls += RealtimeEffect.MEMBERSHIPS },
            reloadSession = { calls += RealtimeEffect.SESSION },
            support = { calls += RealtimeEffect.SUPPORT },
            documents = { calls += RealtimeEffect.DOCUMENTS },
            inbox = { calls += RealtimeEffect.INBOX },
            exports = { calls += RealtimeEffect.EXPORTS },
            imports = { calls += RealtimeEffect.IMPORTS },
            devices = { calls += RealtimeEffect.DEVICES },
            measurements = { calls += RealtimeEffect.MEASUREMENTS },
            recordExplanations = { calls += RealtimeEffect.RECORD_EXPLANATIONS },
            sharing = { calls += RealtimeEffect.SHARING },
            hubs = { calls += if (it == HubRefreshKind.LAYOUT) RealtimeEffect.HUBS_LAYOUT else RealtimeEffect.HUBS_DATA },
        )
        realtimeEffects("memberships").forEach(::apply)
        assertEquals(listOf(RealtimeEffect.MEMBERSHIPS), calls)
        realtimeEffects("profile").forEach(::apply)
        assertEquals(listOf(RealtimeEffect.MEMBERSHIPS, RealtimeEffect.SESSION), calls)
    }

    @Test fun confirmedInviteeRoleUpdatesWithoutChangingActivePerson() = assertResolvedInviteeRole("admin")
    @Test fun declinedInviteeStaysViewerAndClearsWaitingRoleWithoutChangingActivePerson() = assertResolvedInviteeRole("viewer")

    @Test fun sessionTeardownClearsSelectedPerson() {
        val api = FakeApi()
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo)
        try {
            runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
            compose.runOnIdle { ActivePerson.bindScope(PersonSelectionScope("user", FAMILY_ID)); ActivePerson.memberId = "child" }
            // Exercise teardown itself, before the harness's additional global cleanup.
            val clearing = CoroutineScope(Dispatchers.IO).async { repo.tokens.clear() }
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); clearing.isCompleted }
            runBlocking { clearing.await() }
            compose.runOnIdle { assertNull(ActivePerson.memberId); assertNull(ActivePerson.scope) }
        } finally {
            vm.onAppBackgrounded()
            ActivePerson.clear()
            api.stop()
        }
    }

    @Test fun duressTeardownClearsSelectedPerson() {
        val api = FakeApi()
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo)
        try {
            compose.runOnIdle {
                ActivePerson.bindScope(PersonSelectionScope("user", FAMILY_ID))
                ActivePerson.memberId = "child"
                repo.tokens.clearMemory(sessionEnding = true)
                assertNull(ActivePerson.memberId)
                assertNull(ActivePerson.scope)
            }
        } finally { vm.onAppBackgrounded(); ActivePerson.clear(); api.stop() }
    }

    @Test fun adoptingAnotherFamilyClearsTheSelectionBeforePublishingTheSession() {
        val initial = testSession()
        val api = FakeApi().on("me", Gson().toJson(initial.me.copy(units = listOf(UnitDto("new-family", "New family", role = "owner")))))
            .on("families/new-family/members", """[{"id":"new-self","display_name":"Person","is_self":true}]""")
            .on("feature-flags", "{}").on("families/new-family/usage", "{}")
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, initial)
        val keyWrites = vm.apiKeyCreateWrites(initial).also { it.open() }
        val reportWrites = vm.reportScheduleWrites(initial).also {
            it.open(com.dossiermd.data.ReportTemplateOut("tpl", "mem-1", "Report", created_at = "2026-10-12"))
        }
        var adoption: kotlinx.coroutines.Deferred<Unit>? = null
        try {
            compose.runSessionIo { repo.tokens.save(TokenPair("access", "refresh")) }
            assertTrue(keyWrites.isOpen)
            assertNotNull(reportWrites.template)
            val operation = compose.runOnIdle {
                ActivePerson.bindScope(PersonSelectionScope(initial.me.id, initial.activeFamilyId))
                ActivePerson.memberId = "child"
                CoroutineScope(Dispatchers.Main).async { vm.adoptErasedFamilySession() }
            }
            adoption = operation
            compose.waitUntil(10_000) { ShadowLooper.idleMainLooper(); operation.isCompleted }
            compose.runSessionIo { operation.await() }
            assertEquals("new-family", (vm.auth as AuthState.LoggedIn).session.activeFamilyId)
            assertNull(ActivePerson.memberId)
            assertFalse(keyWrites.isOpen)
            assertNull(reportWrites.template)
            assertNotSame(keyWrites, vm.apiKeyCreateWrites(initial))
            assertNotSame(reportWrites, vm.reportScheduleWrites(initial))
            assertEquals(PersonSelectionScope(initial.me.id, "new-family"), ActivePerson.scope)
        } finally {
            adoption?.cancel()
            vm.onAppBackgrounded()
            try { compose.clearSessionStore(repo.tokens) } finally { ActivePerson.clear(); api.stop() }
        }
    }

    @Test fun familyChangeNeverSelectsOrShowsThePreviousRosterDuringAFailedRead() {
        OfflineState.markOnline()
        val api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Previous self","is_self":true},{"id":"old-child","display_name":"Previous child"}]""")
        val base = api.repository()
        val started = CompletableDeferred<Unit>()
        val release = CompletableDeferred<Unit>()
        val failed = CompletableDeferred<Unit>()
        val service = object : ApiService by base.rawApi {
            override suspend fun members(familyId: String): List<MemberDto> {
                if (familyId != "new-family") return base.rawApi.members(familyId)
                started.complete(Unit)
                release.await()
                failed.complete(Unit)
                throw java.io.IOException("Roster unavailable")
            }
        }
        val repo = DossierMDRepository(service, base.tokens, base.health)
        val initial = testSession()
        val next = initial.copy(activeFamilyId = "new-family", selfMemberId = "new-self")
        val vm = compose.loggedInTestViewModel(repo, initial)
        val observed = mutableListOf<String?>()
        try {
            compose.renderScreen {
                val live = vm.auth as AuthState.LoggedIn
                val selection = ActivePerson.memberId
                SideEffect { if (live.session.activeFamilyId == "new-family") observed += selection }
                MainShell(vm, live, foregroundServices = false, initialDestination = TRENDS_ROUTE)
            }
            compose.awaitText("Everything tracked for Previous")
            compose.onNodeWithContentDescription("Showing Previous self. Switch person").assertExists()
            compose.publishTestSession(vm, next)
            compose.waitForIdle()
            compose.runOnIdle { assertEquals("new-family", (vm.auth as AuthState.LoggedIn).session.activeFamilyId) }
            compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); started.isCompleted }
            assertEquals("new-self", ActivePerson.memberId)
            compose.onNodeWithContentDescription("Showing Previous self. Switch person").assertDoesNotExist()
            release.complete(Unit)
            compose.waitUntil(20_000) { ShadowLooper.idleMainLooper(); failed.isCompleted }
            compose.waitForIdle()
            assertEquals("new-self", ActivePerson.memberId)
            assertTrue(observed.isNotEmpty())
            assertTrue("Selections under the new family: $observed", observed.all { it == null || it == "new-self" })
        } finally { release.complete(Unit); vm.onAppBackgrounded(); ActivePerson.clear(); api.stop(); OfflineState.markOnline() }
    }

    private fun assertResolvedInviteeRole(role: String) {
        OfflineState.markOnline()
        val initial = testSession(role = "viewer").let { session ->
            session.copy(me = session.me.copy(units = session.me.units.map { it.copy(pending_role = "admin") }))
        }
        val api = FakeApi().on("me", Gson().toJson(initial.me))
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Person","is_self":true}]""")
            .on("feature-flags", "{}")
            .on("families/$FAMILY_ID/usage", Gson().toJson(UsageOut()))
        val repo = api.repository()
        val vm = compose.loggedInTestViewModel(repo, initial)
        try {
            runBlocking { repo.tokens.save(TokenPair("access", "refresh")) }
            compose.runOnIdle { ActivePerson.bindScope(PersonSelectionScope(initial.me.id, initial.activeFamilyId)); ActivePerson.memberId = "child"; vm.onAppForegrounded(); vm.reloadSession() }
            compose.waitUntil(10_000) {
                ShadowLooper.idleMainLooper(20, java.util.concurrent.TimeUnit.MILLISECONDS)
                api.requests.contains("GET me") && !vm.recovering
            }
            assertEquals("admin", (vm.auth as AuthState.LoggedIn).session.me.units.first().pending_role)
            api.on("me", Gson().toJson(testSession(role = role).me))
            compose.runOnIdle { realtimeEffects("profile").forEach { applyShellRealtimeEffect(it, notifications = {}, reloadSession = vm::reloadSession, measurements = {}) } }
            compose.waitUntil(10_000) {
                ShadowLooper.idleMainLooper(20, java.util.concurrent.TimeUnit.MILLISECONDS)
                val live = (vm.auth as? AuthState.LoggedIn)?.session
                live?.role == role && live.me.units.first().pending_role == null && !vm.recovering
            }
            assertEquals("child", ActivePerson.memberId)
            assertEquals(role != "viewer", (vm.auth as AuthState.LoggedIn).session.canEdit)
        } finally {
            vm.onAppBackgrounded()
            runBlocking { repo.tokens.clear() }
            ActivePerson.clear()
            api.stop()
            OfflineState.markOnline()
        }
    }
}
