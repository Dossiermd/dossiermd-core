package com.dossiermd.ui

import android.content.ClipboardManager
import android.content.Context
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ReportScheduleCreate
import com.dossiermd.data.ReportScheduleCreated
import com.dossiermd.data.ReportScheduleOut
import com.google.gson.GsonBuilder
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.shadows.ShadowDialog

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class SharePasswordsTest {
    @get:Rule val compose = createComposeRule()

    @Test fun recipientComparisonMatchesWebNormalization() {
        assertEquals(comparableRecipient("smith@clinic.example.org"), comparableRecipient("Dr Smith <Smith@Clinic.example.org>"))
        assertEquals(comparableRecipient("recipient@bücher.example"), comparableRecipient("recipient@xn--bcher-kva.example"))
        assertEquals(comparableRecipient("recipient@bücher.example"), comparableRecipient("recipient@BÜCHER.example"))
        assertEquals(comparableRecipient("é@clinic.example.org"), comparableRecipient(" e\u0301@CLINIC.EXAMPLE.ORG "))
        assertEquals(comparableRecipient("recipient@faß.example"), comparableRecipient("recipient@xn--fa-hia.example"))
        assertEquals("bad address@", comparableRecipient("bad address@"))
        assertEquals("not-an-address", comparableRecipient("not-an-address"))
        assertEquals("@bücher.example", comparableRecipient("@bücher.example"))
    }

    @Test fun passwordAndLinkClipsAreSensitive() {
        val context = RuntimeEnvironment.getApplication()
        val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        copyShareText(context, "Password", "example-password", sensitive = true)
        assertEquals("example-password", clipboard.primaryClip!!.getItemAt(0).text.toString())
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
        // A share link is the capability (a sealed one carries its key in the fragment): sensitive too.
        copyShareLink(context, "Link", "https://example.test/report#token=t&k=key")
        assertEquals("https://example.test/report#token=t&k=key", clipboard.primaryClip!!.getItemAt(0).text.toString())
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
    }

    @Test fun linkCopySitesMarkTheClipSensitive() {
        val ui = java.io.File("src/main/java/com/dossiermd/ui")
        assertTrue(java.io.File(ui, "ShareLinkForm.kt").readText().contains("copyShareLink(context, \"Link\", url)"))
        assertTrue(java.io.File(ui, "PersonScreen.kt").readText()
            .contains("copy(\"report link\", url, \"Link copied\", sensitive = true)"))
    }

    @Test fun secretDisplaysCannotOfferAnUnmarkedSelectionClipboardRoute() {
        val ui = java.io.File("src/main/java/com/dossiermd/ui")
        val reports = java.io.File(ui, "ReportsScreen.kt").readText()
        val documentLink = java.io.File(ui, "ShareLinkForm.kt").readText()
        assertFalse(reports.contains("SelectionContainer"))
        assertFalse(documentLink.contains("SelectionContainer"))
        // These shared result rows and the recovery word grid already use plain Text.
        assertFalse(java.io.File(ui, "IntakeWizard.kt").readText().contains("SelectionContainer"))
        assertFalse(java.io.File(ui, "PersonScreen.kt").readText().contains("SelectionContainer"))
        assertFalse(java.io.File(ui, "RecoveryPhraseScreen.kt").readText().contains("SelectionContainer"))
        assertFalse(java.io.File(ui, "EmailInSettings.kt").readText().contains("SelectionContainer"))
        // Claim codes, connection codes and the account Secret Key: plain text beside a Copy button that marks the clip sensitive.
        for ((file, copy) in listOf(
            "ClaimGrantDialog.kt" to "copyShareText(context, \"Claim code\", grant.token, sensitive = true)",
            "ConnectionsScreen.kt" to "copyShareText(context, \"Connection code\", issued.code, sensitive = true)",
            "Screens.kt" to "copyShareText(appContext, \"Secret Key\", sk, sensitive = true)",
        )) {
            val source = java.io.File(ui, file).readText()
            assertFalse(file, source.contains("SelectionContainer"))
            assertTrue(file, source.contains(copy))
        }
        // Assistant tokens and the commands that hold them; the server address stays selectable.
        val assistants = java.io.File(ui, "AiAssistantsScreen.kt").readText()
        assertTrue(assistants.contains("if (sensitive) text() else SelectionContainer { text() }"))
        assertEquals(1, Regex("SelectionContainer \\{").findAll(assistants).count())
        for (label in listOf("TOKEN_LABEL, minted", "CLAUDE_CODE_LABEL, it", "CLAUDE_DESKTOP_LABEL, claudeDesktopConfig(endpointUrl, minted)")) {
            assertTrue(label, assistants.contains("CopyValueRow($label, sensitive = true)"))
        }
    }

    @Test fun recoveryPhraseClipUsesSensitiveFlag() {
        val context = RuntimeEnvironment.getApplication()
        copyShareText(context, "Recovery phrase", "alpha beta gamma", sensitive = true)
        val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        assertTrue(clipboard.primaryClipDescription!!.extras!!.getBoolean("android.content.extra.IS_SENSITIVE"))
    }

    @Config(sdk = [32])
    @Test fun passwordCopyWorksBeforeSensitiveFlagApi() {
        val context = RuntimeEnvironment.getApplication()
        copyShareText(context, "Password", "example-password", sensitive = true)
        val clipboard = context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager
        assertEquals("example-password", clipboard.primaryClip!!.getItemAt(0).text.toString())
    }

    @Test fun createdScheduleDecodesAndEncodesFlatScheduleWithNullablePassword() {
        val gson = GsonBuilder().serializeNulls().create()
        val json = """{"id":"s1","template_id":"t1","member_id":"m1","template_name":"Report","recipient_email":"recipient@example.test","cadence":"weekly","active":true,"password_set":false,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01","last_status":"Set a password to resume sending this schedule.","password":null}"""
        val created = gson.fromJson(json, ReportScheduleCreated::class.java)
        assertNull(created.password)
        assertEquals(false, created.schedule.password_set)
        assertFalse(gson.toJsonTree(created).asJsonObject["password_set"].asBoolean)
        assertEquals(gson.fromJson(json, ReportScheduleOut::class.java), created.schedule)
        val encoded = gson.toJsonTree(created).asJsonObject
        assertFalse(encoded.has("schedule"))
        assertEquals("s1", encoded["id"].asString)
        assertTrue(encoded["password"].isJsonNull)
        assertEquals("secret", gson.fromJson(json.replace("\"password\":null", "\"password\":\"secret\""), ReportScheduleCreated::class.java).password)
        assertFalse(ReportScheduleCreate("t1", "recipient@example.test", "weekly").shows_password)
    }

    @Test fun schedulePasswordMetadataDistinguishesTrueFalseAndOlderServers() {
        val gson = GsonBuilder().serializeNulls().create()
        val old = """{"id":"s1","template_id":"t1","member_id":"m1","template_name":"Report","recipient_email":"recipient@example.test","cadence":"weekly","active":true,"next_run_at":"2026-10-11T00:30:00Z","created_at":"2026-10-01","password":null}"""
        for (passwordSet in listOf(true, false, null)) {
            val json = if (passwordSet == null) old else old.dropLast(1) + ""","password_set":$passwordSet}"""
            val schedule = gson.fromJson(json, ReportScheduleOut::class.java)
            assertEquals(passwordSet, schedule.password_set)
            assertEquals(passwordSet == false, reportSchedulePaused(true, passwordSet))
            assertTrue(reportSchedulePaused(false, passwordSet))
            val created = gson.fromJson(json, ReportScheduleCreated::class.java)
            assertEquals(schedule, created.schedule)
            assertNull(created.password)
            assertEquals(created, gson.fromJson(gson.toJson(created), ReportScheduleCreated::class.java))
        }
    }

    @Test fun passwordDialogOnlyDoneCanDismissAndCopyResetsWithPassword() {
        var dismissed = 0
        val password = androidx.compose.runtime.mutableStateOf("first-password")
        compose.renderScreen { SchedulePasswordDialog(SchedulePassword(password.value, "recipient@example.test")) { dismissed++ } }
        compose.awaitText("first-password")
        compose.onNodeWithText("Copy password").performClick()
        compose.onNodeWithText("Password copied").assertExists()
        val dialog = requireNotNull(ShadowDialog.getLatestDialog())
        compose.runOnIdle {
            dialog.onBackPressed()
            val event = android.view.MotionEvent.obtain(0, 0, android.view.MotionEvent.ACTION_DOWN, -20f, -20f, 0)
            dialog.onTouchEvent(event)
            event.recycle()
        }
        compose.onNodeWithText("first-password").assertExists()
        assertEquals(0, dismissed)
        compose.runOnIdle { password.value = "second-password" }
        compose.awaitText("second-password")
        compose.onNodeWithText("Password copied").assertDoesNotExist()
        compose.onNodeWithText("Done").performClick()
        assertEquals(1, dismissed)
    }
    @Test fun knownOfflineRefusalBeforeSendIsDefiniteAndUsesExistingOfflineCopy() {
        val api = FakeApi()
        try {
            val raw = api.repository().rawApi
            val offline = com.dossiermd.data.offline.KnownOfflineApi.wrap(raw)
            OfflineState.markOffline(null)
            val failure = kotlinx.coroutines.runBlocking {
                runCatching { offline.createReportSchedule(FAMILY_ID, ReportScheduleCreate("t1", "recipient@example.test", "weekly"), "same-key") }.exceptionOrNull()
            }
            assertTrue(failure is com.dossiermd.data.offline.KnownOfflineException)
            assertFalse(passwordWriteOutcomeUnknown(requireNotNull(failure)))
            assertEquals(OFFLINE_WRITE_MESSAGE, friendlyWriteError(passwordWriteFailure(failure as Exception, SCHEDULE_CREATE_FAILED), SCHEDULE_CREATE_FAILED))
            assertTrue(api.requests.isEmpty())
        } finally { OfflineState.markOnline(); api.stop() }
    }

}
