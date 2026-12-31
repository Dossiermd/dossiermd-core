package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class CareInsuranceNotificationRetryTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api: FakeApi
    private val base="families/$FAMILY_ID"
    @Before fun setup() {
        ActivePerson.memberId="mem-1"
        val context = androidx.test.core.app.ApplicationProvider.getApplicationContext<android.content.Context>()
        if (!androidx.work.WorkManager.isInitialized()) {
            androidx.work.WorkManager.initialize(context, androidx.work.Configuration.Builder().build())
        }
        api=FakeApi().on("$base/members", """[{"id":"mem-1","display_name":"Robert","is_self":true}]""")
            .on("$base/insurance-policies","[]").on("$base/insurance-claims","[]").on("$base/medical-expenses","[]")
            .on("$base/genetic-variants","[]")
    }
    @After fun teardown(){api.stop();ActivePerson.memberId=null}
    @Test fun aDoseReminderOpensItsPersonsDueDosesAndWritesNothing() {
        api.on("$base/notifications", """[{"id":"dose","kind":"reminder","title":"Dose is due","read":false,"member_id":"mem-1","event_type":"supplement","supplement_id":"item"}]""")
        val repo = api.repository()
        var opened = ""
        compose.renderScreen { NotificationsScreen(repo, testSession(), {}, {}, onOpenDose = { opened = it }) }
        compose.awaitText("Dose is due")
        compose.onNodeWithText("Dose is due").performClick()
        compose.waitUntil(5_000) { opened == "mem-1" }
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") || it.startsWith("PATCH ") || it.startsWith("DELETE ") })
    }
    @Test fun policyDraftSurvivesFailedCreate() {
        // Disclosure exists before its independent policy response arrives.
        api.on("$base/insurance-policies", "[]", bodyDelayMs = 400)
        val repo=api.repository()
        compose.renderScreen { InsuranceScreen(repo,testSession()) }
        compose.awaitText("Manage policies")
        compose.onNodeWithText("Manage policies",substring=true).performScrollTo().performClick()
        compose.awaitText("Add policy")
        // The one "Add policy" is the screen's pinned footer — no scrollable ancestor to scroll.
        compose.onNodeWithText("Add policy").performClick()
        compose.awaitText("Insurer")
        compose.onNodeWithText("Insurer").performTextInput("Meridian")
        api.onMethod("$base/insurance-policies","POST","{}",503)
        compose.onAllNodesWithText("Add policy").onLast().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("Meridian").assertExists()
        api.onMethod("$base/insurance-policies","POST","""{"id":"p1","insurer":"Meridian"}""",200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(20_000){compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()}
        Assert.assertEquals(2,api.requests.count{it=="POST $base/insurance-policies"})
    }
    @Test fun geneticDraftSurvivesFailedCreate() {
        val repo=api.repository()
        compose.renderScreen { GeneticsScreen(repo,testSession()) }
        compose.awaitText("Add variant")
        // "Add variant" is the screen's pinned footer — no scrollable ancestor to scroll.
        compose.onNodeWithText("Add variant").performClick()
        compose.onNodeWithText("Gene").performTextInput("BRCA1")
        api.onMethod("$base/genetic-variants","POST","{}",503)
        compose.onAllNodesWithText("Add variant").onLast().performClick()
        compose.awaitText(KEYED_WRITE_UNKNOWN)
        compose.onNodeWithText("BRCA1").assertExists()
        compose.captureDialog("genetics-save-error")
        api.onMethod("$base/genetic-variants","POST","""{"id":"g1","gene":"BRCA1","member_id":"mem-1","exclude_from_processing":false}""",200)
        compose.onNodeWithText("Retry", substring = false).performClick()
        compose.waitUntil(20_000){compose.onAllNodes(isDialog()).fetchSemanticsNodes().isEmpty()}
        Assert.assertEquals(2,api.requests.count{it=="POST $base/genetic-variants"})
    }
    @Test fun failedSnoozePreservesNotificationAndCanRetry() {
        val path="$base/notifications"
        api.on(path,"""[{"id":"n1","kind":"reminder","title":"Annual review","read":false}]""")
            .on("$path/n1/snooze","{}",503)
        var changed=0
        val repo=api.repository()
        compose.renderScreen { NotificationsScreen(repo,testSession(),{changed++},{}) }
        compose.awaitText("Annual review")
        compose.onNodeWithContentDescription("Actions for Annual review").performClick()
        compose.onNodeWithText("Snooze 1h").performClick()
        compose.awaitText("Could not snooze this notification. Try again.")
        Assert.assertEquals(0,changed)
        compose.onNodeWithText("Annual review").assertExists()
        api.on("$path/n1/snooze","{}")
        compose.onNodeWithContentDescription("Actions for Annual review").performClick()
        compose.onNodeWithText("Snooze 1h").performClick()
        compose.waitUntil(20_000){changed==1}
        Assert.assertEquals(2,api.requests.count{it=="POST $path/n1/snooze"})
    }

    // Tapping a notification whose mark-read write fails (offline or a 5xx) used to never
    // navigate, leaving it permanently un-openable while offline even though its target's data is
    // often already cached. The tap must navigate regardless of the write's outcome.
    @Test fun tappingANotificationNavigatesEvenWhenMarkReadFails() {
        val path="$base/notifications"
        api.on(path,"""[{"id":"n1","kind":"family_history","title":"New family history alert","read":false}]""")
            .onMethod("$path/n1/read","POST","{}",503)
        var navigated=""
        val repo=api.repository()
        compose.renderScreen { NotificationsScreen(repo,testSession(),{},{ navigated=it }) }
        compose.awaitText("New family history alert")
        compose.onNodeWithText("New family history alert").performClick()
        compose.waitUntil(10_000){navigated=="history"}
        compose.awaitText("Could not mark this notification read. Try again.")
    }
}
