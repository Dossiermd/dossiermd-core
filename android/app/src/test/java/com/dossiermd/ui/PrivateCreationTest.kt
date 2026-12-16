package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import javax.crypto.spec.SecretKeySpec
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

/** Real JSON refusals keep captures, pending reviews, credentials and unrelated queued work.
 * Twins: iOS PrivateCreationTests, web components/PrivateCreation.test.tsx;
 * server omission policy: tests/test_intake.py and test_private_creation_pg.py. */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class PrivateCreationTest {
    @get:Rule val cleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()
    private val base = "families/$FAMILY_ID"
    private val copy = "New items follow this family's privacy setting."

    @Test fun createBodiesOmitUnchosenPrivacy() {
        for (body in creationBodies()) {
            assertFalse(body.javaClass.simpleName, Gson().toJsonTree(body).asJsonObject.has("exclude_from_processing"))
        }
    }

    @Test fun createBodiesKeepBothDeliberatePrivacyChoices() {
        for (privacy in listOf(false, true)) {
            for (body in creationBodies(privacy)) {
                val json = Gson().toJsonTree(body).asJsonObject
                assertEquals(body.javaClass.simpleName, privacy, json.get("exclude_from_processing").asBoolean)
            }
        }
    }

    @Test fun geneticCreationRetainsItsStrongerPrivateDefaultAndExplicitOptIn() {
        val body = GeneticVariantCreate(member_id = "mem-1", gene = "BRCA1")
        assertTrue(Gson().toJsonTree(body).asJsonObject.get("exclude_from_processing").asBoolean)
        assertFalse(Gson().toJsonTree(body.copy(exclude_from_processing = false)).asJsonObject.get("exclude_from_processing").asBoolean)
    }

    private fun creationBodies(privacy: Boolean? = null): List<Any> {
        val record = RecordCreate(member_id = "mem-1", record_type = "condition", title = "Synthetic condition")
        val supplement = SupplementCreate(member_id = "mem-1", name = "Synthetic medication")
        val panel = LabPanelCreate(member_id = "mem-1", panel_type = "custom", panel_name = "Synthetic panel", collected_on = "2026-10-21")
        val treatment = TreatmentCycleCreate(member_id = "mem-1", regimen = "Synthetic treatment", started_on = "2026-10-21", cycle_length_days = 21)
        val cycle = CycleLogCreate(member_id = "mem-1", logged_on = "2026-10-21")
        return if (privacy == null) listOf(record, supplement, panel, treatment, cycle) else listOf(
            record.copy(exclude_from_processing = privacy),
            supplement.copy(exclude_from_processing = privacy),
            panel.copy(exclude_from_processing = privacy),
            treatment.copy(exclude_from_processing = privacy),
            cycle.copy(exclude_from_processing = privacy),
        )
    }

    @Test fun voice404KeepsReview() = refusal("voice", 404)
    @Test fun voice409KeepsReview() = refusal("voice", 409)
    @Test fun voice422KeepsReview() = refusal("voice", 422)
    @Test fun intake404KeepsAnswers() = refusal("local", 404)
    @Test fun intake409KeepsAnswers() = refusal("local", 409)
    @Test fun intake422KeepsAnswers() = refusal("local", 422)
    @Test fun pending404NeverReportsApplied() = refusal("pending", 404)
    @Test fun pending409NeverReportsApplied() = refusal("pending", 409)
    @Test fun pending422NeverReportsApplied() = refusal("pending", 422)

    private fun refusal(kind: String, status: Int) {
        val api = FakeApi()
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        val repo = api.authenticatedRepository(vault)
        compose.runSessionIo {
            repo.tokens.save(TokenPair("valid-access", "valid-refresh"))
            vault.setActiveScope("user-1", FAMILY_ID)
            vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "saved-history")
            vault.queue("user-1").enqueue(OfflineQueue.PendingWrite("capture-key", "measurement", FAMILY_ID, "measurements", """{"member_id":"mem-1","metric_type":"weight","value":70}""", 1792584000000L))
        }
        val queue = compose.runSessionIo { vault.queue("user-1").snapshot() }
        val generation = repo.tokens.displayGeneration()
        var done = 0
        val path = when (kind) { "voice" -> "$base/voice-intent/apply-batch"; "local" -> "$base/members/mem-1/intake-submissions"; else -> "$base/intake-submissions/sub-1/apply" }
        api.onMethod(path, "POST", """{"detail":"This submission needs review."}""", statusCode = status)
        try {
            if (kind == "voice") {
                api.on("$base/members", """[{"id":"mem-1","display_name":"Alex","is_self":true}]""")
                api.onMethod("$base/voice-intent", "POST", """{"kind":"supplement","confidence":0.9,"summary":"Synthetic capture","transcript":"Synthetic capture","member_id":"mem-1","member_name":"Alex","supplement_name":"Synthetic capture","candidates":[],"journal_tags":[],"food_items":[]}""")
                compose.renderScreen { VoiceAssistant(repo, testSession(), { done++ }, initialMemberId = "mem-1") }
                compose.awaitText("Type instead")
                compose.onNodeWithText("Type instead").performClick()
                compose.onNodeWithText("Type what to log").performScrollTo().performTextInput("Synthetic capture")
                compose.onNodeWithText("Parse").performClick()
                compose.awaitText(copy)
                compose.onNodeWithTag("voice-confirm-save").performClick()
            } else if (kind == "local") {
                api.on("$base/intake-catalog", """{"version":1,"groups":[{"key":"demographics","label":"About you","kind":"fields","questions":[{"id":"sex","group":"demographics","kind":"text","label":"Sex"}]}]}""")
                compose.renderScreen { IntakeWizard(repo, FAMILY_ID, "mem-1", "Alex", onDismiss = {}, onApplied = { done++ }) }
                compose.awaitText("About you")
                compose.onNodeWithText("Sex").performTextInput("female")
                compose.onNodeWithText("Next").performClick()
                compose.awaitText(copy)
                compose.onNodeWithText("Submit").performClick()
            } else {
                api.on("$base/intake-submissions", """[{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-21T12:00:00Z"}]""")
                api.on("$base/intake-submissions/sub-1", """{"id":"sub-1","member_id":"mem-1","status":"pending","source":"link","created_at":"2026-10-21T12:00:00Z","summary":{"conditions":1},"answers":{"conditions":[{"label":"Synthetic capture"}]}}""")
                compose.renderScreen { IntakePendingReviewSection(repo, testSession(), FAMILY_ID, "mem-1", onReviewed = { done++ }) }
                compose.awaitText(copy)
                // The answers are read when opened, and Approve waits for them.
                compose.onNodeWithText(INTAKE_VIEW_DETAILS).performClick()
                compose.awaitText("Synthetic capture")
                compose.onNodeWithText("Approve").performClick()
            }
            compose.awaitUiWithFrames { api.requests.count { it == "POST $path" } == 1 }
            // A keyed create answered by DossierMD's own JSON 404/409 spends its key: the attempt is parked
            // with "can't be retried" and a way to start a new entry. A 422 leaves it correctable, and the
            // pending review is not a keyed create at all.
            val spent = kind != "pending" && status in setOf(404, 409)
            compose.awaitText(
                when {
                    spent -> KEYED_WRITE_SPENT
                    kind == "pending" && status == 404 -> "This submission is no longer available."
                    else -> "This submission needs review."
                },
            )
            if (spent) {
                compose.onNodeWithText("Start a new entry").assertExists()
                compose.onAllNodesWithText("Retry", substring = false).assertCountEquals(0)
            }
            assertEquals(0, done)
            if (kind == "local" && !spent) { compose.onNodeWithText("Back").performClick(); compose.onNodeWithText("female").assertExists() }
            if (kind == "voice" && !spent) compose.onNodeWithTag("voice-confirm-save").assertIsEnabled()
            if (kind == "pending") { compose.onNodeWithText("Intake to review (1)").assertExists(); compose.onNodeWithText("Synthetic capture", substring = true).assertExists() }
            compose.runSessionIo {
                assertEquals(queue, vault.queue("user-1").snapshot())
                assertEquals("saved-history", vault.read("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES)?.first)
                assertEquals("valid-access", repo.tokens.accessToken()); assertEquals("valid-refresh", repo.tokens.refreshToken())
                assertEquals(generation, repo.tokens.displayGeneration())
            }
            assertFalse(api.requests.any { it.contains("auth/refresh") })
            assertEquals(1, api.requests.count { it == "POST $path" })
            assertFalse(api.requestBodies.last { it.second == path }.third.contains("exclude_from_processing"))
        } finally { api.stop(); OfflineState.markOnline() }
    }
}
