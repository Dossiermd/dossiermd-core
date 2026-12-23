package com.dossiermd.ui

import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.FamilyMemberCreate
import com.dossiermd.data.MeasurementCreate
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.DossierMDTheme
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.Instant
import java.time.LocalDate

/** Restore real editors, rather than testing an isolated copy of their state. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DraftPreservationTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val robert = MemberDto("robert", "Robert Ellison", sex = "male", birth_year = 1958)
    private var previousTimeZone: String? = null

    @Before fun setup() {
        previousTimeZone = DateFormatPrefs.timeZone
        DateFormatPrefs.timeZone = "UTC"
        OfflineState.markOnline()
        RuntimeEnvironment.getApplication().getSharedPreferences("dossiermd_ui", 0)
            .edit().putBoolean("managed_person_ack", true).commit()
    }

    @After fun cleanup() {
        OfflineState.markOnline()
        DateFormatPrefs.timeZone = previousTimeZone
    }

    private fun enterBirthYear(year: Int) {
        compose.onAllNodesWithText("Date of birth").onLast().performScrollTo()
        compose.onNodeWithText("Year only").performScrollTo().performClick()
        compose.onNodeWithText("Year of birth").performScrollTo().performTouchInput { click() }
        compose.onNode(hasScrollToIndexAction()).performScrollToIndex(LocalDate.now().year - year)
        compose.onNodeWithText(year.toString()).performClick()
    }

    @Test fun personFieldsSurviveRestorationAndTwoConnectivityCyclesWithoutSaving() {
        var saved: FamilyMemberCreate? = null
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                AddMemberDialog(listOf(robert), robert.id, {}, { member -> saved = member })
            }
        }
        // The relationship is a deliberate choice (no default), and it survives restoration.
        compose.onNodeWithContentDescription("Relation picker").performTouchInput { click() }
        compose.onNodeWithText("Father").performClick()
        compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
        enterBirthYear(1930)
        compose.onNodeWithText("Add Arthur").assertIsEnabled()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Add Arthur").assertIsEnabled()
        repeat(2) {
            compose.runOnIdle { OfflineState.markOffline(null) }
            compose.onNodeWithText("Add Arthur").assertIsNotEnabled()
            compose.onNodeWithText("Saving needs a connection. Your draft stays here.").assertExists()
            compose.onNodeWithText("Full name").performScrollTo().assertTextContains("Arthur Ellison")
            compose.runOnIdle { OfflineState.markOnline() }
            compose.onNodeWithText("Add Arthur").assertIsEnabled()
        }
        Assert.assertNull(saved)
        compose.onNodeWithText("Add Arthur").performClick()
        Assert.assertEquals("Arthur Ellison", saved?.display_name)
        Assert.assertEquals(1930, saved?.birth_year)
    }

    @Test fun readingRestoresMetricValueNotesAndOriginalCaptureTime() {
        var saved: MeasurementCreate? = null
        val captured = mutableStateOf(Instant.parse("2026-10-08T08:12:00Z"))
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                AddMeasurementDialog("robert", {}, { saved = it }, initialCapturedAt = captured.value)
            }
        }
        compose.onNodeWithText("Heart rate", substring = false).performClick()
        compose.onNodeWithContentDescription("Heart rate value").performScrollTo().performTextInput("78")
        compose.onNodeWithText("Note", substring = false).performScrollTo().performClick()
        compose.onNodeWithText("Optional note").performTextInput("After breakfast")
        compose.onNodeWithText("Done", substring = false).performClick()
        compose.runOnIdle { captured.value = Instant.parse("2026-10-08T10:45:00Z") }
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithContentDescription("Heart rate value").assertTextContains("78")
        compose.onNodeWithText("After breakfast").assertExists()
        restoration.emulateSavedInstanceStateRestore()
        Assert.assertNull(saved)
        compose.onNodeWithText("Save reading").assertIsEnabled().performClick()
        Assert.assertEquals("heart_rate", saved?.metric_type)
        Assert.assertEquals(78.0, saved?.value)
        Assert.assertEquals("After breakfast", saved?.notes)
        Assert.assertEquals("2026-10-08T08:12:00Z", saved?.measured_at)
    }

    @Test fun treeKeepsTheOpenPersonEditorThroughRestoration() {
        val base = "families/$FAMILY_ID"
        val api = FakeApi().on("$base/members", """[{"id":"robert","display_name":"Robert Ellison","is_self":true}]""")
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[],"edges":[]}""")
            .on("$base/tree/connected", """{"units":[],"nodes":[],"edges":[]}""")
        try {
            val vm = compose.loggedInTestViewModel(api.repository(), testSession())
            val restoration = StateRestorationTester(compose)
            restoration.setContent {
                DossierMDTheme {
                    TreeScreen(vm, testSession(onboarding = mapOf("people" to "done"))
                        .copy(featureFlags = mapOf("family_history" to false)), {})
                }
            }
            compose.onNodeWithText("Add a person").performClick()
            compose.awaitText("Full name")
            compose.onNodeWithText("Full name").performTextReplacement("Arthur Ellison")
            api.on("$base/members", """[{"id":"robert","display_name":"Robert Ellison","is_self":true}]""", bodyDelayMs = 800)
            // A real recreation reports isChangingConfigurations while the old composition is disposed;
            // CreateFormMemory keeps the open form only then (a normal disposal erases it).
            val activity = (compose as androidx.compose.ui.test.junit4.AndroidComposeTestRule<*, *>).activity
            org.robolectric.util.ReflectionHelpers.setField(activity, "mChangingConfigurations", true)
            try { restoration.emulateSavedInstanceStateRestore() }
            finally { org.robolectric.util.ReflectionHelpers.setField(activity, "mChangingConfigurations", false) }
            compose.awaitText("Full name")
            compose.onNodeWithText("Full name").assertTextContains("Arthur Ellison")
            repeat(2) {
                compose.runOnIdle { OfflineState.markOffline(null) }
                compose.onNodeWithText("Full name").assertTextContains("Arthur Ellison")
                compose.runOnIdle { OfflineState.markOnline() }
                compose.onNodeWithText("Full name").assertTextContains("Arthur Ellison")
            }
            Assert.assertTrue(api.requestBodies.none { it.first != "GET" })
        } finally { api.stop() }
    }

    @Test fun switchingReadingOwnerDoesNotTransferTheirUnsentValues() {
        val member = mutableStateOf("robert")
        compose.renderScreen {
            AddMeasurementDialog(member.value, {}, {}, defaultMetric = "blood_pressure",
                initialCapturedAt = Instant.parse("2026-10-08T08:12:00Z"))
        }
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("132")
        compose.runOnIdle { member.value = "iris" }
        compose.onNodeWithContentDescription("Systolic value").assert(SemanticsMatcher.expectValue(
            androidx.compose.ui.semantics.SemanticsProperties.EditableText, androidx.compose.ui.text.AnnotatedString("")))
        compose.onNodeWithText("Save reading").assertIsNotEnabled()
    }

    @Test fun intentionalHeaderRetargetKeepsBothReadingValuesThroughRestoration() {
        val people = listOf(robert, MemberDto("iris", "Iris Ellison"))
        val target = mutableStateOf(robert.id)
        var saved: MeasurementCreate? = null
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme {
                AddMeasurementDialog(target.value, {}, { saved = it }, defaultMetric = "blood_pressure",
                    memberName = people.first { it.id == target.value }.display_name,
                    memberOptions = people, onMemberChange = { target.value = it },
                    initialCapturedAt = Instant.parse("2026-10-08T08:12:00Z"))
            }
        }
        compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("99")
        compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("66")
        compose.onNodeWithText("Robert ▾", substring = false).performClick()
        compose.onNodeWithText("Iris Ellison", substring = false).performClick()
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithContentDescription("Systolic value").assertTextContains("99")
        compose.onNodeWithContentDescription("Diastolic value").assertTextContains("66")
        compose.onNodeWithText("Save reading").performClick()
        Assert.assertEquals("iris", saved?.member_id)
        Assert.assertEquals(99.0, saved?.value)
        Assert.assertEquals(66.0, saved?.value2)
        Assert.assertEquals("2026-10-08T08:12:00Z", saved?.measured_at)
    }

    @Test fun realReadingCallerRestoresRetargetedPatientAndSubmitsToThatPatient() {
        val base = "families/$FAMILY_ID"
        val iris = MemberDto("iris", "Iris Ellison")
        val api = FakeApi().on("$base/measurements", "[]").on("$base/metric-ranges", "[]")
            .onMethod("$base/measurements", "POST",
                """{"id":"reading","member_id":"iris","metric_type":"blood_pressure","value":99,"value2":66,"measured_at":"2026-10-08T08:12:00Z"}""")
        try {
            val repo = api.repository()
            val restoration = StateRestorationTester(compose)
            restoration.setContent {
                DossierMDTheme {
                    PersonReadingScreen(repo, testSession(), robert.id, {},
                        initialCapturedAt = Instant.parse("2026-10-08T08:12:00Z"),
                        cachedMembers = listOf(robert, iris))
                }
            }
            compose.onNodeWithText("Robert ▾", substring = false).performClick()
            compose.onNodeWithText("Iris Ellison", substring = false).performClick()
            compose.onNodeWithContentDescription("Systolic value").performScrollTo().performTextInput("99")
            compose.onNodeWithContentDescription("Diastolic value").performScrollTo().performTextInput("66")
            restoration.emulateSavedInstanceStateRestore()
            compose.onNodeWithText("Iris ▾", substring = false).assertIsDisplayed()
            compose.onNodeWithText("Robert ▾", substring = false).assertDoesNotExist()
            compose.onNodeWithContentDescription("Systolic value").assertTextContains("99")
            compose.onNodeWithContentDescription("Diastolic value").assertTextContains("66")
            compose.onNodeWithText("Save reading").performClick()
            compose.waitUntil(20_000) { api.requestBodies.any { it.first == "POST" } }
            val body = com.google.gson.JsonParser.parseString(api.requestBodies.last { it.first == "POST" }.third).asJsonObject
            Assert.assertEquals("iris", body["member_id"].asString)
            Assert.assertEquals(99.0, body["value"].asDouble, 0.0)
            Assert.assertEquals(66.0, body["value2"].asDouble, 0.0)
            Assert.assertEquals("2026-10-08T08:12:00Z", body["measured_at"].asString)
        } finally { api.stop() }
    }

}
