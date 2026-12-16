package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import org.junit.*
import org.junit.runner.RunWith
import org.junit.rules.TemporaryFolder
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import javax.crypto.spec.SecretKeySpec

/** Twins: web PrivateDocumentProcessing.test.tsx ↔ iOS PrivateDocumentProcessingTests.
 * Real Retrofit JSON failures, plus the actual review screen. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PrivateDocumentProcessingTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    private lateinit var repo: DossierMDRepository
    private lateinit var vault: OfflineVault
    private val base = "families/$FAMILY_ID"
    private val path = "$base/documents/review-fixture"
    private val privateBody = """{"detail":{"code":"private_source","message":"Untrusted server copy"}}"""
    private val privateMessage = "This document contains private information and cannot be processed."
    private val extraction = """{"member_id":"mem-1","text_preview":"Previous private text","candidates":[{"metric_type":"weight","value":71,"unit":"kg","label":"Weight","context":"Previous private context","source":"regex","confidence":0.9}]}"""
    private val labs = """{"member_id":"mem-1","panel_type_guess":"custom","collected_on":null,"candidates":[{"analyte":"hba1c","analyte_label":"HbA1c","label":"HbA1c","value":42,"unit":"mmol/mol","context":"Previous lab context","source":"regex","confidence":1.0}]}"""
    private val capture = OfflineQueue.PendingWrite("unrelated-capture-key", "measurement", FAMILY_ID, "measurements", "{}", 1)

    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        val doc = """{"id":"review-fixture","member_id":"mem-1","filename":"Clinic.pdf","content_type":"application/pdf","scan_status":"clean","document_type":"lab","document_date":"2026-09-01","size_bytes":4096,"linked_record_ids":[],"tags":[],"exclude_from_processing":false}"""
        api = FakeApi().on("$base/documents", "[$doc]").on(path, doc)
            .on("$base/lab-panels", "[]")
            .on("$base/lab-catalog", """{"analytes":[],"panels":[]}""")
            .on("$path/extract", extraction).on("$path/lab-extract", labs)
        vault = OfflineVault(temp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, "retained", "untouched")
        repo = api.repository(vault)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("access", "refresh"))
            vault.queue("user-1").enqueue(capture)
        }
    }
    @After fun teardown() {
        compose.runSessionIo { stopSessionWorkers(repo); repo.tokens.clear() }
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }
    private fun render() {
        compose.renderScreen { ParseDocumentScreen(repo, testSession(), "review-fixture") }
    }
    private fun assertRefused() {
        compose.awaitText(privateMessage)
        compose.onNodeWithText("Previous private context", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Previous private text", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Review 1 lab result").assertDoesNotExist()
        compose.onAllNodes(isDialog()).assertCountEquals(0)
        compose.onNodeWithText("Import 0 readings").assertIsNotEnabled()
        compose.onNodeWithText("No results recognised", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Retry extraction").assertDoesNotExist()
        compose.onNodeWithContentDescription("Document actions").performClick()
        compose.onNodeWithText("View original document").assertIsEnabled()
        Assert.assertEquals("mem-1", ActivePerson.memberId)
        Assert.assertEquals("untouched", vault.read("user-1", FAMILY_ID, "retained")?.first)
        compose.runSessionIo { Assert.assertEquals(listOf(capture), vault.queue("user-1").snapshot()) }
        compose.runSessionIo { Assert.assertTrue(repo.tokens.hasSession()) }
        Assert.assertTrue(api.requests.none { it.startsWith("PATCH ") || it.endsWith("/measurements") || it.contains("/auth/refresh") })
    }

    @Test fun automaticReadingRefusalIsTerminal() {
        api.on("$path/extract", privateBody, 409)
        render()
        assertRefused()
        Assert.assertEquals(1, api.requests.count { it == "POST $path/extract" })
        Assert.assertEquals(0, api.requests.count { it == "POST $path/lab-extract" })
    }
    @Test fun automaticLabRefusalClearsPreviouslyExtractedReadings() {
        api.on("$path/lab-extract", privateBody, 409)
        render()
        assertRefused()
        Assert.assertEquals(1, api.requests.count { it == "POST $path/lab-extract" })
    }
    @Test fun explicitLabRefusalClearsCandidatesWithoutTouchingUnrelatedCaptures() {
        render()
        compose.awaitText("Import 1 reading")
        compose.awaitText("Review 1 lab result")
        api.on("$path/lab-extract", privateBody, 409)
        compose.onNodeWithText("Extract lab results").performScrollTo().performClick()
        assertRefused()
        Assert.assertEquals(2, api.requests.count { it == "POST $path/lab-extract" })
    }
    @Test fun allowedAutomaticAndExplicitReviewStillWork() {
        render()
        compose.awaitText("Import 1 reading")
        compose.awaitText("Review 1 lab result")
        compose.onNodeWithText("Extract lab results").performScrollTo().performClick()
        compose.waitUntil(10_000) { compose.onAllNodes(isDialog()).fetchSemanticsNodes().isNotEmpty() }
        Assert.assertTrue(api.requests.none { it.startsWith("PATCH ") || it.endsWith("/measurements") })
    }
    @Test fun bothHttpRoutesKeepUnrelatedErrorsSeparate() {
        compose.runSessionIo {
            for (route in listOf("extract", "lab-extract")) {
                for ((status, code) in listOf(409 to "private_source", 409 to "other_conflict", 404 to "private_source", 422 to "private_source")) {
                    api.on("$path/$route", """{"detail":{"code":"$code","message":"Other private_source reason"}}""", status)
                    val error = runCatching {
                        if (route == "extract") repo.api.extractDocument(FAMILY_ID, "review-fixture", "dmy")
                        else repo.api.labExtractDocument(FAMILY_ID, "review-fixture", "dmy")
                    }.exceptionOrNull()!!
                    Assert.assertFalse(com.dossiermd.data.offline.OfflinePolicy.isSessionRejected(error))
                    Assert.assertEquals(if (status == 409 && code == "private_source") privateMessage else null, privateProcessingMessage(error))
                    // Detection must leave the error body available to the ordinary mapper.
                    Assert.assertEquals(if (status == 409 && code == "private_source") "This item contains private information and cannot be shared." else "Other private_source reason", friendlyWriteError(error, "Fallback"))
                }
            }
        }
    }
}
