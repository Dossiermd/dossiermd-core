package com.dossiermd.ui

import org.junit.Assert.*
import org.junit.Test

class PendingMembershipTest {
    @Test fun onlyTheUnverifiedPendingAccountCanOpenEmailVerification() {
        for (role in listOf("owner", "admin")) {
            assertTrue(canVerifyPendingRoleEmail(role, "unverified", true))
            assertFalse(canVerifyPendingRoleEmail(role, "unverified", false))
            for (status in listOf("verified", "unchecked", null)) assertFalse(canVerifyPendingRoleEmail(role, status, true))
        }
        for (role in listOf(null, "viewer", "member")) assertFalse(canVerifyPendingRoleEmail(role, "unverified", true))
    }

    @Test fun pendingPrivilegesRequireAnOwner() {
        for ((role, label) in listOf("owner" to "Owner", "admin" to "Admin")) {
            assertEquals("Invited as $label — waiting for an owner to confirm", pendingRoleNote(role))
            assertTrue(canResolvePendingRole("owner", role))
            for (actor in listOf("admin", "member", "viewer")) assertFalse(canResolvePendingRole(actor, role))
        }
        for (role in listOf(null, "member", "viewer")) {
            assertNull(pendingRoleNote(role))
            assertFalse(canResolvePendingRole("owner", role))
        }
    }
    @Test fun emailVerificationCopyAndConfirmationGate() {
        for (role in listOf("owner", "admin")) {
            assertEquals("Verify your email address so an owner can confirm it.", pendingRoleEmailNote(role, "unverified", true, "owner"))
            assertEquals("Email not verified yet. They need to verify it before you can confirm.", pendingRoleEmailNote(role, "unverified", false, "owner"))
            for (actor in listOf("admin", "member", "viewer", null)) {
                assertEquals("Email not verified yet.", pendingRoleEmailNote(role, "unverified", false, actor))
                assertEquals("Verify your email address so an owner can confirm it.", pendingRoleEmailNote(role, "unverified", true, actor))
            }
            assertFalse(canConfirmPendingRole("owner", role, "unverified"))
            assertTrue(canResolvePendingRole("owner", role)) // Decline remains enabled.
            for (status in listOf("verified", "unchecked", null)) {
                assertNull(pendingRoleEmailNote(role, status, true, "owner"))
                assertTrue(canConfirmPendingRole("owner", role, status))
            }
            for (actor in listOf("admin", "member", "viewer", null)) assertFalse(canConfirmPendingRole(actor, role, "verified"))
        }
        for (role in listOf(null, "member", "viewer")) {
            assertNull(pendingRoleEmailNote(role, "unverified", true, "owner"))
            assertNull(pendingRoleEmailNote(role, "unverified", false, "owner"))
            assertFalse(canConfirmPendingRole("owner", role, "verified"))
        }
    }

    @Test fun emailUnverifiedRefusalUsesTheRowCopy() {
        val body = """{"detail":{"code":"email_unverified","message":"They need to verify their email address before you can confirm this role."}}"""
        assertEquals("Email not verified yet. They need to verify it before you can confirm.", pendingRoleError(409, body))
        assertNull(pendingRoleError(422, body))
        assertNull(pendingRoleError(409, """{"detail":{"code":"other"}}"""))
        assertNull(pendingRoleError(409, "<html>Unavailable</html>"))
    }

    @Test fun olderServersDecodeWithoutMembershipMetadata() {
        val gson = com.google.gson.Gson()
        val old = """{"user_id":"user","email":"person@example.com","display_name":"Person","role":"viewer"}"""
        assertNull(gson.fromJson(old, com.dossiermd.data.MembershipOut::class.java).email_status)
        val new = """{"user_id":"user","email":"person@example.com","display_name":"Person","role":"viewer","pending_role":"admin","email_status":"unverified"}"""
        assertEquals("unverified", gson.fromJson(new, com.dossiermd.data.MembershipOut::class.java).email_status)
    }

}
