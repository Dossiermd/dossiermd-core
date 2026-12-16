package com.dossiermd.ui

import androidx.activity.ComponentActivity
import androidx.activity.compose.BackHandler
import androidx.activity.compose.LocalActivity
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.StateRestorationTester
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.AnnotatedString
import com.dossiermd.ui.help.Block
import com.dossiermd.ui.help.HelpScreen
import com.dossiermd.ui.help.helpArticle
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class HelpAdaptiveTest {
    @get:Rule val compose = createComposeRule()

    @Test fun emailHelpRequiresReviewBeforeReceivingAndExplainsEachSenderState() {
        val article = helpArticle("email-in")!!
        val steps = article.body.filterIsInstance<Block.Steps>().flatMap { it.items }
        assertTrue(steps.contains("Review the current email-processing policy, including where emails are processed and how long the provider keeps them."))
        assertTrue(steps.contains("Choose Agree and turn on Email-in, or Not now to leave setup without changing anything."))
        assertTrue(steps.contains("Copy your new forwarding address and update any forwarding rules to use it."))
        val prose = article.body.filterIsInstance<Block.Para>().map { it.text }
        assertTrue(prose.contains("Turn on Email-in to get your forwarding address, then add the address you will forward from."))
        assertTrue(steps.indexOf("Review the current email-processing policy, including where emails are processed and how long the provider keeps them.") < steps.indexOf("Copy your new forwarding address and update any forwarding rules to use it."))
        assertTrue(prose.contains(trustedSenderExplanation("own", false, "your sender address")))
        assertTrue(prose.contains(trustedSenderExplanation("own", true, "")))
        assertTrue(prose.contains(trustedSenderExplanation("accepted", false, "")))
        assertTrue(prose.contains("If Settings shows this warning, follow it: " + ATTACHMENTS_UNSCANNED_NOTE))
    }

    private val first = helpArticle("recovery-and-access")!!
    private val second = helpArticle("how-encryption-works")!!

    // Twins: web helpImportCopy.test.tsx ↔ iOS HelpContentTests.swift.
    private fun prose(slug: String) = helpArticle(slug)!!.body.joinToString(" ") { block ->
        when (block) {
            is Block.Para -> block.text
            is Block.Callout -> block.text
            is Block.Steps -> block.items.joinToString(" ")
            is Block.Bullets -> block.items.joinToString(" ")
            else -> ""
        }
    }

    // Twins: web HelpCenter.test.tsx ↔ iOS HelpContentTests.swift.
    @Test fun physicianReportHelpNamesEntriesStepsAccessKindsAndTheNativeHold() {
        val article = helpArticle("physician-report")!!
        assertEquals(
            "Share chosen parts of one person's record with a doctor, from Reports, Sharing & access or the person's page.",
            article.summary,
        )
        val text = prose("physician-report")
        assertTrue(text.contains("Start from any of three places: Reports, Sharing & access, or a person's page. Each one opens the same \"Share with a doctor\" steps."))
        val steps = article.body.filterIsInstance<Block.Steps>().flatMap { it.items }
        assertEquals(
            listOf(
                "Person: choose who the report is about.",
                "Sections: tick what to include, and set how long the link stays valid.",
                "Review: check exactly what your doctor will see. Nothing is shared until you have reviewed it.",
                "Delivery: create a protected link, print or save a PDF, or email the link to a care-team contact.",
            ),
            steps,
        )
        assertTrue(text.contains("The email contains the link only. Send the password separately, by a text or a call."))
        assertTrue(text.contains("Use the web app to review and share this report. You can still manage existing links here."))
        val kinds = article.body.filterIsInstance<Block.Bullets>().flatMap { it.items }
        assertEquals(ACCESS_KINDS.map { "${it.label}: ${it.copy}" }, kinds)
        assertTrue(!text.contains("Share with a physician"))
    }

    @Test fun portabilityHelpNamesActionsAndConditionalRecovery() {
        val archive = prose("portable-archive")
        assertTrue(archive.contains("Download my archive"))
        assertTrue(!archive.contains("Download .zip"))
        for (text in listOf(
            "On hosted accounts,",
            "On self-hosted instances, an operator may enable archive upload after the required security checks. It appears only when available to your account.",
            "Archive merge is additive and is not encrypted-backup restore.",
            "An optional archive passphrase protects the downloaded archive; it is separate from your recovery phrase. A forgotten archive passphrase cannot be recovered.",
            "Keep an unprotected ZIP in a secure location for direct offline viewing; the protected download cannot be opened directly in the offline viewer.",
        )) assertTrue(text, archive.contains(text))
        val backup = prose("backup-restore")
        for (text in listOf(
            "Download encrypted backup",
            "An encrypted backup needs the recovery phrase that matches that backup. It does not contain login accounts.",
            "Restoring an encrypted backup requires an instance operator and the matching recovery phrase.",
            "You cannot upload a backup to restore it yourself.",
            "Do not send recovery phrases, archive passphrases or medical files in a support ticket.",
        )) assertTrue(text, backup.contains(text))
    }

    @Test fun advancedHelpSeparatesJsonAndFhirContents() {
        val text = prose("export-import")
        for (sentence in listOf(
            "JSON includes people, relationships, medical records and document metadata, without original file bytes.",
            "FHIR includes Patient resources and mapped medical records. It does not include the relationship graph, uploaded-document metadata or original file bytes.",
            "not a guarantee that every domain maps to FHIR",
            "GET /families/{id}/export?fmt=json|fhir",
            "dossiermd export --family <id> --format json",
            "dossiermd export --family <id> --format fhir",
            "X-Step-Up-Token",
        )) assertTrue(sentence, text.contains(sentence))
    }

    @Test fun portabilityHelpActionsUseRealAccountRoutes() {
        for ((slug, label, route) in listOf(
            Triple("portable-archive", "Open Your data", "your-data"),
            Triple("backup-restore", "Open Support", "support"),
            Triple("members-and-seats", "Plan & limits", "plan"),
        )) {
            val action = helpArticle(slug)!!.body.filterIsInstance<Block.Action>().single { it.label == label }
            assertEquals(route, action.route)
        }
        assertTrue(prose("members-and-seats").contains("On hosted accounts,"))
        assertTrue(prose("members-and-seats").contains("Backup and export remain available on every plan and when billing is off."))
    }

    @Test fun recoveryHelpHidesOnlyTheUnavailableSupportAction() {
        compose.renderScreen(heightDp = 900) {
            HelpScreen(onNavigate = {}, isRouteEnabled = { it != "support" })
        }
        // A partial query: typing the whole title makes the search field itself match the title selector below.
        compose.onNodeWithText("Search help").performTextInput("Encrypted backup")
        compose.onNodeWithText(helpArticle("backup-restore")!!.title).performClick()
        compose.onNodeWithText("Open Your data").performScrollTo().assertExists()
        compose.onNodeWithText("Open Support").assertDoesNotExist()
    }

    @Test fun unknownArticleRecoversIntoFocusedSearch() {
        compose.renderScreen(theme = ThemeMode.DARK, widthDp = 390, heightDp = 900, fontScale = 2f, highContrast = true) {
            HelpScreen(onNavigate = {}, initialSlug = "no-such-article")
        }
        compose.onNodeWithText("Article not found").assertIsDisplayed()
        compose.onNodeWithText("This help article is unavailable.").assertIsDisplayed()
        compose.capture("help-article-not-found-high-contrast-large")
        compose.onNodeWithText("Search help").performScrollTo().performClick()
        compose.onNode(hasSetTextAction()).assertIsFocused().performTextInput("share with doctor")
        compose.onAllNodes(hasClickAction() and hasText("Share a health report with a physician", substring = true))[0]
            .assertExists()
    }

    @Test fun doctorIntentRanksTheReportFirstOnDarkTablet() {
        compose.renderScreen(theme = ThemeMode.DARK, widthDp = 840, heightDp = 900) { HelpScreen(onNavigate = {}) }
        compose.onNodeWithText("Search help").performTextInput("share with doctor")
        val report = compose.onNodeWithText(helpArticle("physician-report")!!.title)
        val document = compose.onNodeWithText(helpArticle("share-document")!!.title)
        report.assertIsDisplayed()
        document.assertIsDisplayed()
        assertTrue(report.fetchSemanticsNode().boundsInRoot.top < document.fetchSemanticsNode().boundsInRoot.top)
        compose.capture("help-search-doctor-tablet-dark")
    }

    @Test fun unknownArticleBrowseActionRestoresTopics() {
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            HelpScreen(onNavigate = {}, initialSlug = "no-such-article")
        }
        compose.onNodeWithText("Article not found").assertIsDisplayed()
        compose.onNode(hasSetTextAction()).performTextInput("doctor report")
        compose.onNodeWithText(helpArticle("physician-report")!!.title).assertExists()
        compose.onNodeWithText("Browse help").performClick()
        compose.onNodeWithText("Article not found").assertDoesNotExist()
        compose.onNode(hasSetTextAction()).assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")))
        compose.onNodeWithText("Hide all topics").assertExists()
    }

    @Test fun unknownArticleSearchActionClearsPriorQueryOnTablet() {
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            HelpScreen(onNavigate = {}, initialSlug = "no-such-article")
        }
        compose.onNode(hasSetTextAction()).performTextInput("doctor report")
        compose.onNodeWithText(helpArticle("physician-report")!!.title).assertExists()
        compose.onNodeWithText("Article not found").assertIsDisplayed()
        compose.onNode(hasText("Search help") and hasClickAction() and !hasSetTextAction()).performClick()
        compose.onNode(hasSetTextAction()).assertIsFocused()
            .assert(SemanticsMatcher.expectValue(SemanticsProperties.EditableText, AnnotatedString("")))
        compose.onNodeWithText("Article not found").assertDoesNotExist()
        compose.onNodeWithText("Browse all topics").assertExists()
    }

    @Test fun hiddenInitialSelectionClearsInsteadOfShowingUnknownRecovery() {
        var enabled by mutableStateOf(false)
        compose.renderScreen(heightDp = 900) {
            HelpScreen(onNavigate = {}, initialSlug = "genetics",
                isRouteEnabled = { it != "genetics" || enabled })
        }
        compose.onNodeWithText("Article not found").assertDoesNotExist()
        compose.onNodeWithText("Search help").assertExists()
        compose.runOnIdle { enabled = true }
        compose.onNodeWithText("Search help").assertExists()
        compose.onNodeWithText(helpArticle("genetics")!!.title).assertDoesNotExist()
    }

    // Votes go to the operators of a hosted service; off when the `feedback` flag is.
    @Test fun voteRowFollowsShowVotes() {
        compose.renderScreen(heightDp = 1600) { HelpScreen(onNavigate = {}, initialSlug = "genetics") }
        compose.onNodeWithText("Was this helpful?").assertExists()
    }

    @Test fun voteRowIsAbsentWhenVotesAreOff() {
        compose.renderScreen(heightDp = 1600) {
            HelpScreen(onNavigate = {}, initialSlug = "genetics", showVotes = false)
        }
        compose.onNodeWithText(helpArticle("genetics")!!.title).assertExists()
        compose.onNodeWithText("Was this helpful?").assertDoesNotExist()
    }

    @Test fun whitespaceBrowsesAndMissingTermUsesExactCopy() {
        compose.renderScreen(widthDp = 390, heightDp = 900) { HelpScreen(onNavigate = {}) }
        for (query in listOf("   ", "\u00a0", "\ufeff")) {
            compose.onNodeWithText("Search help").performTextReplacement(query)
            compose.onNodeWithText("Browse all topics").assertExists()
        }
        compose.onNodeWithText("Search help").performTextReplacement("doctor nonexistentword")
        compose.onNodeWithText("No articles match all those words. Try fewer words or browse a topic.")
            .assertIsDisplayed()
        compose.capture("help-search-and-no-results-phone")
    }

    @Test fun privateRegimenHelpUsesTheEditorDisclosure() {
        val prose = helpArticle("data-tiers")!!.body.filterIsInstance<Block.Bullets>().flatMap { it.items }.joinToString(" ")
        assertTrue(prose.contains(REGIMEN_PRIVACY_COPY))
    }

    @Test fun invitationHelpExplainsInboxProofBeforeAcceptanceAndGraduation() {
        val members = helpArticle("members-and-seats")!!.body
            .filterIsInstance<com.dossiermd.ui.help.Block.Para>().map { it.text }
        assertTrue(helpArticle("members-and-seats")!!.body
            .filterIsInstance<com.dossiermd.ui.help.Block.Callout>().any { it.text == "One account belongs to one family. If your account already belongs to a family, you cannot accept an invitation to another family." })
        assertTrue(members.contains("They'll need a code sent to the invited email address before they can accept."))
        assertTrue(members.contains("Open the invitation in your browser, then enter the newest code sent to the invited email address. Already have an account? Sign in first; you still confirm your inbox before accepting."))
        assertTrue(members.contains("A handover invitation creates their account and moves their record after they confirm the code sent to the invited email address and finish setting up their account."))
        val email = helpArticle("change-email")!!.body
            .filterIsInstance<com.dossiermd.ui.help.Block.Para>().map { it.text }
        assertTrue(email.contains("Accounts created through an invitation are verified when you confirm the invitation code."))
        assertTrue(email.none { it.contains("start Unverified too") })
    }

    // Twin: web HelpCenter.test.tsx and iOS HelpContentTests.swift.
    @Test
    fun apiHelpUsesTheStaticReferenceSentence() {
        val prose = helpArticle("using-the-api")!!.body.filterIsInstance<Block.Para>().joinToString(" ") { it.text }
        assertTrue(prose.contains("The API reference is at https://docs.dossiermd.com/reference/api/dossiermd-api. Ready-to-run example scripts ship in the repository under examples/api/."))
        assertTrue(!prose.contains("interactive reference lives"))
    }

    @Test
    fun apiHelpActionOpensApiKeysWithTheSharedLabel() {
        var navigation: String? = null
        compose.renderScreen(heightDp = 900) { HelpScreen(onNavigate = { navigation = it }) }
        compose.onNodeWithText("Search help").performTextInput("api key")
        compose.onNodeWithText(helpArticle("using-the-api")!!.title).performClick()
        compose.onNodeWithText("Open API keys").performScrollTo().performClick()
        assertEquals("api-keys", navigation)
    }

    @Test
    fun at840KeepsBrowseListAndReplacesTheRealArticleInPlace() {
        var navigation: String? = null
        val votes = mutableListOf<Pair<String, Boolean>>()
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            HelpScreen(
                onNavigate = { navigation = it },
                onVote = { slug, helpful -> votes.add(slug to helpful) },
            )
        }

        compose.onNodeWithText("Search help").assertExists()
        compose.onNodeWithText(first.title).performClick()

        compose.onNodeWithText("Search help").assertExists()
        compose.onAllNodesWithText(first.title).assertCountEquals(2)
        compose.onNode(hasText(first.title) and isSelectable()).assertIsSelected()
        compose.onNode(hasText(second.title) and isSelectable()).assertIsNotSelected()
        val listLeft = compose.onNodeWithText("Search help").fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onAllNodesWithText(first.title)[1]
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("article detail must be right of the retained browser", detailLeft > listLeft)
        compose.capture("help-adaptive-840-article-pane")
        compose.onNodeWithText("Your recovery phrase").performScrollTo().assertExists()
        compose.onNodeWithText("‹ The activity log").performScrollTo().assertExists()
        assertEquals(null, navigation)
        compose.onNodeWithText("Open Settings").performScrollTo().performClick()
        assertEquals("settings", navigation)
        compose.onNodeWithText("👍 Yes").performScrollTo().performClick()
        assertEquals(listOf("recovery-and-access" to true), votes)

        compose.onNode(hasText(second.title) and isSelectable()).performClick()
        compose.onAllNodesWithText(second.title).assertCountEquals(2)
        compose.onAllNodesWithText(first.title).assertCountEquals(1)
        compose.onNode(hasText(first.title) and isSelectable()).assertIsNotSelected()
        compose.onNode(hasText(second.title) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("The keys").performScrollTo().assertExists()
        compose.onNodeWithText("What is encrypted (data tiers) ›").performScrollTo().assertExists()
        assertEquals("settings", navigation)
    }

    @Test
    fun at1024CapturesTheSelectedArticlePane() {
        compose.renderScreen(widthDp = 1024, heightDp = 768) {
            HelpScreen(onNavigate = {})
        }

        compose.onNodeWithText("Search help").assertExists()
        compose.onNodeWithText(first.title).performClick()
        compose.onNodeWithText("Search help").assertExists()
        compose.onAllNodesWithText(first.title).assertCountEquals(2)
        compose.onNode(hasText(first.title) and isSelectable()).assertIsSelected()
        compose.onNodeWithText("Your recovery phrase").assertExists()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        val listLeft = compose.onNodeWithText("Search help").fetchSemanticsNode().boundsInRoot.left
        val detailLeft = compose.onAllNodesWithText(first.title)[1]
            .fetchSemanticsNode().boundsInRoot.left
        assertTrue("article detail must be right of the retained browser", detailLeft > listLeft)
        compose.capture("help-adaptive-1024-article-pane")
    }

    @Test
    fun at839KeepsTheExclusiveArticleAndCompactBackAffordance() {
        var navigation: String? = null
        val votes = mutableListOf<Pair<String, Boolean>>()
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            HelpScreen(
                onNavigate = { navigation = it },
                onVote = { slug, helpful -> votes.add(slug to helpful) },
            )
        }

        compose.onNodeWithText(first.title).performClick()
        compose.onNodeWithText("Search help").assertDoesNotExist()
        compose.onNodeWithText("Your recovery phrase").performScrollTo().assertExists()
        compose.onNodeWithText("‹ The activity log").performScrollTo().assertExists()
        assertEquals(null, navigation)
        compose.onNodeWithText("Open Settings").performScrollTo().performClick()
        assertEquals("settings", navigation)
        compose.onNodeWithText("👍 Yes").performScrollTo().performClick()
        assertEquals(listOf("recovery-and-access" to true), votes)
        compose.onNodeWithContentDescription("Back").performClick()
        compose.onNodeWithText("Search help").assertExists()
    }

    @Test
    fun at840SearchThatRemovesSelectedRowClearsTheDetail() {
        compose.renderScreen(widthDp = 840, heightDp = 900) { HelpScreen(onNavigate = {}) }

        compose.onNodeWithText(first.title).performClick()
        compose.onNodeWithText("Your recovery phrase").assertExists()
        compose.onNodeWithText("Search help").performTextInput("genetics")

        compose.onNodeWithText(first.title).assertDoesNotExist()
        compose.onNodeWithText("Select an article").assertExists()
    }

    @Test
    fun at839SystemBackReturnsToBrowserBeforeLeavingHelp() {
        lateinit var activity: ComponentActivity
        var atHelp by mutableStateOf(true)
        compose.renderScreen(widthDp = 839, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atHelp) { atHelp = false }
            if (atHelp) HelpScreen(onNavigate = {}) else androidx.compose.material3.Text("Outside help")
        }

        compose.onNodeWithText(first.title).performClick()
        compose.onNodeWithText("Search help").assertDoesNotExist()
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Search help").assertExists()
        compose.onNodeWithText("Outside help").assertDoesNotExist()

        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside help").assertExists()
    }

    @Test
    fun at840SystemBackLeavesHelpInsteadOfClearingSelection() {
        lateinit var activity: ComponentActivity
        var atHelp by mutableStateOf(true)
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            activity = LocalActivity.current as ComponentActivity
            BackHandler(atHelp) { atHelp = false }
            if (atHelp) HelpScreen(onNavigate = {}) else androidx.compose.material3.Text("Outside help")
        }

        compose.onNodeWithText(first.title).performClick()
        compose.onNodeWithContentDescription("Back").assertDoesNotExist()
        compose.runOnIdle { activity.onBackPressedDispatcher.onBackPressed() }
        compose.onNodeWithText("Outside help").assertExists()
    }

    @Test
    fun at840RestoresOnlyAStillVisibleArticleSelection() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DossierMDTheme { HelpScreen(onNavigate = {}) }
        }

        compose.onNodeWithText(first.title).performClick()
        compose.onAllNodesWithText(first.title).assertCountEquals(2)
        restoration.emulateSavedInstanceStateRestore()
        compose.onNodeWithText("Search help").assertExists()
        compose.onAllNodesWithText(first.title).assertCountEquals(2)
        compose.onNode(hasText(first.title) and isSelectable()).assertIsSelected()
    }

    @Test
    fun at840RestoreRejectsAnArticleThatBecameFeatureForbidden() {
        RuntimeEnvironment.setQualifiers("+w840dp-h900dp")
        RuntimeEnvironment.setFontScale(1f)
        var geneticsEnabled by mutableStateOf(true)
        val restoration = StateRestorationTester(compose)
        restoration.setContent {
            DisposableEffect(Unit) {
                onDispose { geneticsEnabled = false }
            }
            DossierMDTheme {
                HelpScreen(
                    onNavigate = {},
                    isRouteEnabled = { route -> route != "genetics" || geneticsEnabled },
                )
            }
        }

        val gatedArticle = helpArticle("genetics")!!
        compose.onNodeWithText("Browse all topics").performScrollTo().performClick()
        compose.onNodeWithText(gatedArticle.title).performScrollTo().performClick()
        compose.onAllNodesWithText(gatedArticle.title).assertCountEquals(2)
        restoration.emulateSavedInstanceStateRestore()

        compose.onNodeWithText(gatedArticle.title).assertDoesNotExist()
        compose.onNodeWithText("Select an article").assertExists()
        compose.runOnIdle { geneticsEnabled = true }
        compose.onNodeWithText("Browse all topics").performScrollTo().performClick()
        compose.onAllNodesWithText(gatedArticle.title).assertCountEquals(1)
        compose.onNode(hasText(gatedArticle.title) and isSelectable()).assertIsNotSelected()
    }

    @Test
    fun hidingASelectedFeatureClearsItBeforeTheFeatureReturns() {
        var geneticsEnabled by mutableStateOf(true)
        val gatedArticle = helpArticle("genetics")!!
        compose.renderScreen(widthDp = 840, heightDp = 900) {
            HelpScreen(
                onNavigate = {},
                isRouteEnabled = { route -> route != "genetics" || geneticsEnabled },
            )
        }

        compose.onNodeWithText("Browse all topics").performScrollTo().performClick()
        compose.onNodeWithText(gatedArticle.title).performScrollTo().performClick()
        compose.onAllNodesWithText(gatedArticle.title).assertCountEquals(2)
        compose.runOnIdle { geneticsEnabled = false }
        compose.onNodeWithText(gatedArticle.title).assertDoesNotExist()
        compose.runOnIdle { geneticsEnabled = true }

        compose.onNodeWithText("Search help").assertExists()
        compose.onAllNodesWithText(gatedArticle.title).assertCountEquals(1)
        compose.onNode(hasText(gatedArticle.title) and isSelectable()).assertIsNotSelected()
    }
}
