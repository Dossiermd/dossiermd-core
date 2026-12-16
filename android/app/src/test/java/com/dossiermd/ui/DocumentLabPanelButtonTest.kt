package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.google.gson.Gson
import com.google.gson.JsonParser
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DocumentLabPanelButtonTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val path = "families/$FAMILY_ID/lab-panels"
    private val doc = DocumentOut("manual-fixture", "mem-1", filename = "Synthetic report.txt",
        content_type = "text/plain", document_type = "lab_report", document_date = "2026-09-01", scan_status = "clean")
    private val panel = LabPanelOut("saved-panel", "mem-1", document_id = doc.id,
        panel_type = "custom", panel_name = "Retained synthetic panel", collected_on = "2026-09-01")

    @Before fun setup() {
        OfflineState.markOnline()
        api = FakeApi().on("families/$FAMILY_ID/lab-catalog", Gson().toJson(LabCatalog()))
    }
    @After fun cleanup() { api.stop(); OfflineState.markOnline() }

    @Test fun serverDetailUsesSharedFallbackAndRetryKey() = failureRetry(503,
        """{"detail":"Synthetic server diagnostic"}""", KEYED_WRITE_UNKNOWN)
    @Test fun missingDetailUsesSharedFallbackAndRetryKey() = failureRetry(503,
        "{}", KEYED_WRITE_UNKNOWN)
    @Test fun json422KeepsItsReasonAndDraftForRetry() = failureRetry(422,
        """{"detail":"Synthetic validation reason"}""", "Synthetic validation reason")
    @Test fun readOnlyRefusalKeepsItsMessageAndDraftForRetry() = failureRetry(403,
        """{"detail":"read-only access — needs member role or higher"}""", VIEW_ONLY_MESSAGE)
    @Test fun encodingFailureUsesSharedFallbackAndRetryKey() = failureRetry(503,
        "{}", KEYED_WRITE_UNKNOWN, encoding = true)

    @Test fun directLeafRequiresPublicServableDocumentAndDocumentLabWriteAuthority() {
        val currentDoc = androidx.compose.runtime.mutableStateOf(doc.copy(exclude_from_processing = true))
        val currentSession = androidx.compose.runtime.mutableStateOf(testSession())
        val repo = api.repository()
        compose.renderScreen { DocumentLabPanelButton(repo, currentSession.value, currentDoc.value) }
        for (blocked in listOf(doc.copy(exclude_from_processing = true), doc.copy(scan_status = "pending"), doc.copy(scan_status = "blocked"))) {
            compose.runOnIdle { currentDoc.value = blocked }
            compose.onNodeWithText("Add lab results by hand").assertDoesNotExist()
            compose.onNodeWithText("Save results").assertDoesNotExist()
        }
        for (blocked in listOf(testSession(role = "viewer"), testSession(featureFlags = TEST_FEATURE_FLAGS + ("documents" to false)), testSession(featureFlags = TEST_FEATURE_FLAGS + ("labs" to false)))) {
            compose.runOnIdle { currentDoc.value = doc; currentSession.value = blocked }
            compose.onNodeWithText("Add lab results by hand").assertDoesNotExist()
        }
        assertEquals(0, api.requests.count { it == "GET families/$FAMILY_ID/lab-catalog" })
        assertTrue(api.requests.none { it.startsWith("POST ") })
        compose.runOnIdle { currentSession.value = testSession() }
        compose.onNodeWithText("Add lab results by hand").assertExists()
    }

    @Test fun retainedOpenCannotSurvivePrivateSourceOrSourceIdentityRetirement() {
        val currentDoc = androidx.compose.runtime.mutableStateOf(doc)
        val repo = api.repository()
        compose.renderScreen { DocumentLabPanelButton(repo, testSession(), currentDoc.value) }
        val beforePrivate = compose.onNodeWithText("Add lab results by hand").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { currentDoc.value = doc.copy(exclude_from_processing = true) }
        compose.onNodeWithText("Add lab results by hand").assertDoesNotExist()
        compose.runOnIdle { currentDoc.value = doc }
        compose.onNodeWithText("Add lab results by hand").assertExists()
        compose.runOnIdle { beforePrivate.invoke() }
        compose.onNodeWithText("Save results").assertDoesNotExist()
        val beforeSwitch = compose.onNodeWithText("Add lab results by hand").fetchSemanticsNode().retainedOnClick()
        compose.runOnIdle { currentDoc.value = doc.copy(id = "second-document") }
        compose.onNodeWithText("Add lab results by hand").assertExists()
        compose.runOnIdle { beforeSwitch.invoke() }
        compose.onNodeWithText("Save results").assertDoesNotExist()
        assertEquals(0, api.requests.count { it == "GET families/$FAMILY_ID/lab-catalog" })
        assertTrue(api.requests.none { it.startsWith("POST ") })
    }

    private fun failureRetry(status: Int, body: String, message: String, encoding: Boolean = false) {
        api.onMethod(path, "POST", body, status)
        val repo = api.repository()
        val real = repo.rawApi
        val keys = mutableListOf<String?>()
        repo.rebindApi(object : ApiService by real {
            // The retained attempt dispatches its frozen bytes, so this is the overload that is called.
            override suspend fun createLabPanel(familyId: String, body: okhttp3.RequestBody, idempotencyKey: String?): LabPanelOut {
                keys.add(idempotencyKey)
                if (encoding && keys.size == 1) throw IllegalArgumentException("Synthetic encoding diagnostic")
                return real.createLabPanel(familyId, body, idempotencyKey)
            }
        })
        var saved: LabPanelOut? = null
        compose.renderScreen { DocumentLabPanelButton(repo, testSession(), doc) { saved = it } }
        compose.waitForIdle()
        compose.onNodeWithText("Add lab results by hand").performClick()
        compose.awaitText("Save results")
        compose.onNodeWithText("Analyte name").performScrollTo().performTextInput("Synthetic marker")
        compose.onNodeWithText("Value", substring = false).performScrollTo().performTextInput("2.5")
        compose.onNodeWithText("Panel name", substring = false).performScrollTo().performTextReplacement(panel.panel_name)
        compose.onNodeWithText("Notes (optional)").performScrollTo().performTextReplacement("Retained synthetic notes")
        compose.onNodeWithText("Save results").performClick()
        compose.awaitText(message)
        compose.onNodeWithText(panel.panel_name).assertExists()
        compose.onNodeWithText("2.5", substring = false).assertExists()
        compose.onNodeWithText("Retained synthetic notes").assertExists()
        val unknown = status != 422
        // An unknown outcome freezes the form on the sent bytes (Retry is the way on); a refusal leaves it editable.
        if (unknown) compose.onNodeWithText("Save results").assertIsNotEnabled() else compose.onNodeWithText("Save results").assertIsEnabled()
        compose.runOnIdle { assertNull(saved) }

        api.onMethod(path, "POST", Gson().toJson(panel), 201)
        if (unknown) compose.retryUnknownWrite() else compose.onNodeWithText("Save results").performClick()
        compose.waitUntil(10_000) { compose.onAllNodesWithText("Save results").fetchSemanticsNodes().isEmpty() }
        compose.runOnIdle { assertEquals(panel, saved) }
        assertEquals(2, keys.size)
        assertTrue(keys.all { !it.isNullOrBlank() })
        assertEquals(keys[0], keys[1])
        assertEquals(keys.first(), api.assertOneCreateKey(path, sends = if (encoding) 1 else 2))
        val writes = api.requestBodies.filter { it.first == "POST" && it.second == path }
        assertEquals(if (encoding) 1 else 2, writes.size)
        writes.forEach { (_, _, json) ->
            val sent = JsonParser.parseString(json).asJsonObject
            assertEquals(doc.id, sent["document_id"].asString)
            assertEquals(doc.member_id, sent["member_id"].asString)
            assertEquals(doc.document_date, sent["collected_on"].asString)
            assertEquals(panel.panel_name, sent["panel_name"].asString)
            assertEquals("Retained synthetic notes", sent["notes"].asString)
            assertEquals(2.5, sent["results"].asJsonArray[0].asJsonObject["value"].asDouble, 0.0)
        }
    }
}
