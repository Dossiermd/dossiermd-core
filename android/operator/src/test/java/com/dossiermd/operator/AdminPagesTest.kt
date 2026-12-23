package com.dossiermd.operator

import android.app.Application
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.hasSetTextAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextInput
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

private const val AT = "2026-12-23T10:00:00Z"

/** Patient users, erasures, admins, feature flags and integrations. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class AdminPagesTest : ConsolePageHarness() {
    private val user = """{"id":"u","email":"pat@example.com","display_name":"Pat","is_active":true,"is_superuser":false,
        "email_verified":true,"erasure_pending":false,"created_at":"$AT"}"""
    private val flag = """{"id":"f","key":"exercise","description":"Workouts","default_enabled":false,
        "rules":{"allow":{"users":[],"families":[],"countries":["DE"]},"deny":{"users":[],"families":[],"countries":[]}}}"""
    private val withings = """{"key":"withings","label":"Withings","category":"wearable","description":"Scales","platforms":["web"],
        "available":true,"configured":true,"switched_off":false,"beta":true,"default_enabled":true,"rules":{}}"""
    private val other = """{"id":"o","email":"sam@example.com","display_name":"Sam","role":"admin","is_active":true,"last_login_at":null}"""

    private fun openPage(page: String, vararg answers: Pair<String, String>) {
        signIn(mapOf("GET admin/users" to "[$user]", "GET admin/ownerless-families" to "[]", *answers))
        goTo(page)
    }

    private fun tapNamed(name: String) = compose.onNodeWithContentDescription(name).performScrollTo().performClick()

    @Test fun erasingAnAccountHasItsOwnConfirmationAndNamesTheFamiliesLeft() {
        openPage("Patient users", "POST admin/users/u/erase" to """{"request_id":"r1","ownerless_families":["fam"]}""")
        awaitText("Pat")
        tapNamed("Erase account of pat@example.com")
        compose.onAllNodesWithText("Erase account").onLast().assertIsNotEnabled()
        compose.onNodeWithText("Reason").performTextInput(" CASE-1 ")
        compose.onAllNodesWithText("Erase account").onLast().performClick()
        awaitText("Deletion accepted")
        compose.onNodeWithText("Families without an owner: fam").assertIsDisplayed()
        assertEquals("""{"purpose":"patient_erase","target":"u"}""", console.confirmed.toString())
        assertEquals("""{"reason":"CASE-1"}""", console.sent["admin/users/u/erase"].toString())
    }

    @Test fun deactivatingAnAccountIsConfirmed() {
        openPage("Patient users", "PATCH admin/users/u" to user.replace("\"is_active\":true", "\"is_active\":false"))
        awaitText("Pat")
        tapNamed("Deactivate pat@example.com")
        awaitText("Account deactivated")
        assertEquals("""{"purpose":"destructive","target":"u"}""", console.confirmed.toString())
        assertEquals("""{"is_active":false}""", console.sent["admin/users/u"].toString())
    }

    @Test fun aSupportOperatorCanLookAndNotChange() {
        console.role = "support"
        openPage("Patient users")
        awaitText("Pat")
        compose.onNodeWithText("Deactivate").assertDoesNotExist()
        compose.onNodeWithText("Erase account").assertDoesNotExist()
        assertEquals(0, console.count("admin/ownerless-families"))
        compose.onNodeWithContentDescription("Menu").performClick()
        compose.onNodeWithText("Admins").assertDoesNotExist()
        compose.onNodeWithText("Erasures").assertDoesNotExist()
    }

    @Test fun aFamilyWithoutAnOwnerGetsOneOfItsMembers() {
        openPage(
            "Patient users",
            "GET admin/ownerless-families" to """[{"family_id":"fam","members":[
                {"membership_id":"m1","display_name":"Ann","email":"ann@example.com","role":"admin","blocker":null},
                {"membership_id":"m2","display_name":"Bob","email":"bob@example.com","role":"viewer","blocker":"member_inactive"}]}]""",
            "POST admin/families/fam/memberships/m1/owner" to """{"family_id":"fam","user_id":"x"}""",
        )
        awaitText("This login is deactivated.")
        compose.onNodeWithContentDescription("Make Bob the owner").assertDoesNotExist()
        tapNamed("Make Ann the owner")
        awaitText("Ann is now the owner")
        assertEquals("""{"purpose":"destructive","target":"m1"}""", console.confirmed.toString())
    }

    @Test fun aStuckErasureIsRetried() {
        val row = """{"id":"e","request_id":"r","scope":"user","kind":"blob_delete","status":"failed","attempts":5,
            "accepted_at":"$AT","last_error":"timeout"}"""
        openPage("Erasures", "GET admin/erasure-requests" to "[$row]", "POST admin/erasure-requests/e/retry" to row)
        awaitText("timeout")
        tap("Retry")
        awaitText("Retry queued")
        assertEquals("""{"purpose":"destructive","target":"e"}""", console.confirmed.toString())
    }

    @Test fun onlyAChangeOfWhoGetsAFlagIsConfirmed() {
        openPage("Feature flags", "GET admin/feature-flags" to "[$flag]", "PATCH admin/feature-flags/f" to flag)
        awaitText("Workouts")
        tapNamed("Edit exercise")
        compose.onNode(hasText("Allow: countries, such as DE, FR") and hasSetTextAction()).performScrollTo().performTextInput("fr ")
        compose.onNodeWithText("Save").performClick()
        awaitText("Updated exercise")
        assertEquals("""{"purpose":"destructive","target":"f"}""", console.confirmed.toString())
        assertEquals(
            """["FR","DE"]""",
            console.sent["admin/feature-flags/f"]!!["rules"].asJsonObject["allow"].asJsonObject["countries"].toString(),
        )
        assertEquals(setOf("rules"), console.sent["admin/feature-flags/f"]!!.keySet())
        console.confirmed = null
        tapNamed("Edit exercise")
        compose.onNodeWithText("Description").performTextInput("All ")
        compose.onNodeWithText("Save").performClick()
        await { console.sent["admin/feature-flags/f"].toString() == """{"description":"All Workouts"}""" }
        assertNull(console.confirmed)
    }

    @Test fun anotherOperatorsChangeToTheOtherListsStays() {
        openPage("Feature flags", "GET admin/feature-flags" to "[$flag]", "PATCH admin/feature-flags/f" to flag)
        awaitText("Workouts")
        tapNamed("Edit exercise")
        console.answers["GET admin/feature-flags"] =
            "[${flag.replace("\"deny\":{\"users\":[],\"families\":[]", "\"deny\":{\"users\":[],\"families\":[\"fam\"]")}]"
        compose.onNode(hasText("Allow: countries, such as DE, FR") and hasSetTextAction()).performScrollTo().performTextInput("fr ")
        compose.onNodeWithText("Save").performClick()
        awaitText("Updated exercise")
        assertEquals(
            """{"allow":{"users":[],"families":[],"countries":["FR","DE"]},"deny":{"users":[],"families":["fam"],"countries":[]}}""",
            console.sent["admin/feature-flags/f"]!!["rules"].toString(),
        )
    }

    @Test fun aRefusedConnectorChangeStaysInTheForm() {
        openPage("Integrations", "GET admin/integrations" to "[$withings]")
        awaitText("Withings")
        tapNamed("Edit targeting for Withings")
        compose.onNodeWithText("Save").assertIsNotEnabled()
        tap("Default (all users)")
        compose.onNodeWithText("Save").performClick()
        awaitText("Save failed. (404)")
        assertEquals("""{"purpose":"destructive","target":"instance"}""", console.confirmed.toString())
        assertEquals("""{"default_enabled":false}""", console.sent["admin/integrations/withings"].toString())
        compose.onNodeWithText("Who gets Withings").assertIsDisplayed()
    }

    @Test fun anotherOperatorIsRemovedOnlyAfterAQuestionAndNeverYourself() {
        val me = other.replace("\"o\"", "\"1\"").replace("sam@", "me@")
        openPage("Admins", "GET admin/admins" to "[$me,$other]", "DELETE admin/admins/o" to "")
        awaitText("sam@example.com")
        compose.onNodeWithContentDescription("Remove me@example.com").assertDoesNotExist()
        tapNamed("Remove sam@example.com")
        assertNull(console.confirmed)
        compose.onAllNodesWithText("Remove").onLast().performClick()
        awaitText("Removed sam@example.com")
        assertEquals("""{"purpose":"operator_manage","target":"o"}""", console.confirmed.toString())
    }

    @Test fun editingAnOperatorSendsOnlyWhatChanged() {
        openPage("Admins", "GET admin/admins" to "[$other]", "PATCH admin/admins/o" to other)
        awaitText("sam@example.com")
        tapNamed("Edit sam@example.com")
        compose.onNodeWithText("Display name").performTextInput("Dr ")
        compose.onNodeWithText("Save").performClick()
        awaitText("Updated sam@example.com")
        assertEquals("""{"display_name":"Dr Sam"}""", console.sent["admin/admins/o"].toString())
    }

    @Test fun aLostAnswerIsNotCalledARefusal() {
        openPage("Patient users", "POST admin/users/u/erase" to FakeConsole.LOST)
        awaitText("Pat")
        tapNamed("Erase account of pat@example.com")
        compose.onNodeWithText("Reason").performTextInput("CASE-1")
        compose.onAllNodesWithText("Erase account").onLast().performClick()
        awaitText(UNCONFIRMED)
        await { console.count("admin/users") == 2 }
    }

    @Test fun aNewOperatorNeedsAPasswordThatFits() {
        openPage("Admins", "GET admin/admins" to "[$other]", "POST admin/admins" to other)
        awaitText("New operator")
        tap("New operator")
        compose.onNodeWithText("Email").performTextInput("sam@example.com")
        compose.onNode(hasText("Password") and hasSetTextAction()).performTextInput("short")
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNode(hasText("Password") and hasSetTextAction()).performTextInput(" but now long enough")
        compose.onNodeWithText("Save").assertIsNotEnabled()
        compose.onNodeWithText("Display name").performTextInput("Sam")
        compose.onNodeWithText("Save").performClick()
        awaitText("Created operator sam@example.com")
        assertEquals("""{"purpose":"operator_manage","target":"instance"}""", console.confirmed.toString())
    }

    @Test fun targetingReadsAsInTheWebConsole() {
        val one = FlagTargets(users = listOf("a"))
        assertEquals("On for everyone", summarizeTargeting(FeatureFlagRules(), true))
        assertEquals("Off for everyone", summarizeTargeting(FeatureFlagRules(), false))
        assertEquals("Allowlisted · allow 1, deny 1", summarizeTargeting(FeatureFlagRules(one, one), true))
        assertEquals("Off · deny 1", summarizeTargeting(FeatureFlagRules(deny = one), false))
        assertEquals(listOf("a", "b", "c"), parseList(" a, b\nc ,"))
    }
}
