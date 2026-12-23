package com.dossiermd.operator

import android.app.Application
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.outlined.Star
import androidx.compose.material3.Text
import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onLast
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import org.junit.Assert.assertEquals
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

private const val AT = "2026-12-23T10:00:00Z"
private const val KEY = "ab12"

/** The places an extension fills, with a stand-in extension. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [35], application = Application::class, qualifiers = "w411dp-h891dp")
class ExtensionTest : ConsolePageHarness() {
    private var waiting = 2
    private var approvals = 0
    private var refuse = false
    private var kind = "block"
    private val suggestion get() = SuggestedAction(
        id = "s",
        kind = kind,
        duration = "24h",
        approve = { approvals++; if (refuse) throw PhoneException("It was already decided.") },
        label = "A suggestion",
        notice = { Text("Block it for a day.") },
        mismatch = "That isn't what this alert names.",
        notApproved = "it wasn't marked approved.",
        unavailable = "You can still turn it down.",
        onDecided = { waiting = 0 },
    )
    override val extension = OperatorExtension(
        pages = listOf(ExtraPage(ConsolePage("extra", "Extra page", Icons.Outlined.Star) { Text("Extra body") }, after = "flags")),
        securityTabs = listOf(
            ExtraSecurityTab("Extra tab", { waiting }) { page, _ -> PageBody { AlertDetail(page, "a", suggestion) } },
        ),
        dataSourceCards = listOf({ Text("Extra card") }),
    )

    private fun alert(state: String = "open") = """{"id":"a","rule_id":"r","title":"Many failed sign-ins","severity":"high",
        "category":"ato","state":"$state","mode":"live","entity_type":"network","entity_key":"$KEY","entity_label":"net-ab12",
        "occurrences":3,"attack_id":"T1110","first_seen_at":"$AT","last_seen_at":"$AT","notify_state":"sent",
        "description":"Too many failures.","runbook":"Check it.","attack_url":"https://attack.mitre.org/",
        "evidence":{"observed":12,"threshold":10,"window_seconds":600}}"""

    private fun openTab(state: String = "open") {
        signIn(mapOf(
            "GET admin/secops/alerts" to """{"items":[]}""",
            "GET admin/secops/alerts/a" to alert(state),
            "GET admin/secops/entities/network/$KEY" to """{"entity_type":"network","entity_key":"$KEY","label":"net-ab12",
                "network":{"network_key":"$KEY","label":"net-ab12","level":"network","successes":1,"failures":9}}""",
            "GET admin/secops/blocks/preview" to """{"level":"network","label":"net-ab12","coverage_days":7,
                "coverage_complete":true,"accounts_seen_lower_bound":1}""",
            "POST admin/secops/blocks" to """{"id":"b","level":"network","label":"net-ab12","enforced":true,
                "created_at":"$AT","expires_at":"$AT"}""",
        ))
        goTo("Security")
        awaitText("Extra tab (2)")
        compose.onNodeWithText("Extra tab (2)").performClick()
    }

    private fun block() {
        awaitText("Duration: 24 hours")
        compose.onAllNodesWithText("Block network").onLast().performClick()
    }

    @Test fun aPageStandsWhereTheExtensionPutsIt() {
        val labels = menu(extension).map { it.label }
        assertEquals(labels.indexOf("Feature flags") + 1, labels.indexOf("Extra page"))
        assertEquals(menu(OperatorExtension()).size + 1, labels.size)
        signIn(emptyMap())
        goTo("Extra page")
        awaitText("Extra body")
    }

    @Test fun aCardStandsOnDataSources() {
        signIn(emptyMap())
        goTo("Data sources")
        awaitText("Extra card")
    }

    @Test fun aSuggestionIsApprovedOnceItsActionWentThrough() {
        openTab()
        awaitText("Duration: 24 hours")
        assertEquals(0, approvals)
        block()
        awaitText("Approved.")
        assertEquals(1, approvals)
        assertEquals("24h", console.sent["admin/secops/blocks"]!!["duration"].asString)
        compose.onNodeWithText("Review suggested action").assertDoesNotExist()
    }

    @Test fun aRefusedApprovalIsSaidAndTheActionIsNotOfferedAgain() {
        refuse = true
        openTab()
        block()
        awaitText("The action went through, but it wasn't marked approved. It was already decided.")
        compose.onNodeWithText("Review suggested action").assertDoesNotExist()
    }

    @Test fun anApprovedSuggestionStaysDoneWhenItsAlertIsClosedAndReopened() {
        openTab()
        block()
        awaitText("Approved.")
        console.answers["GET admin/secops/alerts/a"] = alert("resolved")
        compose.onNodeWithContentDescription("Refresh").performClick()
        awaitText("Reopen")
        compose.onNodeWithText("Approved.").performScrollTo().assertIsDisplayed()
        console.answers["GET admin/secops/alerts/a"] = alert()
        compose.onNodeWithContentDescription("Refresh").performClick()
        awaitText("Block this network")
        compose.onNodeWithText("Approved.").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Duration: 24 hours").assertDoesNotExist()
    }

    @Test fun theSameActionTakenOnItsOwnApprovesNothing() {
        openTab()
        awaitText("Duration: 24 hours")
        compose.onNodeWithText("Cancel").performClick()
        compose.onNodeWithText("Review suggested action").performScrollTo().assertIsDisplayed()
        tap("Block this network")
        awaitText("Duration: 1 hour")
        compose.onAllNodesWithText("Block network").onLast().performClick()
        await { console.sent.containsKey("admin/secops/blocks") }
        compose.waitForIdle()
        assertEquals(0, approvals)
    }

    @Test fun aSuggestionForSomethingElseOpensNoForm() {
        kind = "secure"
        openTab()
        awaitText("That isn't what this alert names.")
        compose.onNodeWithText("Review suggested action").assertDoesNotExist()
    }

    @Test fun aClosedAlertTakesNoSuggestion() {
        openTab(state = "resolved")
        awaitText("This alert is no longer open, so the suggested action can't be taken here. You can still turn it down.")
    }
}
