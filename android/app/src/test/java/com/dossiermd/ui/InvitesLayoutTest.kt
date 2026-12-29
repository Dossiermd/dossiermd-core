package com.dossiermd.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.InvitationOut
import org.junit.Assert.assertEquals
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class InvitesLayoutTest {
    @get:Rule val compose = createComposeRule()

    @Test fun longInviteOnAPhoneKeepsTheCopyActionVisibleAndCopiesTheFullLink() {
        val token = "a".repeat(200)
        val invite = InvitationOut(
            id = "i1", family_id = "f1", email = "robin".repeat(30) + "@example.com",
            role = "member", status = "pending", created_at = "2026-10-14", expires_at = "2026-10-21",
            token = token, email_delivery = "not_configured",
        )
        compose.renderScreen(widthDp = 320, heightDp = 900) { InviteLinkResult(invite, "Robin") }
        compose.onNodeWithText("Copy link").assertIsDisplayed().performClick()
        val clipboard = RuntimeEnvironment.getApplication().getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        assertEquals(invitationLink(token), clipboard.primaryClip!!.getItemAt(0).text.toString())
    }

    @Test fun aResentHandoverCopiesTheLinkWithItsKeyAndSaysTheEmailHasNoLink() {
        val invite = InvitationOut(
            id = "i1", family_id = "f1", email = "robin@example.com", kind = "graduation",
            role = "owner", status = "pending", created_at = "2026-10-14", expires_at = "2026-10-21",
            token = "tok", link_key = "key", email_delivery = "sent",
        )
        compose.renderScreen(widthDp = 320, heightDp = 900) { InviteLinkResult(invite) }
        compose.onNodeWithText("The email doesn't contain the link", substring = true).assertIsDisplayed()
        compose.onNodeWithText("Copy link").performClick()
        val clipboard = RuntimeEnvironment.getApplication().getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        assertEquals("${invitationLink("tok")}&gk=key", clipboard.primaryClip!!.getItemAt(0).text.toString())
    }
}
