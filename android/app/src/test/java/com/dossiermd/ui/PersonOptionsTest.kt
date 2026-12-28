package com.dossiermd.ui

import android.app.Activity
import androidx.activity.compose.LocalActivity
import androidx.compose.foundation.layout.Column
import androidx.compose.ui.test.hasAnyAncestor
import androidx.compose.ui.test.hasClickAction
import androidx.compose.ui.test.hasText
import androidx.compose.ui.test.isDialog
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.performTextReplacement
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.theme.DossierMDTheme
import com.google.gson.JsonParser
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.util.ReflectionHelpers

/** Who an entry is for. TWIN: web entrySubjects.test.tsx ↔ iOS PersonOptionsTests.swift. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PersonOptionsTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val arthur = MemberDto(id = "mem-3", display_name = "Arthur Rivera", is_deceased = true)
    private val maya = MemberDto(id = "mem-1", display_name = "Maya")

    @Before fun setup() {
        api = FakeApi()
        api.on("$base/members", """[{"id":"mem-3","display_name":"Arthur Rivera","is_deceased":true},{"id":"mem-1","display_name":"Maya","is_self":true},{"id":"mem-2","display_name":"Tom"}]""")
            .on("$base/sleep-entries", """[{"id":"n0","member_id":"mem-1","night_of":"2026-06-20","duration_min":420}]""").on("$base/events", "[]").on("$base/measurements", "[]").on("$base/usage", "{}")
            .on("$base/supplements", "[]")
    }
    @After fun close() { api.stop() }

    private fun inDialog(text: String) = hasText(text) and hasAnyAncestor(isDialog())
    private fun choose(text: String) = compose.onNode(inDialog(text) and hasClickAction()).performScrollTo().performClick()
    private fun save() = compose.onNode(inDialog("Save") and hasClickAction()).performClick()
    private fun posts() = api.requestBodies.filter { it.first == "POST" && it.second == "$base/sleep-entries" }
        .map { JsonParser.parseString(it.third).asJsonObject }
    private fun openSleep() {
        compose.renderScreen(heightDp = 1600) {
            SleepScreen(api.repository(), testSession(), preselectMemberId = "mem-1", openLogger = true)
        }
        compose.awaitText("Night of (morning you woke)")
        compose.awaitText("Tom")
    }

    @Test fun livingPeopleComeFirstAndTheOthersAreMarked() {
        assertEquals(listOf("mem-1" to "Maya", "mem-3" to "Arthur Rivera (deceased)"), personOptions(listOf(arthur, maya)))
    }

    @Test fun theNoticeNamesOnlySomeoneDeceased() {
        compose.renderScreen { Column { DeceasedNotice(arthur); DeceasedNotice(arthur, DECEASED_NO_REMINDERS); DeceasedNotice(maya); DeceasedNotice(null) } }
        compose.onNodeWithText("Arthur Rivera is marked deceased. Only continue if you are recording past history.").assertExists()
        compose.onNodeWithText("Arthur Rivera is marked deceased, so no reminders will be sent.").assertExists()
        assertEquals(2, compose.countOf("is marked deceased"))
    }

    @Test fun theMedicineFormSaysThatThePersonIsDeceased() {
        compose.renderScreen {
            AddSupplementDialog(api.repository(), FAMILY_ID, "mem-3", listOf(arthur, maya), {}, "medication", false, { false }, {}, {})
        }
        compose.awaitText("Arthur Rivera is marked deceased. Only continue if you are recording past history.")
    }

    @Test fun aNightGoesToThePersonPickedWithWhatWasTyped() {
        api.onMethod("$base/sleep-entries", "POST", """{"id":"n1","member_id":"mem-3","night_of":"2026-06-22"}""")
        openSleep()
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("Woke twice")
        choose("Arthur Rivera (deceased)")
        compose.awaitText("Arthur Rivera is marked deceased. Only continue if you are recording past history.")
        compose.onNode(inDialog("Woke twice")).assertExists()
        save()
        compose.awaitText("Sleep saved for Arthur Rivera.")
        assertEquals(listOf("mem-3"), posts().map { it["member_id"].asString })
        assertEquals("Woke twice", posts().single()["journal"].asString)
        // The next night is for the page's own person again, on a fresh form.
        compose.onNode(hasText("Log sleep") and hasClickAction()).performScrollTo().performClick()
        compose.awaitText("Night of (morning you woke)")
        assertEquals(0, compose.countOf("is marked deceased"))
        assertEquals(0, compose.countOf("Woke twice"))
    }

    @Test fun anUnconfirmedNightStaysWithItsPersonAndNeverBlocksAnother() {
        api.onMethod("$base/sleep-entries", "POST", "{}", 503)
        openSleep()
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("Maya's night")
        save()
        compose.waitUntilShowing(10_000) { posts().size == 1 }
        compose.awaitText("We couldn't co")
        choose("Tom")
        compose.waitForIdle()
        assertEquals("a night already sent stays with its person", 0, compose.countOf("Maya's night"))
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("Tom's night")
        save()
        compose.waitUntilShowing(10_000) { posts().size == 2 }
        assertTrue(posts().last()["member_id"].asString == "mem-2")
        choose("Maya")
        compose.awaitText("Maya's night")
        assertEquals(0, compose.countOf("Tom's night"))
    }

    @Test fun aNightThatPersonAlreadyHasIsSaidOnTheirOwnForm() {
        api.onMethod("$base/sleep-entries", "POST", """{"detail":{"message":"Already logged","entry_id":"n9"}}""", 409)
        openSleep()
        choose("Tom")
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("Tom's night")
        save()
        compose.waitUntilShowing(10_000) { posts().size == 1 }
        compose.waitForIdle()
        // "Edit that night" can only open a night on this page, which is Maya's.
        assertEquals(0, compose.countOf("Edit that night"))
        compose.onNode(inDialog("Tom's night")).assertExists()
    }

    @Test fun rotatingThePhoneKeepsThePersonPickedAndWhatWasTyped() {
        val restoration = StateRestorationTester(compose)
        var activity: Activity? = null
        val repo = api.repository()
        restoration.setContent {
            activity = LocalActivity.current
            DossierMDTheme { SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true) }
        }
        compose.awaitText("Night of (morning you woke)")
        compose.awaitText("Tom")
        choose("Arthur Rivera (deceased)")
        compose.onNodeWithText("Journal").performScrollTo().performTextReplacement("Woke twice")
        ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", true)
        try { restoration.emulateSavedInstanceStateRestore() }
        finally { ReflectionHelpers.setField(requireNotNull(activity), "mChangingConfigurations", false) }
        compose.awaitText("Arthur Rivera is marked deceased. Only continue if you are recording past history.")
        compose.onNode(inDialog("Woke twice")).assertExists()
    }
}
