package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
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

/**
 * Users: removing a login asks first, and the invitation rows read as sentences.
 *
 * "Remove from family" used to be a red text button wired straight to `DELETE
 * /memberships/{user}` — one tap inside a dialog whose other button said "Done" took a
 * co-member's access away with no confirmation and no undo (web gates
 * the same call behind a confirmation). The invitation row printed `created_at` through
 * `dateOf`, i.e. a raw ISO date, against the binding account-format rule, and the membership
 * subtitle led with the email so the permission sentence — the point of the page — truncated.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class UsersRemovalConfirmationTest {
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private var previousTimeZone: String? = null
    private var previousDateStyle: String? = null
    private val base = "families/$FAMILY_ID"
    private val invitePath = "units/$FAMILY_ID/invitations"
    private val memberships =
        """[{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"mem-1"},""" +
            """{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"member","is_self":false,"member_id":"mem-2"}]"""
    private val invitation =
        """{"id":"invite-1","family_id":"$FAMILY_ID","email":"sam@example.com","role":"viewer","status":"pending","created_at":"2026-09-01T10:00:00Z","expires_at":"2030-10-01T10:00:00Z"}"""

    @Before fun setup() {
        ActivePerson.memberId = null
        previousTimeZone = DateFormatPrefs.timeZone
        previousDateStyle = DateFormatPrefs.dateStyle
        // The account date format is the thing under test, so pin it rather than inherit the host's.
        DateFormatPrefs.timeZone = "UTC"
        DateFormatPrefs.dateStyle = "long"
        api = FakeApi().strict()
            .on("$base/memberships", memberships)
            .on("$base/members", """[{"id":"mem-1","display_name":"Robert Ellison","is_self":true,"user_id":"user-1"},{"id":"mem-2","display_name":"Maya Ellison","user_id":"user-2"}]""")
            .on(invitePath, "[$invitation]")
    }

    @After fun teardown() {
        try {
            api.assertNoUnmatchedRequests()
        } finally {
            api.stop()
            ActivePerson.memberId = null
            DateFormatPrefs.timeZone = previousTimeZone
            DateFormatPrefs.dateStyle = previousDateStyle ?: "auto"
        }
    }

    private fun openMembershipDialog(role: String = "owner") {
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession(role = role)) }
        compose.awaitText("Maya Ellison")
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        compose.onNodeWithText("Remove from family").assertExists()
    }

    @Test fun removeAsksBeforeAnythingIsDeletedAndKeepingAccessSendsNothing() {
        openMembershipDialog()

        compose.onNodeWithText("Remove from family").performClick()
        compose.awaitText("Remove Maya Ellison's access?")
        // The whole point: the DELETE has not been sent at the moment the question is asked.
        assertTrue(
            "Removal must not write before it is confirmed: ${api.requests.joinToString()}",
            api.requests.all { it.startsWith("GET ") },
        )
        compose.onNode(hasText("maya@example.com", substring = true) and hasAnyAncestor(isDialog()))
            .assertExists()

        compose.onNodeWithText("Keep access").performClick()
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Remove Maya Ellison's access?").fetchSemanticsNodes().isEmpty()
        }
        assertEquals(0, api.requests.count { it == "DELETE $base/memberships/user-2" })
        // Cancelling returns to the membership it came from rather than dropping the user out.
        compose.onNodeWithText("Remove from family").assertExists()
    }

    @Test fun confirmingRemovesExactlyOnceAndAFailedRemovalKeepsTheQuestionOpen() {
        openMembershipDialog()
        api.onMethod("$base/memberships/user-2", "DELETE", "{}", statusCode = 503)

        compose.onNodeWithText("Remove from family").performClick()
        compose.awaitText("Remove Maya Ellison's access?")
        compose.onNodeWithText("Remove access").performClick()
        compose.awaitText("Could not save this change. Try again.")
        compose.onNodeWithText("Remove Maya Ellison's access?").assertExists()
        assertEquals(1, api.requests.count { it == "DELETE $base/memberships/user-2" })

        api.onMethod("$base/memberships/user-2", "DELETE", "", statusCode = 204)
        api.on("$base/memberships", """[{"user_id":"user-1","display_name":"Robert Ellison","email":"robert@example.com","role":"owner","is_self":true,"member_id":"mem-1"}]""")
        compose.onNodeWithText("Remove access").performClick()
        compose.awaitText("Maya Ellison no longer has access.")
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Remove Maya Ellison's access?").fetchSemanticsNodes().isEmpty()
        }
        assertEquals(2, api.requests.count { it == "DELETE $base/memberships/user-2" })
    }

    @Test fun newlyCreatedInvitationTokenCopyIsSensitive() {
        api.onMethod(invitePath, "POST", invitation.dropLast(1) + ""","token":"invite-secret"}""")
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Invite")
        compose.onNodeWithText("Invite", substring = false).performClick()
        compose.onNodeWithText("Email", substring = false).performTextInput("sam@example.com")
        compose.onNodeWithText("Send invite").performClick()
        // The shared invite result opens with the accept link; copying it is marked sensitive.
        compose.awaitText("accept-invite#token=invite-secret")
        compose.onNodeWithText("Copy link").performClick()
        val clipboard = org.robolectric.RuntimeEnvironment.getApplication().getSystemService(
            android.content.Context.CLIPBOARD_SERVICE) as android.content.ClipboardManager
        assertTrue(clipboard.primaryClip!!.getItemAt(0).text.toString().endsWith("/accept-invite#token=invite-secret"))
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
        for (file in listOf("UsersScreen.kt", "FamilyAccessInventory.kt")) {
            assertTrue(!java.io.File("src/main/java/com/dossiermd/ui/$file").readText().contains("SelectionContainer"))
        }
    }

    @Test fun rowsLeadWithThePermissionAndInviteDatesUseTheAccountFormat() {
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Maya Ellison")

        // Permission sentence first, email second.
        compose.onNodeWithText("Adds and changes family records · maya@example.com", substring = false)
            .assertExists()
        compose.onNodeWithText("maya@example.com · Adds and changes family records", substring = false)
            .assertDoesNotExist()

        // "invited 2026-09-01" was the raw ISO date; the account format is "1 Sep 2026". The
        // subtitle itself now leads with status, not the role: "Sent <date> · <status>".
        compose.awaitText("Sent 1 Sep 2026")
        compose.awaitText("not yet accepted")
        compose.onNodeWithText("2026-09-01", substring = true).assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun adminCannotManagePrivilegedPeersOrOwnerInvitations() {
        api.on("$base/memberships", """[
            {"user_id":"owner-peer","display_name":"Owner peer","email":"owner@example.com","role":"owner","is_self":false},
            {"user_id":"admin-peer","display_name":"Admin peer","email":"admin@example.com","role":"admin","is_self":false},
            {"user_id":"member-peer","display_name":"Member peer","email":"member@example.com","role":"member","is_self":false}
        ]""")
        api.on(invitePath, "[${invitation.replace("\"role\":\"viewer\"", "\"role\":\"owner\"")}]")
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession(role = "admin")) }
        compose.awaitText("Owner peer")
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Owner peer").assertCountEquals(1)
        compose.onAllNodesWithText("Admin peer").assertCountEquals(1)
        compose.onAllNodesWithText("Member peer").assertCountEquals(2)
        compose.onNode(hasText("sam@example.com") and hasClickAction()).assertDoesNotExist()
        compose.onAllNodesWithText("Member peer").onLast().performScrollTo().performClick()
        compose.onNodeWithText("Remove from family").assertExists()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun adminEditDialogClosesWhenTargetBecomesOwner() {
        openMembershipDialog(role = "admin")

        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"owner\""))
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.awaitText("Full access; manages this family · maya@example.com")
        compose.onNodeWithText("Remove from family").assertDoesNotExist()
        compose.onNode(isDialog()).assertDoesNotExist()
        api.on("$base/memberships", "{}", statusCode = 503)
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.awaitText(LOGINS_READ_HEADING)
        // A failed refresh must not reopen access controls from the old member role.
        compose.onNodeWithText("Remove from family").assertDoesNotExist()
        compose.onNode(isDialog()).assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun adminRemovalConfirmationClosesWhenTargetBecomesAdmin() {
        openMembershipDialog(role = "admin")
        compose.onNodeWithText("Remove from family").performClick()
        compose.awaitText("Remove Maya Ellison's access?")

        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"admin\""))
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.awaitText("Manages users and family records · maya@example.com")
        compose.onNodeWithText("Remove Maya Ellison's access?").assertDoesNotExist()
        compose.onNodeWithText("Remove access").assertDoesNotExist()
        compose.onNode(isDialog()).assertDoesNotExist()
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun failedMembershipRefreshKeepsOpenEditAndRemovalAuthority() {
        openMembershipDialog(role = "admin")
        api.on("$base/memberships", "{}", statusCode = 503)
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.awaitText(LOGINS_READ_HEADING)
        compose.onNodeWithText("Remove from family").assertExists()

        compose.onNodeWithText("Remove from family").performClick()
        compose.awaitText("Remove Maya Ellison's access?")
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText(LOGINS_READ_HEADING).fetchSemanticsNodes().isNotEmpty() &&
                api.requests.count { it == "GET $base/memberships" } == 3
        }
        compose.awaitNoLoader()
        compose.onNodeWithText("Remove Maya Ellison's access?").assertExists()
        assertEquals(3, api.requests.count { it == "GET $base/memberships" })
        assertTrue(api.requests.all { it.startsWith("GET ") })
    }

    @Test fun ownerCanConfirmPendingRoleAndAnExternalRefreshRemovesItsBadge() {
        val waiting = memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"admin\"")
        api.on("$base/memberships", waiting)
        val repo = api.repository()
        var openedPerson: String? = null
        compose.renderScreen { UsersScreen(repo, testSession(), onOpenPerson = { openedPerson = it }) }
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").assertExists()
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").assertExists()
        compose.onNode(hasContentDescription("Confirm role for Maya Ellison") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onAllNodesWithText("Maya Ellison").onFirst().performClick()
        compose.runOnIdle { assertEquals("mem-2", openedPerson) }
        compose.runOnIdle { openedPerson = null }
        api.onMethod("$base/memberships/user-2/confirm-role", "POST",
            """{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"admin","pending_role":null}""")
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"admin\""))
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").performClick()
        compose.awaitText("Manages users and family records · maya@example.com")
        assertEquals(1, api.requests.count { it == "POST $base/memberships/user-2/confirm-role" })
        compose.runOnIdle { assertEquals(null, openedPerson) }
        // A family event after a decline on another device clears the waiting badge.
        api.on("$base/memberships", waiting)
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\""))
        compose.runOnIdle { MembershipsRefresh.bump() }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Invited as Admin — waiting for an owner to confirm").fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithText("Reads family records · maya@example.com").assertExists()
        compose.onNodeWithText("Invited as Admin — waiting for an owner to confirm", substring = true).assertDoesNotExist()
    }

    @Test fun ownerCanDeclinePendingRoleInline() {
        val waiting = memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"owner\"")
        api.on("$base/memberships", waiting)
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Invited as Owner — waiting for an owner to confirm")
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").assertExists()
        compose.onNode(hasContentDescription("Decline role for Maya Ellison") and hasAnyAncestor(isDialog())).assertDoesNotExist()
        api.onMethod("$base/memberships/user-2/decline-role", "POST", "{}", statusCode = 503)
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.onNodeWithText("Invited as Owner — waiting for an owner to confirm").assertExists()
        compose.waitUntil(5000) { api.requests.count { it == "GET $base/memberships" } == 2 }
        compose.onAllNodesWithText(UNCONFIRMED_WRITE_MESSAGE).assertCountEquals(1)
        compose.onNodeWithText("Manage access", substring = true).performScrollTo().performClick()
        compose.onAllNodesWithText("Maya Ellison").onLast().performScrollTo().performClick()
        compose.onNode(isDialog()).assertExists()
        compose.onNode(hasText(UNCONFIRMED_WRITE_MESSAGE) and hasAnyAncestor(isDialog())).assertDoesNotExist()
        compose.onAllNodesWithText(UNCONFIRMED_WRITE_MESSAGE).assertCountEquals(1)
        compose.onNodeWithText("Done").performClick()
        api.onMethod("$base/memberships/user-2/decline-role", "POST",
            """{"user_id":"user-2","display_name":"Maya Ellison","email":"maya@example.com","role":"viewer","pending_role":null}""", statusCode = 200)
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\""))
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").performScrollTo().performClick()
        compose.awaitText("Reads family records · maya@example.com")
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Invited as Owner — waiting for an owner to confirm").fetchSemanticsNodes().isEmpty()
        }
        assertEquals(2, api.requests.count { it == "POST $base/memberships/user-2/decline-role" })
    }

    @Test fun unverifiedPendingEmailDisablesOnlyConfirm() {
        val waiting = memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"admin\",\"email_status\":\"unverified\"")
        api.on("$base/memberships", waiting)
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Email not verified yet. They need to verify it before you can confirm.")
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").assertIsNotEnabled()
        api.onMethod("$base/memberships/user-2/decline-role", "POST",
            """{"user_id":"user-2","email":"maya@example.com","display_name":"Maya Ellison","role":"viewer"}""")
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").assertIsEnabled().performClick()
        compose.waitUntil(5000) { api.requests.contains("POST $base/memberships/user-2/decline-role") }
    }

    @Test fun staleVerifiedRowMapsEmailUnverifiedRefusal() {
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"owner\",\"email_status\":\"verified\""))
        api.onMethod("$base/memberships/user-2/confirm-role", "POST",
            """{"detail":{"code":"email_unverified","message":"They need to verify their email address before you can confirm this role."}}""", statusCode = 409)
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Invited as Owner — waiting for an owner to confirm")
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"owner\",\"email_status\":\"unverified\""))
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").performClick()
        compose.awaitText("Email not verified yet. They need to verify it before you can confirm.")
        compose.waitUntil(5000) { api.requests.count { it == "GET $base/memberships" } == 2 }
        compose.waitUntil(5000) {
            compose.onAllNodes(hasContentDescription("Confirm role for Maya Ellison") and !isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").assertIsNotEnabled()
        compose.onNodeWithContentDescription("Decline role for Maya Ellison").assertIsEnabled()
        assertEquals(1, api.requests.count { it == "POST $base/memberships/user-2/confirm-role" })
    }

    @Test fun pendingSelfUsesSignedInEmailVerificationStatus() {
        api.on("$base/memberships", memberships.replace("\"role\":\"owner\"", "\"role\":\"viewer\",\"pending_role\":\"admin\",\"email_status\":\"verified\""))
        val session = testSession().let { it.copy(me = it.me.copy(email_status = "unverified")) }
        val repo = api.repository()
        var openedSecurity = false
        compose.renderScreen { UsersScreen(repo, session, onOpenSecurity = { openedSecurity = true }) }
        compose.awaitText("Verify your email address so an owner can confirm it.")
        compose.onNodeWithText("Verify your email address so an owner can confirm it.").performClick()
        assertTrue(openedSecurity)
    }

    @Test fun nonOwnerSeesVerificationStatusWithoutAnUnavailableAction() {
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"admin\",\"email_status\":\"unverified\""))
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession(role = "member")) }
        compose.awaitText("Email not verified yet.")
        compose.onNodeWithText("Email not verified yet. They need to verify it before you can confirm.").assertDoesNotExist()
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").assertDoesNotExist()
    }

    @Test fun staleResolvedRoleUsesPlainConflictCopyAndRefreshesTheList() {
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"admin\""))
        api.onMethod("$base/memberships/user-2/confirm-role", "POST", """{"detail":"No pending role"}""", statusCode = 409)
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        api.on("$base/memberships", memberships)
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").performClick()
        compose.awaitText(PENDING_ROLE_ALREADY_RESOLVED)
        compose.waitUntil(5000) { api.requests.count { it == "GET $base/memberships" } == 2 }
        compose.awaitText("Adds and changes family records · maya@example.com")
        compose.onNodeWithText("Adds and changes family records · maya@example.com").assertExists()
        compose.onNodeWithText("HTTP 409", substring = true).assertDoesNotExist()
    }

    @Test fun confirmLostResponseUsesUnknownCopyAndRefreshesTheUserList() {
        api.on("$base/memberships", memberships.replace("\"role\":\"member\"", "\"role\":\"viewer\",\"pending_role\":\"admin\""))
        api.onMethod("$base/memberships/user-2/confirm-role", "POST", "{}", statusCode = 503)
        val repo = api.repository()
        compose.renderScreen { UsersScreen(repo, testSession()) }
        compose.awaitText("Invited as Admin — waiting for an owner to confirm")
        compose.onNodeWithContentDescription("Confirm role for Maya Ellison").performClick()
        compose.awaitText(UNCONFIRMED_WRITE_MESSAGE)
        compose.waitUntil(5000) { api.requests.count { it == "GET $base/memberships" } == 2 }
        compose.onNodeWithText("Could not save this change. Try again.").assertDoesNotExist()
    }

}
