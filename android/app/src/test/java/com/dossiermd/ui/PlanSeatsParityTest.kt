package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class PlanSeatsParityTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val usage = UsageOut(members_used = 4, member_seats = 5, users_used = 2, user_seats = 3)
    private val roster = Gson().toJson(listOf(
        MembershipOut("user-1", "robert@example.com", "Robert Ellison", "owner", true),
        MembershipOut("user-2", "maya@example.com", "Maya Ellison", "viewer"),
    ))
    @Before fun setup() {
        api = FakeApi()
        api.on("$base/usage", Gson().toJson(usage))
        api.on("$base/memberships", roster)
    }
    @After fun cleanup() { api.stop() }

    @Test fun seatsLightShowsActualNamesRolesAndQuotaCounts() = populated(false)
    @Test fun seatsDarkDoubleTextKeepsNamesRolesAndManagementReachable() = populated(true)
    private fun populated(large: Boolean) {
        var opened = false
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            PlanUsageScreen(vm, testSession(), {}, { opened = true })
        }
        // The roster and the quota come from two requests that land in either order, so wait for
        // both before asserting either (a slow runner showed the roster with no quota yet).
        compose.awaitText("Maya Ellison")
        compose.awaitText("One seat spare")
        compose.shows("4")
        compose.shows("of 5")
        compose.shows("One seat spare")
        // Capture the opening quota hierarchy before intentionally scrolling to seats. The
        // unit's coding system used to sit between these two as a read-only row, which read as
        // a quota it is not; it is an editable preference and now lives in Settings (V31-02).
        // Natural-case semantics text (the uppercase-semantics fix in `SectionLabel`): the
        // glyphs still render uppercase, but a screen reader — and this matcher — sees the label
        // as given.
        val labels = listOf("Storage", "Tracked people").map { label ->
            compose.onNode(hasText(label) and !hasAnyAncestor(isDialog()))
                .fetchSemanticsNode().boundsInRoot
        }
        assertTrue("Storage must precede Tracked people", labels[0].bottom <= labels[1].top)
        compose.onNodeWithText("CLINICAL CODING").assertDoesNotExist()
        compose.capture(if (large) "plan-quotas-top-dark-large" else "plan-quotas-top-light")
        compose.onNodeWithText("Manage users").performScrollTo().assertIsDisplayed()
        // At 2× text the plan card pushes the roster below the fold; the name must still be
        // reachable, not merely present above the section header.
        compose.onNodeWithText("Maya Ellison").performScrollTo().assertIsDisplayed()
        // The role is still stated in words at either font scale, and the seat now says what it
        // may do rather than only naming the role.
        compose.shows("View only")
        compose.shows("Reads family records")
        compose.shows("Full access; manages this family")
        compose.capture(if (large) "plan-seats-dark-large" else "plan-seats-light")
        // A per-row Manage on every seat but your own, straight into Users.
        compose.onNodeWithText("Manage", substring = false).performScrollTo().performClick()
        assertTrue(opened)
        opened = false
        compose.onNodeWithText("Manage users").performClick()
        assertTrue(opened)
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun loadingRosterDoesNotInventAnEmptyHousehold() {
        val release = kotlinx.coroutines.CompletableDeferred<Unit>()
        val repo = api.repository()
        val raw = repo.rawApi
        repo.rebindApi(object : ApiService by raw {
            override suspend fun memberships(familyId: String): List<MembershipOut> {
                release.await()
                return raw.memberships(familyId)
            }
        })
        val vm = testViewModel(repo)
        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }
        compose.awaitText("Loading seat users…")
        // Quota and roster are independent; the held roster does not settle the quota read.
        compose.awaitText("One seat spare")
        compose.onNodeWithText("Loading seat users…").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("No users returned for this household.").assertDoesNotExist()
        compose.shows("One seat spare")
        compose.capture("plan-seats-loading")
        release.complete(Unit)
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Loading seat users…").assertDoesNotExist()
    }

    @Test fun rosterFailureRetriesWithoutTreatingItAsEmptyOrChangingQuota() {
        api.on("$base/memberships", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }
        compose.awaitText("Couldn't load seat users.")
        compose.onNodeWithText("Retry seat users").performScrollTo().assertIsDisplayed()
        // The quota is a read of its own and may land after the roster's failure does.
        compose.awaitText("One seat spare")
        compose.onNodeWithText("No users returned for this household.").assertDoesNotExist()
        compose.capture("plan-seats-load-error")
        api.on("$base/memberships", roster)
        compose.onNodeWithText("Retry seat users").performClick()
        compose.awaitText("Maya Ellison")
        assertEquals(2, api.requests.count { it == "GET $base/memberships" })
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun usageFailureKeepsIndependentRosterAndOnlyRetriesQuotaRead() {
        api.on("$base/usage", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(), {}, {}) }
        compose.awaitText("Couldn't load usage.")
        compose.awaitText("Maya Ellison")
        compose.shows("Seat usage and allowance unavailable until usage loads.")
        compose.onNodeWithText("One seat spare").assertDoesNotExist()
        compose.capture("plan-seats-usage-error")
        val rosterReads = api.requests.count { it == "GET $base/memberships" }
        api.on("$base/usage", Gson().toJson(usage))
        compose.onNodeWithText("Retry usage").performScrollTo().performClick()
        compose.awaitText("One seat spare")
        compose.shows("Maya Ellison")
        compose.onNodeWithText("Seat usage and allowance unavailable until usage loads.").assertDoesNotExist()
        assertEquals(rosterReads, api.requests.count { it == "GET $base/memberships" })
        assertEquals(2, api.requests.count { it == "GET $base/usage" })
    }

    @Test fun accountAndFamilyChangesClearOldRosterAndAccessFailureDoesNotLeakIt() {
        val current = mutableStateOf(testSession())
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, current.value, {}, {}) }
        compose.awaitText("Maya Ellison")
        // Same family, different account: revoke roster access before changing identity.
        api.on("$base/memberships", "{}", 403)
        compose.runOnIdle { current.value = current.value.copy(me = current.value.me.copy(id = "user-other"), role = "viewer") }
        compose.awaitText("Couldn't load seat users.")
        compose.onNodeWithText("Maya Ellison").assertDoesNotExist()
        compose.onNodeWithText("Manage users").assertDoesNotExist()
        compose.onNodeWithText("Invite a co-member").assertDoesNotExist()
        api.on("families/fam-other/usage", Gson().toJson(usage.copy(users_used = 0)))
        api.on("families/fam-other/memberships", "[]")
        compose.runOnIdle { current.value = current.value.copy(activeFamilyId = "fam-other") }
        compose.awaitText("No users returned for this household.")
        // Membership and quota reads finish independently after the identity reset.
        compose.awaitText("3 seats spare")
        compose.onNodeWithText("Couldn't load seat users.").assertDoesNotExist()
        assertTrue(api.requests.contains("GET families/fam-other/memberships"))
        assertTrue(api.requests.contains("GET families/fam-other/usage"))
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun viewerCanReadPermittedRosterButCannotManage() {
        val vm = testViewModel(api.repository())
        compose.renderScreen { PlanUsageScreen(vm, testSession(role = "viewer"), {}, {}) }
        compose.awaitText("Maya Ellison")
        compose.shows("Owner")
        compose.onNodeWithText("Manage users").assertDoesNotExist()
        compose.onNodeWithText("Invite a co-member").assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun seatSummaryPreservesUnlimitedZeroAndOverQuotaMeaning() {
        assertEquals("2 used · unlimited seats", seatUsageSummary(2, null))
        assertEquals("0 used · 0 spare", seatUsageSummary(0, 0))
        assertEquals("4 used · 1 over allowance", seatUsageSummary(4, 3))
        assertEquals("2 used · 1 spare", seatUsageSummary(2, 3))
    }
}
