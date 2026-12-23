package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class RegimenDeleteRetryTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-1","display_name":"Maya","is_self":true}]""")
        api.on("$base/supplement-intakes", "[]")
    }
    @After fun cleanup() { api.stop(); ActivePerson.memberId = null }
    @Test fun medicationDeleteRetainsConfirmationAndGuardsRepeatedTap() = retry("medication", false)
    @Test fun supplementDeleteErrorRemainsReachableAtDarkLargeText() = retry("supplement", true)
    @Test fun reactivateShowsTheJson409ReasonAndRetainsTheStoppedItem() {
        val path = "$base/supplements/target-1"
        api.on("$base/supplements", """[{"id":"target-1","member_id":"mem-1","kind":"medication","active":false,"name":"Synthetic stopped regimen","frequency":"daily","target_per_day":1}]""")
            .onMethod(path, "PATCH", """{"detail":"Synthetic reactivation refusal"}""", 409)
        val vm = testViewModel(api.repository())
        compose.renderScreen {
            SupplementsScreen(vm, testSession(), "medication", preselectMemberId = "mem-1", day = LocalDate.of(2026,9,8))
        }
        compose.awaitText("All regimens")
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Start taking again")
        compose.onNodeWithText("Start taking again").performScrollTo().performClick()
        compose.awaitText("Synthetic reactivation refusal")
        compose.onNodeWithText("Synthetic stopped regimen").assertExists()
        Assert.assertEquals(1, api.requests.count { it == "PATCH $path" })
    }
    @Test fun legacyClassIsReadSafelyAndOmittedFromAnUnrelatedEdit() {
        api.on("$base/supplements", """[{"id":"target-1","member_id":"mem-1","kind":"medication","active":true,"name":"Vitamin D","frequency":"daily","supplement_class":"future_code"}]""")
            .onMethod("$base/supplements/target-1", "PATCH", """{"id":"target-1","member_id":"mem-1","name":"Vitamin D","kind":"medication"}""")
        val vm = testViewModel(api.repository())
        compose.renderScreen { SupplementsScreen(vm, testSession(), "medication", preselectMemberId = "mem-1", day = LocalDate.of(2026,9,8)) }
        compose.awaitText("All regimens")
        compose.onNodeWithText("All regimens").performClick()
        compose.awaitText("Vitamin D")
        compose.onNodeWithText("Vitamin D", substring = false).performClick()
        compose.onNodeWithText("Edit", substring = false).performScrollTo().performClick()
        compose.awaitText("Save changes")
        compose.onNodeWithText("Save changes", substring = false).performClick()
        compose.waitUntil(5000) { api.requests.any { it == "PATCH $base/supplements/target-1" } }
        val patch = api.requestBodies.single { it.first == "PATCH" }
        Assert.assertFalse(com.google.gson.JsonParser.parseString(patch.third).asJsonObject.has("supplement_class"))
    }

    @Test fun customMedicationDoesNotInferANutritionalClass() = customClass("medication", "other")
    @Test fun customSupplementStillInfersANutritionalClass() = customClass("supplement", "vitamin")
    private fun customClass(kind: String, expected: String) {
        api.on("$base/supplements", """[{"id":"existing","member_id":"mem-1","kind":"$kind","active":true,"name":"Existing regimen","frequency":"daily"}]""")
            .onMethod("$base/supplements", "POST", """{"id":"new","member_id":"mem-1","kind":"$kind","name":"Vitamin D"}""")
        val vm = testViewModel(api.repository())
        val session = testSession(usage = com.dossiermd.data.UsageOut(default_private = false))
        compose.renderScreen { SupplementsScreen(vm, session, kind, preselectMemberId = "mem-1", day = LocalDate.of(2026,9,8)) }
        compose.awaitText("Add $kind")
        compose.onNodeWithText("Add $kind").performClick()
        compose.awaitText("Custom")
        compose.onNode(hasText("Custom") and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.onNode(hasText("Name") and SemanticsMatcher.keyIsDefined(androidx.compose.ui.semantics.SemanticsProperties.EditableText) and hasAnyAncestor(isDialog())).performTextInput("Vitamin D")
        compose.toggleDoseNotKnown()
        compose.onNode(hasText("Add $kind") and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.waitUntil(5000) { api.requestBodies.any { it.first == "POST" && it.second == "$base/supplements" } }
        val create = api.requestBodies.single { it.first == "POST" && it.second == "$base/supplements" }
        Assert.assertEquals(expected, com.google.gson.JsonParser.parseString(create.third).asJsonObject["supplement_class"].asString)
    }

    private fun retry(kind: String, large: Boolean) {
        api.on("$base/supplements", """[{"id":"target-1","member_id":"mem-1","kind":"$kind","active":true,"name":"Example regimen","frequency":"daily","target_per_day":1}]""")
        val path = "$base/supplements/target-1"
        api.onMethod(path, "DELETE", "{}", 503)
        val vm = testViewModel(api.repository())
        compose.renderScreen(theme = if(large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if(large) 2f else 1f) {
            SupplementsScreen(vm, testSession(), kind, preselectMemberId = "mem-1", day = LocalDate.of(2026,9,8))
        }
        val allLabel = if (kind == "medication") "All regimens" else "All supplements"
        compose.awaitText(allLabel)
        compose.onNodeWithText(allLabel).performClick()
        compose.awaitText("Example regimen")
        compose.onNodeWithText("Example regimen", substring = false).performScrollTo().performClick()
        // Delete lives on the regimen's own detail surface, not inside the Edit form.
        compose.awaitText("Delete")
        compose.onNodeWithText("Delete", substring = false).performScrollTo().performClick()
        // The title names the item; the body names its kind.
        compose.awaitText("Delete Example regimen?")
        compose.onNode(
            hasText("This removes the $kind and its dose history.", substring = false) and hasAnyAncestor(isDialog()),
        ).assertIsDisplayed()
        Assert.assertEquals(0, api.requests.count { it == "DELETE $path" })
        compose.onNode(
            hasText("Delete", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.awaitText("Couldn't delete Example regimen. Try again.")
        compose.onNode(
            hasText("Delete Example regimen?", substring = false) and hasAnyAncestor(isDialog()),
        ).assertIsDisplayed()
        compose.onNode(
            hasText("Couldn't delete Example regimen. Try again.", substring = false) and hasAnyAncestor(isDialog()),
        ).assertIsDisplayed()
        compose.captureTagged(
            "regimen-delete-confirmation",
            "regimen-delete-retry-$kind" + if (large) "-dark-large" else "",
        )
        Assert.assertEquals(1, api.requests.count { it == "DELETE $path" })
        api.onMethod(path, "DELETE", "{}", 200, 1200)
        api.on("$base/supplements", "[]")
        compose.onNode(
            hasText("Delete", substring = false) and hasAnyAncestor(isDialog()),
        ).performClick()
        compose.awaitText("Deleting…")
        compose.onNodeWithText("Deleting…").assertIsNotEnabled()
        compose.onNodeWithText("Cancel").assertIsNotEnabled()
        compose.waitUntil(10_000) { compose.onAllNodesWithTag("regimen-delete-confirmation").fetchSemanticsNodes().isEmpty() }
        Assert.assertEquals(2, api.requests.count { it == "DELETE $path" })
        Assert.assertEquals(listOf("DELETE $path", "DELETE $path"), api.requests.filter { it.startsWith("DELETE ") })
    }
}
