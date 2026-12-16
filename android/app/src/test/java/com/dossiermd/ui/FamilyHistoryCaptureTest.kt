package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Add a relative from the real family-history screen — one atomic member POST, then the
 *  canonical record form for their condition, a condition failure retried alone under its own key.
 *  Twins: web `FamilyHistoryCapture.test.tsx`, iOS `FamilyHistoryCaptureTests.swift`. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class FamilyHistoryCaptureTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"

    @Before fun setup() {
        OfflineState.markOnline()
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
            .edit().putBoolean("managed_person_ack", true).commit()
        api = FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[{"id":"mem-1","display_name":"Robert","is_self":true,"degree":0,"generation":0}],"edges":[]}""")
            .on("$base/tree/connected", """{"root_logical_id":"mem-1","units":[],"nodes":[],"edges":[]}""")
            .on("$base/records", "[]")
            .on("$base/family-history", """{"entries":[]}""")
            .on("$base/usage", """{"default_private":false}""")
            .on("$base/condition-catalog", """{"concepts":[]}""")
            .onMethod("$base/members", "POST", """{"id":"mem-9","display_name":"Tom Ellison"}""", statusCode = 201)
    }
    @After fun teardown() {
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0).edit().clear().commit()
        api.stop()
    }

    private fun open(theme: ThemeMode = ThemeMode.LIGHT, font: Float = 1f) {
        val repo = api.repository()
        compose.renderScreen(theme = theme, fontScale = font) { FamilyHistoryScreen(repo, testSession()) }
        compose.awaitText("Add a relative")
        compose.waitUntilShowing(20_000) { compose.countOf("Loading family records") == 0 }
        compose.onNodeWithText("Add a relative").performClick()
        compose.awaitText("Save relative")
    }
    private fun choose(label: String) {
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        // The no-edge choice sits after the twelve relationships; reach it through the picker's search.
        if (label == NO_RELATIONSHIP_LABEL) compose.onNodeWithText("Search").performTextInput("No rel")
        compose.onNodeWithText(label).performClick()
    }
    private fun saveRelative(name: String = "Tom Ellison", relation: String = "Father") {
        choose(relation)
        compose.onNodeWithText("Full name").performTextReplacement(name)
        compose.onNodeWithText("Unknown").performScrollTo().performClick()
        compose.onNodeWithText("Save relative").assertIsEnabled().performClick()
        compose.awaitText("Relevant to blood relatives")
    }
    private fun posts(path: String) = api.requests.count { it == "POST $path" }
    private fun bodies(path: String) = api.requestBodies.filter { it.first == "POST" && it.second == path }
        .map { JsonParser.parseString(it.third).asJsonObject }
    private fun keys(path: String) = api.requestIdempotencyKeys.filter { it.first == path }.map { it.second }

    @Test fun relationshipIsChosenNeverDefaulted() {
        open()
        compose.onNodeWithText("Choose relationship").assertExists()
        compose.onNodeWithText("Save relative").assertIsNotEnabled()
        compose.captureDialog("family-history-capture-choose-relationship-light")
        Assert.assertEquals(0, posts("$base/members"))
    }

    @Test fun savedRelativeConditionFailureRetriesOnlyTheCondition() {
        api.onMethod("$base/records", "POST", "{}", statusCode = 503)
        open(font = 2f)
        saveRelative()
        // ONE member POST carrying the relationship to the subject; no edge request.
        Assert.assertEquals(1, posts("$base/members"))
        Assert.assertEquals(0, posts("$base/relationships"))
        val member = bodies("$base/members").single()
        Assert.assertEquals("mem-1", member["relationship"].asJsonObject["other_member_id"].asString)
        Assert.assertEquals("parent", member["relationship"].asJsonObject["relation_type"].asString)
        Assert.assertFalse("an unknown birth invents no date", member.has("birth_date") || member.has("birth_year"))
        // Stage 2: the canonical record form, relevant to blood relatives by default.
        compose.onNodeWithContentDescription("Relevant to blood relatives").assertIsOn()
        compose.onNodeWithText("Title").performTextReplacement("Hypertension")
        compose.onNodeWithText("Approximate age").performScrollTo().performClick()
        compose.waitUntilShowing(10_000) { compose.onAllNodesWithText("Age", useUnmergedTree = true).fetchSemanticsNodes().isNotEmpty() }
        compose.onNode(hasText("Age") and hasSetTextAction()).performScrollTo().performTextReplacement("42")
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.awaitText(FamilyHistoryCopy.CONDITION_FAILED)
        compose.onNodeWithText("Title").assertTextContains("Hypertension")
        compose.onNodeWithText(FamilyHistoryCopy.CONDITION_FAILED).performScrollTo()
        compose.captureDialog("family-history-capture-condition-failed-large")
        api.onMethod("$base/records", "POST", """{"id":"rec-1","member_id":"mem-9","record_type":"condition","title":"Hypertension","is_hereditary":true}""", statusCode = 201)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000) { compose.countOf("Relevant to blood relatives") == 0 }
        Assert.assertEquals(1, posts("$base/members"))
        Assert.assertEquals(2, posts("$base/records"))
        Assert.assertEquals(1, keys("$base/records").distinct().size)
        Assert.assertFalse(api.requests.any { it.startsWith("DELETE") })
        val record = bodies("$base/records").last()
        Assert.assertEquals("mem-9", record["member_id"].asString)
        Assert.assertTrue(record["is_hereditary"].asBoolean)
        Assert.assertEquals(42, record["onset_age_years"].asInt)
        Assert.assertEquals("approximate", record["onset_age_precision"].asString)
    }

    @Test fun noEdgeIsDeliberateAndCancelKeepsTheSavedRelative() {
        open(theme = ThemeMode.DARK)
        choose("No relationship recorded")
        compose.onNodeWithText("Full name").performTextReplacement("Tom Ellison")
        compose.awaitText("Tom Ellison will be added with no relationship recorded")
        compose.onNodeWithContentDescription("Sex at birth picker").performScrollTo().performTouchInput { click() }
        compose.onNodeWithText("Male").performClick()
        compose.onNodeWithText("Unknown").performScrollTo().performClick()
        compose.onNodeWithText("Described by their relation to someone you track").performScrollTo()
        compose.captureDialog("family-history-capture-no-edge-dark")
        compose.onNodeWithText("Save relative").performClick()
        compose.awaitText("Relevant to blood relatives")
        Assert.assertFalse(bodies("$base/members").single().has("relationship"))
        compose.onNodeWithText("Cancel").performClick()
        compose.waitUntilShowing(10_000) { compose.countOf("Relevant to blood relatives") == 0 }
        Assert.assertEquals(0, posts("$base/records"))
        Assert.assertFalse(api.requests.any { it.startsWith("DELETE") })
    }

    @Test fun privateDefaultStaysPrivate() {
        api.on("$base/usage", """{"default_private":true}""")
            .onMethod("$base/records", "POST", """{"id":"rec-1","member_id":"mem-9","record_type":"condition","title":"Asthma","is_hereditary":true}""", statusCode = 201)
        open()
        saveRelative(relation = "Mother")
        compose.onNodeWithText("Title").performTextReplacement("Asthma")
        // The form seeds Keep private from a separate usage read; saving before it lands sends no flag
        // (the server then applies the same default, but this test pins what the client sends).
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasContentDescription("Keep private") and isOn()).fetchSemanticsNodes().isNotEmpty()
        }
        compose.onNodeWithText("Save", substring = false).performClick()
        compose.waitUntilShowing(20_000) { posts("$base/records") == 1 }
        val record = bodies("$base/records").single()
        Assert.assertTrue("hereditary never overrides privacy", record["exclude_from_processing"].asBoolean)
        Assert.assertTrue(record["is_hereditary"].asBoolean)
        // An unknown onset on a create is simply omitted (web parity).
        Assert.assertFalse(record.has("onset_age_precision"))
        Assert.assertFalse(record.has("onset_age_years"))
    }

    @Test fun viewerSeesNoCapture() {
        val repo = api.repository()
        compose.renderScreen { FamilyHistoryScreen(repo, testSession(role = "viewer")) }
        compose.awaitText("Family & heredity")
        compose.waitUntilShowing(20_000) { compose.countOf("Loading family records") == 0 }
        compose.onNodeWithText("Add a relative").assertDoesNotExist()
    }
}
