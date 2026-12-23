package com.dossiermd.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SecretClipboardCallsitesTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID/members/mem-1"
    private val clipboard get() = RuntimeEnvironment.getApplication().getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
    @Before fun setup() { api = FakeApi() }
    @After fun cleanup() { api.stop() }
    private fun assertClip(value: String, sensitive: Boolean) {
        assertEquals(value, clipboard.primaryClip!!.getItemAt(0).text.toString())
        assertEquals(sensitive, clipboard.primaryClipDescription!!.extras?.getBoolean("android.content.extra.IS_SENSITIVE") == true)
    }

    @Test fun apiKeyDialogCopiesASensitiveNonSelectableKey() {
        val token = "dmk_shown_once_1234"
        api.on("me/api-tokens", "[]")
            .on("me/api-tokens/scopes", "[]")
            .on("auth/2fa/status", """{"enabled":false}""")
            .onMethod("me/api-tokens", "POST", """{"id":"key-1","name":"Home dashboard","family_id":"$FAMILY_ID","scopes":["measurements:read"],"read_only":true,"last_four":"1234","token":"$token","created_at":"2026-10-12T09:00:00Z"}""")
        val repo = api.repository()
        val selectionControl = androidx.compose.runtime.mutableStateOf(true)
        fun exposesSelectableText(text: String) = compose.onNodeWithText(text).fetchSemanticsNode()
            .layoutInfo.getModifierInfo().any {
                it.modifier.javaClass.name == "androidx.compose.foundation.text.modifiers.SelectableTextAnnotatedStringElement"
            }
        compose.renderScreen(heightDp = 900) {
            if (selectionControl.value) {
                androidx.compose.foundation.text.selection.SelectionContainer {
                    androidx.compose.material3.Text("Selection control")
                }
            } else StandaloneApiKeysScreen(repo, testSession())
        }
        // A Compose upgrade must not make the private modifier-name check pass vacuously.
        assertTrue("SelectionContainer must expose a selectable text modifier", exposesSelectableText("Selection control"))
        compose.runOnIdle { selectionControl.value = false }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithText("Create API key").performClick()
        compose.awaitText("Current password")
        compose.onNodeWithText("Name", substring = false).performTextInput("Home dashboard")
        compose.onNodeWithText("Current password", substring = false).performScrollTo().performTextInput("current-password")
        compose.waitUntil { compose.onAllNodes(hasText("Create key") and isEnabled()).fetchSemanticsNodes().isNotEmpty() }
        compose.onNodeWithText("Create key").performClick()
        compose.awaitText(token)
        compose.onNodeWithText("Copy API key").performClick()
        assertClip(token, sensitive = true)
        compose.onNodeWithText("API key copied").assertExists()
        // Fail before long-press: Robolectric's magnifier can crash for selectable text.
        assertFalse("Shown-once API key must not expose selectable text", exposesSelectableText(token))
        compose.onNodeWithText(token).performTouchInput { longClick() }
        compose.onAllNodes(isPopup()).assertCountEquals(0)
        compose.onNodeWithText("Copy", substring = false).assertDoesNotExist()
    }

    @Test fun intakePasswordAndItsLinkAreBothCopiedAsSensitive() {
        api.onMethod("$base/intake-links", "POST", """{"id":"link","member_id":"mem-1","url":"https://example.test/intake","password":"intake-secret","password_protected":true,"max_uses":1,"expires_at":"2026-12-01","created_at":"2026-10-11"}""")
        val repo = api.repository()
        compose.renderScreen { SendIntakeLinkDialog(repo, FAMILY_ID, "mem-1", "Robert", {}) }
        compose.awaitText("Create link")
        compose.onNodeWithText("Create link").performClick()
        compose.awaitText("intake-secret")
        compose.onNodeWithText("intake-secret").performScrollTo().performClick()
        assertClip("intake-secret", sensitive = true)
        compose.onNodeWithText("https://example.test/intake").performScrollTo().performClick()
        assertClip("https://example.test/intake", sensitive = true)
    }

    // ADR-0061: a share link is the capability (a sealed one carries its key in the fragment), so
    // the link is marked sensitive like the password (`copyShareLink`, SharePasswordsTest).
    @Test fun sharedReportLinkMarksSecretAndItsLinkSensitive() {
        val link = com.google.gson.Gson().fromJson(
            """{"id":"link","url":"https://example.test/shared-report","password":"shared-secret","password_protected":true,"max_uses":1,"expires_at":"2026-12-01","created_at":"2026-10-11"}""",
            com.dossiermd.data.ReportLinkOut::class.java,
        )
        compose.renderScreen { androidx.compose.foundation.layout.Column { CreatedReportLink(link, chooserTitle = "Share hub link") } }
        compose.onNodeWithText("shared-secret").performClick()
        assertClip("shared-secret", sensitive = true)
        compose.onNodeWithText("https://example.test/shared-report").performClick()
        assertClip("https://example.test/shared-report", sensitive = true)
    }

    @Config(qualifiers = "w360dp-h800dp")
    @Test fun createdReportLinkIsShownInFullAtPhoneWidth() {
        val url = "https://app.example.test/share#token=" + "a1B2c3D4".repeat(12)
        val link = com.google.gson.Gson().fromJson(
            """{"id":"link","url":"$url","password_protected":false,"expires_at":"2026-12-01","created_at":"2026-10-11"}""",
            com.dossiermd.data.ReportLinkOut::class.java,
        )
        compose.renderScreen { androidx.compose.foundation.layout.Column { CreatedReportLink(link, chooserTitle = "Share report link") } }
        val layouts = mutableListOf<androidx.compose.ui.text.TextLayoutResult>()
        compose.onNodeWithText(url, useUnmergedTree = true)
            .performSemanticsAction(androidx.compose.ui.semantics.SemanticsActions.GetTextLayoutResult) { it(layouts) }
        val layout = layouts.single()
        assertTrue("wraps", layout.lineCount > 1)
        assertFalse("no ellipsis", layout.isLineEllipsized(layout.lineCount - 1))
        assertEquals(url.length, layout.getLineEnd(layout.lineCount - 1))
    }

    // The person, document and hub shares are ONE DoctorSharingFlow; its show-once result
    // is the shared CreatedReportLink (pinned above), and neither former owner keeps a copy.
    @Test fun doctorSharingFlowUsesTheSharedReportLinkClipboardPolicy() {
        val source = java.io.File("src/main/java/com/dossiermd/ui/DoctorSharingFlow.kt").readText()
        assertTrue(source.contains("CreatedReportLink(link, chooserTitle = if (hubOnly) \"Share hub link\" else \"Share report link\")"))
        assertFalse(source.contains("setPrimaryClip"))
        val hub = java.io.File("src/main/java/com/dossiermd/ui/HubShare.kt").readText()
        assertFalse(hub.contains("CreatedReportLink("))
        assertFalse(hub.contains("setPrimaryClip"))
        val person = java.io.File("src/main/java/com/dossiermd/ui/PersonScreen.kt").readText()
        assertFalse(person.contains("CreatedReportLink(it"))
        assertFalse(person.contains("fun ReportLinkDialog("))
    }
}
