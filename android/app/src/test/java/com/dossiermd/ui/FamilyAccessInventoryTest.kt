package com.dossiermd.ui

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ApiService
import com.dossiermd.data.InvitationOut
import com.dossiermd.data.MembershipOut
import com.dossiermd.data.MembershipUpdate
import com.dossiermd.ui.theme.ThemeMode
import kotlinx.coroutines.CompletableDeferred
import okhttp3.ResponseBody.Companion.toResponseBody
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
import retrofit2.HttpException
import retrofit2.Response

internal fun membershipsPath(familyId: String = FAMILY_ID) = "families/$familyId/memberships"
internal fun invitationsPath(familyId: String = FAMILY_ID) = "units/$familyId/invitations"

/** Roster: the signed-in owner, an admin peer, a co-member, and a view-only login. */
internal const val ACCESS_MEMBERSHIPS =
    """[{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"mem-1"},""" +
        """{"user_id":"user-3","display_name":"Ada Ellison","email":"ada@example.com","role":"admin","is_self":false},""" +
        """{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"member","is_self":false,"member_id":"mem-2"},""" +
        """{"user_id":"user-4","display_name":"Sam Reader","email":"reader@example.com","role":"viewer","is_self":false}]"""

internal const val MEMBER_INVITE =
    """{"id":"invite-1","family_id":"$FAMILY_ID","email":"sam@example.com","role":"member","status":"pending","created_at":"2026-09-01T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"}"""
internal const val OWNER_INVITE =
    """{"id":"invite-2","family_id":"$FAMILY_ID","email":"co-owner@example.com","role":"owner","status":"pending","created_at":"2026-09-02T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"}"""
internal const val EXPIRED_INVITE =
    """{"id":"invite-3","family_id":"$FAMILY_ID","email":"late@example.com","role":"viewer","status":"pending","created_at":"2026-01-02T10:00:00Z","expires_at":"2026-01-09T10:00:00Z"}"""

/** Register the inventory's reads, so a strict Sharing/Users fixture answers them. */
internal fun FakeApi.withFamilyAccess(
    familyId: String = FAMILY_ID,
    memberships: String = ACCESS_MEMBERSHIPS,
    invitations: String = "[$MEMBER_INVITE]",
) = on(membershipsPath(familyId), memberships).on(invitationsPath(familyId), invitations)

/**
 * Users and Sharing & access render ONE inventory of logins and invitations.
 * Invitations are a manager's read (requested and rendered only for owner/admin), every group
 * fails on its own with a named retry, and a role/family switch retires the previous owner's
 * reads, dialogs and mutation results. TWIN: iOS FamilyAccessInventoryTests.swift.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyAccessInventoryTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private val gates = mutableListOf<CompletableDeferred<Unit>>()
    private val base = "families/$FAMILY_ID"
    private var previousTimeZone: String? = null
    private var previousDateStyle: String? = null

    @Before fun setup() {
        ActivePerson.memberId = null
        previousTimeZone = DateFormatPrefs.timeZone
        previousDateStyle = DateFormatPrefs.dateStyle
        DateFormatPrefs.timeZone = "UTC"
        DateFormatPrefs.dateStyle = "long"
        api = FakeApi().strict()
            .on("$base/shares/overview", GRANTS)
            .on("$base/members", "[]")
            .withFamilyAccess()
    }

    @After fun teardown() {
        gates.forEach { it.complete(Unit) }
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
            ActivePerson.memberId = null
            DateFormatPrefs.timeZone = previousTimeZone
            DateFormatPrefs.dateStyle = previousDateStyle ?: "auto"
        }
    }

    private fun invitationReads(familyId: String = FAMILY_ID) =
        api.requests.count { it == "GET ${invitationsPath(familyId)}" }

    private fun assertOnlyGets() = assertTrue(
        "Inventory fixtures must stay read-only: ${api.requests}",
        api.requests.all { it.startsWith("GET ") },
    )

    private fun gate() = CompletableDeferred<Unit>().also { gates += it }

    private fun assertNonManagerInventory(role: String) {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession(role = role)) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText(DoctorSharingCopy.INVENTORY_HEADING).assert(isHeading())
        compose.onAllNodesWithText("View only").assertCountEquals(1)
        // A row is not authority: no manager action, no invitation read, no invitation row.
        assertEquals(0, invitationReads())
        compose.onNodeWithText("sam@example.com").assertDoesNotExist()
        compose.onNodeWithText("Manage access", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Resend").assertDoesNotExist()
        compose.onNodeWithText("Remove from family").assertDoesNotExist()
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").assertDoesNotExist()
        assertOnlyGets()
    }

    @Test fun aMemberNeverRequestsInvitationsOrSeesManagerActions() = assertNonManagerInventory("member")

    @Test fun aViewerNeverRequestsInvitationsOrSeesManagerActions() {
        assertNonManagerInventory("viewer")
        // A viewer cannot prepare a report, so the doctor entry is not offered.
        compose.onNodeWithTag("doctor.entry").assertDoesNotExist()
    }

    @Test fun anAdminReadsOnlyThisFamilysInvitationsAndCannotManageOwnersOrPeers() {
        api.withFamilyAccess(invitations = "[$MEMBER_INVITE,$OWNER_INVITE,$EXPIRED_INVITE]")
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession(role = "admin")) }
        compose.awaitText("sam@example.com")
        // The logins are a read of their own, and are counted below.
        compose.settleFakeApi()
        assertEquals(1, invitationReads())
        assertTrue(api.requests.none { it.contains("invitations") && !it.endsWith(invitationsPath()) })
        // Pending and expired keep their distinction.
        compose.awaitText("late@example.com")
        compose.onNode(hasText("late@example.com") and hasText("Sent 2 Jan 2026 · expired") and hasText("Expired")).assertExists()
        compose.onNode(hasText("sam@example.com") and hasText("Pending")).assertExists()
        // An owner-target invitation follows canManageInvitation: listed, not actionable.
        compose.onNode(hasText("co-owner@example.com") and hasClickAction()).assertDoesNotExist()
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        // Only member/viewer targets are editable by an admin; owner and admin peers are not.
        compose.onAllNodesWithText("Ada Ellison").assertCountEquals(1)
        compose.onAllNodesWithText("Maya Ellison").assertCountEquals(2)
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        compose.onNodeWithText("Resend").assertExists()
        assertOnlyGets()
    }

    @Test fun anOwnerResolvesAPendingRoleButCannotConfirmAnUnverifiedEmail() {
        api.withFamilyAccess(memberships = ACCESS_MEMBERSHIPS.replace(
            "\"role\":\"viewer\",\"is_self\":false}",
            "\"role\":\"viewer\",\"is_self\":false,\"pending_role\":\"admin\",\"email_status\":\"unverified\"}",
        ))
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession()) }
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        compose.onNodeWithText(PENDING_EMAIL_UNVERIFIED).assertExists()
        compose.onNodeWithContentDescription("Confirm role for Sam Reader").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Decline role for Sam Reader").assertIsEnabled()
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Ada Ellison").assertCountEquals(2)
        assertOnlyGets()
    }

    @Test fun eachGroupFailsOnItsOwnWithANamedRetryAndNoAllClear() {
        api.on("$base/shares/overview", "{}", statusCode = 503)
        api.on(invitationsPath(), "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession()) }
        compose.awaitText(INVITATIONS_READ_HEADING)
        compose.awaitText("Shared access could not be loaded")
        // The memberships group landed and stays usable beside the two failures.
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Maya Ellison").assertExists()
        compose.onNodeWithText("No users yet.").assertDoesNotExist()
        compose.onNodeWithText("No pending invitations", substring = true).assertDoesNotExist()
        compose.onNodeWithText("No active public links.").assertDoesNotExist()

        api.on(invitationsPath(), "[$MEMBER_INVITE]")
        compose.onNodeWithContentDescription("Retry. $INVITATIONS_READ_ERROR").performScrollTo().performClick()
        compose.awaitText("sam@example.com")
        compose.onNodeWithText(INVITATIONS_READ_HEADING).assertDoesNotExist()
        compose.onNodeWithText("Shared access could not be loaded").assertExists()
        assertOnlyGets()
    }

    @Test fun aFailedLoginsReadNamesItsGroupAndRetries() {
        api.on(membershipsPath(), "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { UsersScreen(repo, testSession()) }
        compose.awaitText(LOGINS_READ_HEADING)
        compose.onNodeWithText("No users yet.").assertDoesNotExist()
        // Invitations are their own group: they still render.
        compose.awaitText("sam@example.com")
        api.withFamilyAccess()
        compose.onNodeWithContentDescription("Retry. $LOGINS_READ_ERROR").performScrollTo().performClick()
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText(LOGINS_READ_HEADING).assertDoesNotExist()
        assertOnlyGets()
    }

    @Test fun aDowngradeWhileInvitationsAreInFlightDiscardsThemAndReadsNoMore() {
        val held = gate()
        val repo = api.repository().also { repo ->
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun invitations(familyId: String): List<InvitationOut> {
                    val answer = raw.invitations(familyId)
                    held.await()
                    return answer
                }
            })
        }
        var session by mutableStateOf(testSession(role = "admin"))
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, session) }
        compose.awaitText("Maya Ellison")
        compose.waitUntilShowing(5_000) { invitationReads() == 1 }

        compose.runOnIdle { session = session.copy(role = "viewer") }
        compose.awaitText("Maya Ellison")
        held.complete(Unit)
        compose.waitForIdle()
        compose.onNodeWithText("sam@example.com").assertDoesNotExist()
        compose.onNodeWithText("Manage access", substring = true).assertDoesNotExist()
        assertEquals(1, invitationReads())
        assertOnlyGets()
    }

    @Test fun aResentTokenFromFamilyANeverShowsInBOrTheReturnToA() {
        val second = "fam-2"
        api.on("families/$second/shares/overview", """{"items":[]}""")
            .withFamilyAccess(familyId = second, memberships = ACCESS_MEMBERSHIPS.replace("Maya Ellison", "Bea Second"), invitations = "[]")
        val held = gate()
        val repo = api.repository().also { repo ->
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun resendInvitation(familyId: String, invitationId: String, stepUpToken: String?): InvitationOut {
                    held.await()
                    return raw.resendInvitation(familyId, invitationId, stepUpToken)
                }
            })
        }
        api.onMethod("${invitationsPath()}/invite-1/resend", "POST", MEMBER_INVITE.dropLast(1) + ""","token":"family-a-secret"}""")
        var session by mutableStateOf(testSession())
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, session) }
        compose.awaitText("sam@example.com")
        compose.onNodeWithText("sam@example.com").performScrollTo().performClick()
        compose.onNodeWithText("Resend").performClick()

        compose.runOnIdle { session = session.copy(activeFamilyId = second) }
        compose.awaitText("Bea Second")
        held.complete(Unit)
        compose.waitForIdle()
        compose.onNodeWithText("Invite created").assertDoesNotExist()
        compose.onNodeWithText("family-a-secret", substring = true).assertDoesNotExist()

        compose.runOnIdle { session = session.copy(activeFamilyId = FAMILY_ID) }
        compose.awaitText("Maya Ellison")
        compose.waitForIdle()
        compose.onNodeWithText("Invite created").assertDoesNotExist()
        compose.onNodeWithText("family-a-secret", substring = true).assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    @Test fun aRoleChangeErrorFromFamilyANeverShowsInB() {
        val second = "fam-2"
        api.on("families/$second/members", "[]")
            .withFamilyAccess(familyId = second, memberships = ACCESS_MEMBERSHIPS.replace("Maya Ellison", "Bea Second"), invitations = "[]")
        val held = gate()
        val repo = api.repository().also { repo ->
            val raw = repo.rawApi
            repo.rebindApi(object : ApiService by raw {
                override suspend fun updateMembership(familyId: String, userId: String, body: MembershipUpdate): MembershipOut {
                    held.await()
                    throw HttpException(Response.error<Any>(503, "{}".toResponseBody()))
                }
            })
        }
        var session by mutableStateOf(testSession())
        compose.renderScreen(heightDp = 1_800) { UsersScreen(repo, session) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        compose.onNode(hasText("View only") and hasAnyAncestor(isDialog())).performClick()

        compose.runOnIdle { session = session.copy(activeFamilyId = second) }
        compose.awaitText("Bea Second")
        held.complete(Unit)
        compose.waitForIdle()
        compose.onNodeWithText("Could not save this change. Try again.").assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
    }

    @Test fun usersAndSharingRenderTheSameRowsAndSendTheSameRoleChange() {
        api.onMethod("${membershipsPath()}/user-2", "PATCH",
            """{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"viewer","is_self":false,"member_id":"mem-2"}""")
        val repo = api.repository()
        var onSharing by mutableStateOf(false)
        compose.renderScreen(heightDp = 1_800) {
            if (onSharing) SharingScreen(repo, testSession()) else UsersScreen(repo, testSession())
        }
        val rows = listOf(
            "Full access; manages this family · robert@example.com",
            "Manages users and family records · ada@example.com",
            "Adds and changes family records · maya@example.com",
            "Reads family records · reader@example.com",
            "Sent 1 Sep 2026 · not yet accepted",
        )
        fun changeMaya() {
            rows.forEach { compose.awaitText(it) }
            compose.onNodeWithText(DoctorSharingCopy.INVENTORY_HEADING).assert(isHeading())
            compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
            compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
            compose.onNode(hasText("View only") and hasAnyAncestor(isDialog())).performClick()
            compose.waitUntilShowing(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty() }
        }
        changeMaya()
        compose.runOnIdle { onSharing = true }
        changeMaya()
        val patches = api.requestBodies.filter { it.first == "PATCH" && it.second == "${membershipsPath()}/user-2" }
        assertEquals(2, patches.size)
        assertEquals(patches[0].third, patches[1].third)
        assertEquals("viewer", com.google.gson.JsonParser.parseString(patches[0].third).asJsonObject["role"].asString)
    }

    @Test fun sharingRemovalAsksFirstAndNeverRemovesThePerson() {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession()) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        compose.onNodeWithText("Remove from family").performClick()
        compose.awaitText("Remove Maya Ellison's access?")
        assertOnlyGets()
        api.onMethod("${membershipsPath()}/user-2", "DELETE", "", statusCode = 204)
        compose.onNodeWithText("Remove access").performClick()
        compose.awaitText("Maya Ellison no longer has access.")
        val deletes = api.requestUrls.filter { it.contains("/memberships/user-2") }
        assertEquals(1, deletes.size)
        assertTrue("never asks for placeholder removal: $deletes", deletes.none { it.contains("remove_placeholder") })
    }

    @Test fun everyExistingGrantStaysListedBesideTheInventoryInOrder() {
        val repo = api.repository()
        compose.renderScreen(heightDp = 2_400) { SharingScreen(repo, testSession()) }
        compose.awaitText("Cardiology packet")
        compose.awaitText("Maya Ellison")
        listOf("Cardiology packet", "Doctor report", "Weekly report", "Paused report", "Expired packet").forEach {
            compose.onNodeWithText(it, substring = false).assertExists()
        }
        compose.onNodeWithText("Connected families and record shares").performScrollTo().performClick()
        compose.onNodeWithText("Grandparents' household").assertExists()
        compose.onNodeWithText("Shared allergy").assertExists()
        // Order: doctor entry → grants → logins and invitations → privacy defaults.
        fun top(matcher: SemanticsMatcher) = compose.onNode(matcher).fetchSemanticsNode().boundsInRoot.top
        val entry = top(hasTestTag("doctor.entry"))
        val grants = top(hasText("Weekly report"))
        val inventory = top(hasText(DoctorSharingCopy.INVENTORY_HEADING))
        val policy = top(hasText("Automatic family sharing"))
        assertTrue("entry $entry < grants $grants < inventory $inventory < policy $policy",
            entry < grants && grants < inventory && inventory < policy)
        ACCESS_KINDS.forEach { compose.onNodeWithText(it.copy).assertExists() }
        assertOnlyGets()
    }

    @Test fun theDoctorEntryOpensTheFlowWithoutWriting() {
        val repo = api.repository()
        compose.renderScreen(heightDp = 1_800) { SharingScreen(repo, testSession()) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithTag("doctor.entry").assertTextEquals(DoctorSharingCopy.ENTRY).assertHasClickAction()
            .performScrollTo().performClick()
        compose.waitForIdle()
        assertOnlyGets()
    }

    // --- goldens (semantic checks first, then the capture) ---

    @Test fun goldenSharingInventoryOwnerPhoneLight() {
        api.withFamilyAccess(invitations = "[$MEMBER_INVITE,$EXPIRED_INVITE]")
        val repo = api.repository()
        compose.renderScreen(heightDp = 2_000) { SharingScreen(repo, testSession()) }
        compose.awaitText("late@example.com")
        compose.awaitText("Cardiology packet")
        compose.onNodeWithTag("doctor.entry").assertHasClickAction()
        compose.onNodeWithText(DoctorSharingCopy.INVENTORY_HEADING).assert(isHeading())
        compose.onNodeWithText("Manage access", substring = true).assertExists()
        compose.awaitNoLoader()
        compose.capture("sharing-inventory-owner-phone-light")
    }

    @Test fun goldenSharingInventoryViewerPhoneDarkLarge() {
        val repo = api.repository()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f, heightDp = 3_200) { SharingScreen(repo, testSession(role = "viewer")) }
        compose.awaitText("Maya Ellison")
        compose.awaitText("Cardiology packet")
        assertEquals(0, invitationReads())
        compose.onNodeWithTag("doctor.entry").assertDoesNotExist()
        compose.onNodeWithText("Manage access", substring = true).assertDoesNotExist()
        compose.awaitNoLoader()
        compose.capture("sharing-inventory-viewer-phone-dark-large")
    }

    @Test fun goldenSharingInventoryPartialErrorTabletLight() {
        api.on(invitationsPath(), "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen(widthDp = 1_024, heightDp = 2_000) { SharingScreen(repo, testSession()) }
        compose.awaitText(INVITATIONS_READ_HEADING)
        compose.awaitText("Maya Ellison")
        compose.awaitText("Cardiology packet")
        compose.onNodeWithContentDescription("Retry. $INVITATIONS_READ_ERROR").assertHasClickAction()
        compose.onNodeWithText("Select shared access").assertExists()
        compose.awaitNoLoader()
        compose.capture("sharing-inventory-partial-error-tablet-light")
    }

    @Test fun goldenUsersCanonicalAccessPhoneHighContrast() {
        api.withFamilyAccess(memberships = ACCESS_MEMBERSHIPS.replace(
            "\"role\":\"viewer\",\"is_self\":false}",
            "\"role\":\"viewer\",\"is_self\":false,\"pending_role\":\"admin\"}",
        ))
        val repo = api.repository()
        compose.renderScreen(highContrast = true, heightDp = 1_400) { UsersScreen(repo, testSession()) }
        compose.awaitText("sam@example.com")
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        compose.onNodeWithText(DoctorSharingCopy.INVENTORY_HEADING).assert(isHeading())
        compose.onNodeWithContentDescription("Confirm role for Sam Reader").assertIsEnabled()
        compose.onNodeWithText("Invite").assertHasClickAction()
        compose.awaitNoLoader()
        compose.capture("users-canonical-access-phone-high-contrast")
    }

    private companion object {
        val GRANTS = """{"items":[""" +
            """{"kind":"document_link","id":"doc-1","title":"Cardiology packet","subtitle":"One document","status":"active","created_at":"2026-09-05","expires_at":"2030-09-30","access_count":2,"password_protected":true},""" +
            """{"kind":"report_link","id":"rep-1","title":"Doctor report","subtitle":"Report link · records","status":"active","created_at":"2026-09-04","expires_at":"2030-09-30","review_required":true},""" +
            """{"kind":"connection","id":"conn-1","title":"Grandparents' household","subtitle":"Connected family","status":"active","created_at":"2026-09-03"},""" +
            """{"kind":"record_share","id":"share-1","title":"Shared allergy","subtitle":"Record share","status":"active","created_at":"2026-09-02"},""" +
            """{"kind":"document_link","id":"doc-2","title":"Expired packet","subtitle":"One document","status":"expired","created_at":"2026-08-01","expires_at":"2026-08-15"}""" +
            """],"report_schedules":[""" +
            """{"id":"sch-1","title":"Weekly report","created_at":"2026-09-06","member_id":"mem-1","cadence":"weekly","recipient_email":"gp@example.com","created_by_name":"Robert Ellison","active":true},""" +
            """{"id":"sch-2","title":"Paused report","created_at":"2026-09-01","member_id":"mem-1","cadence":"monthly","recipient_email":"gp@example.com","created_by_name":"Robert Ellison","active":false,"last_status":"Paused for section review"}""" +
            """]}"""
    }
}
