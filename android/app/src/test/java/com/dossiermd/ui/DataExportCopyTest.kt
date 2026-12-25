package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.UsageOut
import com.google.gson.Gson
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

// Same four HTTP/client states as web DataExportPage.test.tsx ↔ iOS DataExportCopyTests.
internal fun portabilityUsageStates(): List<UsageOut> {
    val base = Gson().fromJson("""{"members_used":2,"member_seats":3,"users_used":1,"user_seats":2,"storage_used_bytes":1024,"storage_quota_bytes":1000000,"preferred_taxonomy":"icd10","billing_enabled":false,"archive_import_enabled":false,"plan":"free","plan_status":"none","plan_summary":{"mode":"early_access","display_name":"Early access","included_features":[],"excluded_features":[],"upgrade_available":false,"manage_available":false}}""", UsageOut::class.java)
    val free = base.copy(billing_enabled = true, plan_summary = base.plan_summary!!.copy(mode = "billing", display_name = "Free plan"))
    return listOf(base, free, free.copy(plan = "family", plan_status = "active", plan_summary = free.plan_summary!!.copy(display_name = "Family plan", manage_available = true)), free.copy(plan_status = "canceled", member_seats = 0, user_seats = 0, storage_quota_bytes = 0, plan_summary = free.plan_summary!!.copy(upgrade_available = true)))
}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class DataExportCopyTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    @Before fun setup() { api = FakeApi().on("families/$FAMILY_ID/exports", "[]").on("auth/2fa/status", """{"enabled":false}""") }
    @After fun teardown() { api.stop() }
    @Test fun earlyAccess() = checkState(0)
    @Test fun free() = checkState(1)
    @Test fun family() = checkState(2)
    @Test fun downgradedOverAllQuotas() = checkState(3)
    private fun checkState(index: Int) {
        val vm = testViewModel(api.repository())
        compose.renderScreen { DataExportScreen(vm, testSession(role = "owner").copy(usage = portabilityUsageStates()[index])) }
        compose.onNodeWithText("Download my archive").assertIsNotEnabled()
        compose.onNodeWithText("Tick the box above to download.").assertExists()
        compose.onNode(hasText("This archive is not encrypted", substring = true) and isToggleable()).performScrollTo().performClick()
        compose.onNodeWithText("Download my archive").assertIsEnabled()
        compose.onNodeWithText("Download encrypted backup").assertIsEnabled()
        compose.onNodeWithText("An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.").assertExists()
        compose.onNodeWithText("Import archive (.zip or .enc)").assertDoesNotExist()
        // ExpandSection includes its disclosure arrow in the text node.
        val advanced = compose.onNode(hasText("Advanced — JSON and FHIR", substring = true) and hasClickAction())
        advanced.performScrollTo().assertIsDisplayed().performClick()
        advanced.assert(SemanticsMatcher.expectValue(androidx.compose.ui.semantics.SemanticsProperties.StateDescription, "Expanded"))
        compose.onNodeWithText("JSON includes people, relationships, medical records and document metadata, without original file bytes.").assertExists()
        compose.onNodeWithText("FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.").assertExists()
        // The actual backup button opens the recent-auth prompt; cancelling releases no bytes.
        compose.onNodeWithText("Download encrypted backup").performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.countOf(RECENT_AUTH_TITLE) > 0 }
        compose.onNodeWithContentDescription("Cancel").performScrollTo().performClick()
        compose.awaitUiWithFrames { compose.countOf(RECENT_AUTH_TITLE) == 0 }
        assertTrue(api.requests.none { it.contains("/billing") || it == "GET families/$FAMILY_ID/backup" })
    }
}
