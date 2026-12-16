package com.dossiermd.ui.onboarding

import com.dossiermd.data.InvitationCreate
import com.dossiermd.data.InvitationOut
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

// TWIN: web/src/components/onboarding/InviteStep.test.tsx.
class InviteStepTest {
    @Test fun sendNeedsAnEmail() {
        assertFalse(canSendInvite(""))
        assertFalse(canSendInvite("  "))
        assertTrue(canSendInvite("a@example.com"))
    }

    @Test fun theBodyIsTheTrimmedEmailAndTheRole() {
        assertEquals(InvitationCreate(email = "a@example.com", role = "admin"), inviteBody(" a@example.com ", "admin"))
    }

    @Test fun ownerIsOfferedOnlyToAnOwner() {
        assertEquals(listOf("viewer", "member", "admin"), inviteRoleChoices(listOf("admin", "member", "viewer")))
        assertEquals(listOf("viewer", "member", "admin", "owner"),
            inviteRoleChoices(listOf("owner", "admin", "member", "viewer")))
    }

    @Test fun theIntroIsHonestAboutEmail() {
        assertEquals("We'll email them an invite to set up their own login and join your family.", inviteStepIntro(true))
        assertTrue(inviteStepIntro(false).startsWith("Email isn't set up here, so you'll get an invite link to share with them."))
    }

    @Test fun anotherRoleOrAnEmailIsInput() {
        assertFalse(inviteDirty("", "member"))
        assertTrue(inviteDirty("", "viewer"))
        assertTrue(inviteDirty("a@example.com", "member"))
    }

    @Test fun recapListsTheInviteUnderUsers() {
        val invite = InvitationOut(id = "inv-1", family_id = "f1", email = "a@example.com", role = "member",
            status = "pending", created_at = "2026-11-04T00:00:00Z", expires_at = "2026-11-18T00:00:00Z")
        val item = inviteRecap(invite, " a@example.com ")
        assertEquals(listOf("invite", "inv-1", "a@example.com", "users"), listOf(item.kind, item.id, item.label, item.route))
    }
}
