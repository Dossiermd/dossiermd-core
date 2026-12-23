package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.DocumentOut
import com.dossiermd.data.RecordOut
import com.dossiermd.data.TokenPair
import com.google.gson.Gson
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import org.robolectric.shadows.ShadowLooper
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36],application=android.app.Application::class)
class MoreSettingsRelationshipRetryTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private var profileVm: MainViewModel? = null
    private val base="families/$FAMILY_ID"
    private val me="""{"id":"user-1","email":"robert@example.com","display_name":"Robert","units":[],"hidden_features":[],"unit_system":"metric"}"""
    private val dose="""{"id":"i1","member_id":"mem-1","vaccine_code":"hepb","dose_number":1,"given_on":"2026-08-01"}"""
    @Before fun setup(){
        UnitSystemPrefs.set("metric")
        api=FakeApi().on("$base/usage","""{"members_used":1,"users_used":1,"nutrition_units":"metric","hide_past_reminders":true}""")
            .on("me",me).on("$base/members","""[{"id":"mem-1","display_name":"Robert","is_self":true,"birth_date":"2019-01-01"}]""")
            .on("$base/immunizations","[$dose]")
    }
    @After fun teardown(){
        profileVm?.let { vm ->
            compose.runOnIdle { vm.onAppBackgrounded() }
            runBlocking { vm.repo.tokens.clear() }
            OfflineState.markOnline()
        }
        api.stop();UnitSystemPrefs.set("metric")
    }
    private fun settings(panel:String){
        val session = testSession()
        val repo = api.repository()
        val vm = if (panel == "profile") {
            api.on("feature-flags", "{}")
            OfflineState.markOnline()
            runBlocking { repo.tokens.clear() }
            compose.loggedInTestViewModel(repo, session).also { signedIn ->
                profileVm = signedIn
                runBlocking { repo.tokens.save(TokenPair("profile-access", "profile-refresh")) }
                compose.runOnIdle { signedIn.onAppForegrounded() }
            }
        } else compose.loggedInTestViewModel(repo, session)
        compose.renderScreen { SettingsScreen(vm,(vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection(panel)
    }
    @Test fun profileFailureKeepsDraftForRetry(){
        settings("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Robert Updated")
        val readsBeforeFailure = api.requests.count { it == "GET me" }
        api.onMethod("me","PATCH","{}",503)
        compose.onNodeWithText("Save profile").performClick();compose.awaitText("Couldn't save. Try again.")
        compose.onNodeWithText("Robert Updated").assertExists()
        Assert.assertEquals(readsBeforeFailure, api.requests.count { it == "GET me" })
        val confirmed = Gson().toJson(testSession().me.copy(display_name = "Robert Updated"))
        api.onMethod("me", "PATCH", confirmed, 200)
        api.on("me", confirmed)
        compose.onNodeWithText("Save profile").performClick()
        compose.awaitText("Saved")
        compose.waitUntilShowing(20_000) {
            ShadowLooper.idleMainLooper()
            (profileVm?.auth as? AuthState.LoggedIn)?.session?.me?.display_name == "Robert Updated"
        }
        Assert.assertEquals(2,api.requests.count{it=="PATCH me"})
    }
    @Test fun rejectedMeasurementUnitDoesNotChangeAppUnits(){
        settings("formats")
        api.onMethod("me","PATCH","{}",503)
        compose.onNodeWithText("Imperial",substring=false).performClick();compose.awaitText("Couldn't save. Try again.")
        compose.onNodeWithText("Metric",substring=false).assertIsSelected()
        Assert.assertEquals("metric",UnitSystemPrefs.system)
        api.onMethod("me","PATCH",me.replace("metric","imperial"),200)
        api.on("me",me.replace("metric","imperial"))
        compose.onNodeWithContentDescription("Retry Measurement units: Imperial").performClick()
        compose.waitUntilShowing(20_000){UnitSystemPrefs.system=="imperial"}
        compose.onNodeWithText("Imperial",substring=false).assertIsSelected()
    }
    @Test fun rejectedCalendarPreferenceKeepsExistingValue(){
        // The shared PlanRead stays mounted while opening the section; exercise its pending read.
        api.on("$base/usage", """{"members_used":1,"users_used":1,"nutrition_units":"metric","hide_past_reminders":true}""", bodyDelayMs = 400)
        settings("notifications")
        compose.waitUntilShowing(20_000) {
            compose.onAllNodesWithContentDescription("Hide past reminders").fetchSemanticsNodes().size == 1
        }
        compose.onNodeWithContentDescription("Hide past reminders").assertIsEnabled().assertIsOn()
        api.on("units/$FAMILY_ID","{}",503)
        compose.onNodeWithContentDescription("Hide past reminders").performScrollTo().performClick();compose.awaitText("Couldn't save. Try again.")
        compose.onNodeWithContentDescription("Hide past reminders").assertIsOn()
        val beforeRetryReads = api.requests.count { it=="GET $base/usage" }
        api.on("units/$FAMILY_ID","""{"id":"$FAMILY_ID","name":"Family"}""")
        compose.onNodeWithContentDescription("Hide past reminders").performScrollTo().performClick()
        compose.waitUntilShowing(20_000){api.requests.count{it=="GET $base/usage"}>beforeRetryReads}
        Assert.assertEquals(2,api.requests.count{it=="PATCH units/$FAMILY_ID"})
    }
    @Test fun linkAndUnlinkFailuresNeverInventRelationships(){
        val docJson="""{"id":"d1","member_id":"mem-1","filename":"Letter.pdf","content_type":"application/pdf","document_type":"letter","linked_record_ids":[]}"""
        val doc=Gson().fromJson(docJson,DocumentOut::class.java)
        val record=Gson().fromJson("""{"id":"r1","member_id":"mem-1","title":"Asthma","record_type":"condition"}""",RecordOut::class.java)
        val path="$base/documents/d1/links"
        var changed=0
        val repo=api.repository()
        compose.renderScreen { LinkRecordDialog(repo,FAMILY_ID,doc,listOf(record),{},{changed++}) }
        api.on(path,"{}",503)
        compose.onNodeWithText("Asthma · Condition").performClick();compose.awaitText("Could not link this record. Try again.")
        compose.onNodeWithText("Not linked to any record yet.").assertExists();Assert.assertEquals(0,changed)
        api.on(path,docJson)
        compose.onNodeWithText("Asthma · Condition").performClick();compose.awaitText("Tap to unlink")
        Assert.assertEquals(1,changed)
        api.on("$path/r1","{}",503)
        compose.onNodeWithText("Asthma · Condition").performClick();compose.awaitText("Could not unlink this record. Try again.")
        compose.onNodeWithText("Tap to unlink").assertExists();Assert.assertEquals(1,changed)
        api.on("$path/r1","",204)
        compose.onNodeWithText("Asthma · Condition").performClick();compose.awaitText("Not linked to any record yet.")
        Assert.assertEquals(2,changed)
    }
    private fun immunizations(){
        val repo=api.repository()
        compose.renderScreen { ImmunizationsScreen(repo,testSession(),"mem-1",LocalDate.of(2026,9,1)) }
        compose.awaitText("Schedule details & record a dose")
        compose.onNodeWithText("Schedule details & record a dose").assertIsDisplayed().performClick()
    }
    @Test fun doseDraftSurvivesRejectedSave(){
        immunizations()
        compose.onNodeWithText("Provider (optional)").performScrollTo().performTextInput("Clinic A")
        api.onMethod("$base/immunizations","POST","{}",503)
        compose.onNodeWithText("Record dose").performScrollTo().performClick();compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Clinic A").assertExists()
        api.onMethod("$base/immunizations","POST",dose,200)
        compose.retryUnknownWrite()
        compose.waitUntilShowing(20_000){api.requests.count{it=="GET $base/immunizations"}==2}
        Assert.assertEquals(2,api.requests.count{it=="POST $base/immunizations"})
        // The retry re-sent the card's Idempotency-Key. The card (and its fields) outlive a landed
        // dose, so the next dose recorded from it is a new create with a new key.
        val first=api.assertOneCreateKey("$base/immunizations")
        compose.awaitText("Record dose") // the re-read after a landed dose re-projects the schedule first
        // ...and shows a loading skeleton while it lands: a tap before the card is back is lost with the old tree.
        compose.waitUntilShowing(20_000) { compose.onAllNodesWithContentDescription("Loading immunisations").fetchSemanticsNodes().isEmpty() }
        compose.awaitText("Record dose")
        compose.onNodeWithText("Record dose").performScrollTo().performClick()
        compose.waitUntilShowing(20_000){api.createKeys("$base/immunizations").size==3}
        Assert.assertNotEquals(first,api.createKeys("$base/immunizations").last())
    }
    @Test fun failedDoseRemovalKeepsRecordedDose(){
        immunizations()
        api.on("$base/immunizations/i1","{}",503)
        // A recorded dose is deleted behind ConfirmDialog now; the icon
        // asks, and a failed delete keeps the confirmation open with its error, exactly as the
        // other ConfirmDialog sites do.
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasContentDescription("Delete Hepatitis B dose"))
        compose.onNodeWithContentDescription("Delete Hepatitis B dose").performScrollTo().performClick()
        compose.awaitText("Delete this dose?")
        Assert.assertTrue(api.requests.none{it.startsWith("DELETE ")})
        compose.onNode(hasText("Delete",substring=false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        compose.awaitText("Could not remove this dose. Try again.")
        compose.onNodeWithText("Delete this dose?").assertExists()
        api.on("$base/immunizations/i1","",204).on("$base/immunizations","[]")
        compose.onNode(hasText("Delete",substring=false) and hasClickAction() and hasAnyAncestor(isDialog())).performClick()
        // Wait on the write, then scroll back to the list before reading the empty state. The
        // record-a-dose card above it is several chip rows tall now that the vaccine row wraps,
        // so once the list shrinks the empty-state item is outside the LazyColumn's composed
        // window — present on screen for a user, absent from the semantics tree for a test that
        // never scrolls.
        compose.waitUntilShowing(20_000){api.requests.count{it.startsWith("DELETE ")}==2}
        // The DELETE landing doesn't mean the follow-up GET has been read and recomposed yet: the
        // refresh flips this same LazyColumn to a "Loading immunisations" skeleton (2 rows, nothing
        // to scroll) before the empty result renders, and scrolling into that window fails outright
        // rather than just racing. Wait for the skeleton to clear — the signal the reload actually
        // landed — before scrolling to the section it left behind.
        compose.waitUntilShowing(20_000){compose.onAllNodesWithContentDescription("Loading immunisations").fetchSemanticsNodes().isEmpty()}
        compose.onNode(hasScrollToIndexAction()).performScrollToNode(hasText("Recorded doses"))
        compose.awaitText("No doses recorded yet.")
        compose.onNodeWithContentDescription("Delete Hepatitis B dose").assertDoesNotExist()
    }
}
