package com.dossiermd.ui

import com.dossiermd.data.InvitationOut
import com.google.gson.Gson
import org.junit.Assert.assertEquals
import org.junit.Test

class InvitesTest {
    @Test fun inboxProofCopyMatchesWeb() {
        assertEquals("They'll need a code sent to the invited email address before they can accept.", inviteInboxRequirement())
        assertEquals("Check robin@example.com for a 6-digit code. Use the newest code you've received. Delivery may be delayed or limited.", inviteProofSentCopy("robin@example.com"))
    }

    @Test fun giveLoginExplanationMatchesWeb() {
        assertEquals("We'll email Robin an invite to set up their own login.", giveLoginIntro("Robin"))
        assertEquals(
            "Invite Robin to set up their own login. Email isn't set up here, so you'll get a link to share with them.",
            giveLoginIntro("Robin", emailConfigured = false),
        )
        assertEquals("Everyone in your family can see and change each other's records, except private journals. For more privacy, Robin can start their own family and connect it to yours.", familyAccessNote("Robin"))
    }

    @Test fun deliveryCopyMatchesWebAndNeverClaimsAnUnsentEmail() {
        val email = "robin@example.com"
        assertEquals("We've sent an invite email to $email. You can also copy the link and share it with Robin.", inviteDeliveryMessage("sent", "Robin", email))
        assertEquals("We couldn't send the invite email to $email. Copy the link and share it with Robin.", inviteDeliveryMessage("failed", "Robin", email))
        assertEquals("No email was sent to $email. Copy the link and share it with Robin.", inviteDeliveryMessage("not_configured", "Robin", email))
        assertEquals("Copy the link and share it with them.", inviteDeliveryMessage(null, null, email))
        assertEquals(
            "We've emailed $email to expect a link from you. The email doesn't contain the link, so copy it and send it to Robin yourself.",
            inviteDeliveryMessage("sent", "Robin", email, handover = true),
        )
        assertEquals("The invite for $email was already created. Use Resend under Users for a fresh link.", inviteReplayMessage(email))
    }

    // Tests/fixtures/capability_links_v1.json ↔ web invites.test.ts ↔ iOS InvitesTests.swift.
    @Test fun capabilityLinksMatchTheSharedFixture() {
        val fixture = com.google.gson.JsonParser.parseReader(
            javaClass.getResourceAsStream("/capability_links_v1.json")!!.reader(),
        ).asJsonObject
        val invitePath = fixture["landings"].asJsonObject["invite"].asString
        for (row in fixture["fragments"].asJsonArray) {
            val token = row.asJsonObject["token"].asString
            val fragment = row.asJsonObject["fragment"].asString
            assertEquals(token, fragment, capabilityFragment(token))
            assertEquals("https://app.example.com$invitePath#$fragment", invitationLink(token, "https://app.example.com"))
        }
        for (row in fixture["handover_fragments"].asJsonArray) {
            val fields = row.asJsonObject
            assertEquals(
                "https://app.example.com$invitePath#${fields["fragment"].asString}",
                invitationLink(fields["token"].asString, "https://app.example.com", fields["link_key"].asString),
            )
        }
        // The token never reaches a path or query: nothing before the fragment carries it.
        val link = invitationLink("secret-token", "https://app.example.com")
        assertEquals("https://app.example.com/accept-invite", link.substringBefore('#'))
    }

    @Test fun invitationReadsTheEmailOutcome() {
        val json = """{"id":"i1","family_id":"f1","email":"robin@example.com","role":"member","status":"pending","created_at":"2026-10-14","expires_at":"2026-10-21","email_delivery":"failed","kind":"graduation"}"""
        assertEquals("graduation", Gson().fromJson(json, InvitationOut::class.java).kind)
        assertEquals("failed", Gson().fromJson(json, InvitationOut::class.java).email_delivery)
    }
}
