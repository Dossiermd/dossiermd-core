package com.dossiermd.ui.screens

import com.dossiermd.ui.SessionHarnessCleanupRule
import androidx.compose.ui.semantics.SemanticsActions
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.text.TextLayoutResult
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.ui.performClick
import androidx.compose.ui.test.assertHasNoClickAction
import androidx.compose.ui.test.assertCountEquals
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.OfflineQueue
import com.dossiermd.ui.theme.ThemeMode
import java.time.LocalDate
import java.time.Instant
import javax.crypto.KeyGenerator
import org.junit.rules.TemporaryFolder
import com.dossiermd.ui.*
import kotlinx.coroutines.runBlocking
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class AllEntriesTest {
    @get:org.junit.Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    @get:Rule val temp = TemporaryFolder()
    private lateinit var api: FakeApi
    @Before fun setup() {
        ActivePerson.memberId = null
        api = FakeApi().on("families/$FAMILY_ID/members", """[{"id":"m1","display_name":"Robert Ellison","user_id":"user-1"}]""")
            .on("families/$FAMILY_ID/measurements", """[{"id":"r1","member_id":"m1","metric_type":"weight","value":70.0,"unit":"kg","measured_at":"2026-09-07T07:00:00Z","source":"voice"}]""")
            .on("families/$FAMILY_ID/sleep-entries", """[{"id":"s1","member_id":"m1","night_of":"2026-09-06","duration_min":480.0,"source":"manual"}]""")
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId = null }
    @Test fun sourceFilterKeepsProvenanceAndOpensDomain() {
        val vm = testViewModel(api.repository())
        var target = ""
        compose.renderScreen { AllEntriesScreen(vm, testSession(), { target = it }, LocalDate.parse("2026-09-07")) }
        compose.awaitText("Weight 70 kg")
        compose.onAllNodesWithText("Typed").onFirst().performClick()
        compose.onNodeWithText("Weight 70 kg").assertDoesNotExist()
        compose.onNodeWithText("All").performClick()
        compose.onNodeWithText("Weight 70 kg").performClick()
        // The chart of the series you tapped, not whichever series the person logged last.
        Assert.assertEquals("measurements/m1?metric=weight", target)
        Assert.assertEquals("m1", ActivePerson.memberId)
        compose.capture("all-entries")
    }
    @Test fun malformedDomainDoesNotEraseOtherEntries() = runBlocking {
        api.on("families/$FAMILY_ID/measurements", "invalid-json")
        val result = loadEntryFeed(api.repository(), testSession(), "2026-09-01", "2026-09-07", 100)
        Assert.assertTrue(result.unavailable.contains("Measurements"))
        Assert.assertTrue(result.entries.any { it.id == "sleep:s1" })
    }
    @Test fun unknownProvenanceIsNotCalledTypedOrDevice() {
        Assert.assertEquals("Other", feedSource(null))
        Assert.assertEquals("Other", feedSource("lab_import"))
        Assert.assertEquals("Spoken", feedSource("voice"))
    }
    @Test fun omittedNullAndBlankWorkoutSourcesHaveNoProvenanceOrEmptySubtitleSegment() {
        api.on("families/$FAMILY_ID/measurements", "[]")
            .on("families/$FAMILY_ID/sleep-entries", "[]")
            .on("families/$FAMILY_ID/workout-sessions", """[
                {"id":"omitted","member_id":"m1","performed_on":"2026-09-07","activity_type":"walking","title":"Omitted source","status":"completed","exercises":[]},
                {"id":"null","member_id":"m1","performed_on":"2026-09-07","activity_type":"walking","title":"Null source","status":"completed","exercises":[],"source":null},
                {"id":"blank","member_id":"m1","performed_on":"2026-09-07","activity_type":"walking","title":"Blank source","status":"completed","exercises":[],"source":""},
                {"id":"manual","member_id":"m1","performed_on":"2026-09-07","activity_type":"walking","title":"Recorded manual source","status":"completed","exercises":[],"source":"manual"}
            ]""")
        val repo = api.repository()
        val entries = runBlocking {
            loadEntryFeed(repo, testSession(), "2026-09-01", "2026-09-07", 100).entries.associateBy { it.id }
        }
        for (id in listOf("omitted", "null", "blank")) {
            val entry = entries.getValue("workout:$id")
            Assert.assertEquals("", entry.provenance)
            Assert.assertEquals("Other", feedSource(entry.source))
        }
        Assert.assertEquals("Manual", entries.getValue("workout:manual").provenance)
        val vm = testViewModel(repo)
        compose.renderScreen { AllEntriesScreen(vm, testSession(), {}, LocalDate.parse("2026-09-07")) }
        for (title in listOf("Omitted source", "Null source", "Blank source", "Recorded manual source")) compose.awaitText(title)
        compose.onAllNodesWithText("Robert Ellison", substring = false).assertCountEquals(3)
        compose.onNodeWithText("Robert Ellison · Manual", substring = false).assertExists()
        compose.onNodeWithText("Robert Ellison · ", substring = false).assertDoesNotExist()
    }
    @Test fun serverRefusalClearsPreviouslyLoadedSource() = runBlocking {
        val previous = loadEntryFeed(api.repository(), testSession(), "2026-09-01", "2026-09-07", 100)
        api.on("families/$FAMILY_ID/measurements", "{}", statusCode = 403)
        val next = loadEntryFeed(api.repository(), testSession(), "2026-09-01", "2026-09-07", 100)
        Assert.assertTrue(next.unavailable.contains("Measurements"))
        Assert.assertFalse(next.failedScopes.contains("measurement"))
        Assert.assertFalse(retainFailedFeed(previous, next).entries.any { it.id == "measurement:r1" })
        Assert.assertTrue(retainFailedFeed(previous, next).entries.any { it.id == "sleep:s1" })
    }
    /** A source the server refuses keeps no rows, so it can't hold the left-out line up. */
    @Test fun theLeftOutLineGoesWhenOneSourceStaysRefused() {
        api.on("families/$FAMILY_ID/measurements", "{}", statusCode = 403)
        val vm = testViewModel(api.repository())
        try {
            compose.renderScreen { AllEntriesScreen(vm, testSession(), {}, LocalDate.parse("2026-09-07")) }
            compose.awaitText("Some entries could not be loaded")
            PrivateOmitted.note("/families/$FAMILY_ID/supplements", omitted = true)
            PrivateOmitted.keyArrived(FAMILY_ID)
            Assert.assertTrue(PrivateOmitted.has(listOf("supplements"), null))
            compose.waitUntilShowing(10_000) { !PrivateOmitted.has(listOf("supplements"), null) }
        } finally {
            PrivateOmitted.clear()
        }
    }
    @Test fun unknownSyncedRegimenRequiresBothDoseDomainsEnabled() = runBlocking {
        // The regimen can be created after the first GET and its intake before the second GET.
        api.on("families/$FAMILY_ID/supplements", "[]")
            .on("families/$FAMILY_ID/supplement-intakes", """[{"id":"new-intake","supplement_id":"new-regimen","member_id":"m1","taken_on":"2026-09-07","source":"manual"}]""")
        val repo = api.repository()
        suspend fun rows(flags: Map<String, Boolean>) = loadEntryFeed(repo,
            testSession().copy(featureFlags = flags), "2026-09-01", "2026-09-07", 100).entries
        Assert.assertFalse(rows(mapOf("medications" to false, "supplements" to true)).any { it.id == "dose:new-intake" })
        Assert.assertFalse(rows(mapOf("supplements" to false, "medications" to true)).any { it.id == "dose:new-intake" })
        Assert.assertFalse(rows(emptyMap()).any { it.id == "dose:new-intake" })
        val enabled = rows(mapOf("medications" to true, "supplements" to true)).single { it.id == "dose:new-intake" }
        Assert.assertEquals("Dose taken", enabled.title)
    }

    @Test fun aggregateDoseNamesExcludeOtherPrivateRegimensForEveryRole() = runBlocking {
        api.on("families/$FAMILY_ID/supplements", """[
            {"id":"self","member_id":"mem-1","kind":"medication","active":true,"frequency":"daily","name":"Self private","exclude_from_processing":true},
            {"id":"other","member_id":"mem-2","kind":"medication","active":true,"frequency":"daily","name":"Other private","exclude_from_processing":true},
            {"id":"public","member_id":"mem-2","kind":"medication","active":true,"frequency":"daily","name":"Public control"}]""")
            .on("families/$FAMILY_ID/supplement-intakes", """[
            {"id":"self","supplement_id":"self","member_id":"mem-1","taken_on":"2026-09-07"},
            {"id":"other","supplement_id":"other","member_id":"mem-2","taken_on":"2026-09-07"},
            {"id":"public","supplement_id":"public","member_id":"mem-2","taken_on":"2026-09-07"},
            {"id":"skipped","supplement_id":"public","member_id":"mem-2","taken_on":"2026-09-07","status":"skipped"}]""")
        val repo = api.repository()
        for (role in listOf("owner", "admin", "viewer")) {
            val session = testSession().copy(role = role)
            for (member in listOf(null, "mem-2")) {
                val feed = loadEntryFeed(repo, session, "2026-09-01", "2026-09-07", 100, member)
                Assert.assertEquals("Dose taken", feed.entries.single { it.id == "dose:other" }.title)
                Assert.assertEquals("Public control taken", feed.entries.single { it.id == "dose:public" }.title)
                Assert.assertEquals("Public control skipped", feed.entries.single { it.id == "dose:skipped" }.title)
                Assert.assertFalse(feed.regimens.containsKey("other"))
                if (member == null) Assert.assertEquals("Self private taken", feed.entries.single { it.id == "dose:self" }.title)
                val queued = write("supplement_intake", "supplements/other/log", """{"taken_on":"2026-09-07","dose":"7.5 mg"}""")
                Assert.assertEquals("Dose taken", projectQueuedEntries(listOf(queued), session, feed.regimens).entries.single().title)
            }
        }
    }

    @Test fun changedDisplayDayRefetchesTheVisibleWindow() {
        val day = androidx.compose.runtime.mutableStateOf(LocalDate.parse("2026-09-07"))
        val vm = testViewModel(api.repository())
        compose.renderScreen { AllEntriesScreen(vm, testSession(), {}, day.value) }
        compose.awaitText("Weight 70 kg")
        api.on("families/$FAMILY_ID/measurements", """[{"id":"new-day","member_id":"m1","metric_type":"weight","value":72.0,"unit":"kg","measured_at":"2026-09-08T07:00:00Z","source":"manual"}]""")
        compose.runOnIdle { day.value = day.value.plusDays(1) }
        compose.awaitText("Weight 72 kg")
        compose.onNodeWithText("Weight 70 kg").assertDoesNotExist()
    }
    private fun assertTitleGeometry(fontSize: Float, lineHeight: Float) {
        val layouts = mutableListOf<TextLayoutResult>()
        compose.onNodeWithText("Everything logged")
            .fetchSemanticsNode()
            .config[SemanticsActions.GetTextLayoutResult]
            .action!!(layouts)
        val style = layouts.single().layoutInput.style
        Assert.assertEquals(fontSize, style.fontSize.value, 0f)
        Assert.assertEquals(lineHeight, style.lineHeight.value, 0.001f)
    }

    private fun queuedScreen(theme: ThemeMode, scale: Float) {
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val vault = OfflineVault(temp.newFolder(), { key })
        val vm = compose.loggedInTestViewModel(api.repository(vault))
        // Queue this signed-in fixture after tokenless restore has finished clearing private state.
        vault.setActiveScope("user-1", FAMILY_ID)
        val queue = vault.queue("user-1")
        runBlocking {
            queue.enqueue(OfflineQueue.PendingWrite("queued-weight-1", "measurement", FAMILY_ID, "measurements",
                """{"member_id":"m1","metric_type":"weight","value":71.2,"unit":"kg","source":"manual","measured_at":"2026-09-07T11:04:00Z"}""",
                Instant.parse("2026-09-07T11:04:00Z").toEpochMilli()))
            queue.enqueue(OfflineQueue.PendingWrite("other-family-1", "measurement", "another-family", "measurements",
                """{"member_id":"m1","metric_type":"weight","value":99.9,"unit":"kg"}""", 0))
        }
        compose.renderScreen(theme = theme, fontScale = scale) {
            AllEntriesScreen(vm, testSession(), {}, LocalDate.parse("2026-09-07"))
        }
        compose.awaitText("Weight 71.2 kg")
        compose.awaitText("Weight 70 kg")
        compose.onNodeWithText("Queued").assertExists()
        assertTitleGeometry(24f, 26.4f)
        compose.onNodeWithText("Weight 99.9 kg").assertDoesNotExist()
        compose.onNodeWithText("Weight 71.2 kg").assertHasNoClickAction()
        // The feed has several sources; one landing is not all of them, so wait for the in-flight
        // line to go before photographing, or the golden gains a "Refreshing entries…" row roughly
        // one run in three and every later re-record looks like a design change.
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Refreshing entries", substring = true).fetchSemanticsNodes().isEmpty()
        }
        compose.capture("all-entries-queued-${theme.name.lowercase()}-${if (scale > 1f) "2x" else "phone"}")
        Assert.assertEquals(2, runBlocking { queue.snapshot().size })
        runBlocking { queue.removeFirst() }
        compose.waitUntil(10_000) {
            compose.onAllNodesWithText("Weight 71.2 kg").fetchSemanticsNodes().isEmpty()
        }
        compose.onNodeWithText("Weight 70 kg").assertExists()
        assertTitleGeometry(26f, 28.6f)
    }
    @Test fun queuedLightUsesCapturedPositionAndObservesReplay() = queuedScreen(ThemeMode.LIGHT, 1f)
    @Test fun queuedDarkPreservesReadableTint() = queuedScreen(ThemeMode.DARK, 1f)
    @Test fun queuedEnlargedTextKeepsValueAndStatus() = queuedScreen(ThemeMode.LIGHT, 2f)

    // --- queued-kind registry (EntryFeedState.projectQueuedEntries) ---------------------------

    private val captured = Instant.parse("2026-09-07T11:04:00Z").toEpochMilli()
    private fun write(kind: String, path: String, body: String, failure: Int? = null) =
        OfflineQueue.PendingWrite("key-$kind", kind, FAMILY_ID, path, body, captured, failureStatus = failure)

    /** One queued write of every replayable kind the quick-log contract names, plus a stale kind. */
    private fun everyKind() = listOf(
        write("measurement", "measurements", """{"member_id":"m1","metric_type":"weight","value":71.2,"unit":"kg","source":"manual","measured_at":"2026-09-07T11:04:00Z"}"""),
        write("sleep", "sleep-entries", """{"member_id":"m1","night_of":"2026-09-06","duration_min":450.0,"source":"manual"}"""),
        write("dose", "doses", """{"member_id":"m1","name":"Paracetamol","amount":500.0,"unit":"mg","kind":"other","taken_at":"2026-09-07T09:00:00Z","source":"manual"}"""),
        write("supplement_intake", "supplements/metformin/log", """{"taken_on":"2026-09-07","source":"manual"}"""),
        write("workout", "workout-sessions", """{"member_id":"m1","performed_on":"2026-09-07","activity_type":"running","status":"completed","started_at":"2026-09-07T07:00:00Z","source":"manual","exercises":[]}""", failure = 422),
        write("intimacy", "intimacy-log", """{"member_id":"m1","logged_on":"2026-09-07","sexual_activity":"protected"}"""),
        write("food_entry", "food-entries", """{"member_id":"m1","logged_on":"2026-09-07","meal":"lunch","name":"Lentil soup","quantity":1.0,"serving_unit":"bowl","nutrients":{"calories":320.0},"source":"manual"}"""),
        write("meal_preset_log", "meal-presets/p1/log", """{"member_id":"m1","logged_on":"2026-09-07","meal":"breakfast"}"""),
        write("checkin", "daily-checkins", """{"member_id":"m1","logged_on":"2026-09-07","stress":3,"toggles":{}}"""),
        write("stand_test", "stand-tests", """{"member_id":"m1","taken_at":"2026-09-07T08:15:00Z","supine_hr":64,"readings":[],"symptoms":[],"salt":false,"fluids":false}"""),
        write("episode", "episodes", """{"member_id":"m1","started_at":"2026-09-07T06:30:00Z","kind":"migraine","severity":6}"""),
        write("journal_entry", "journal-entries", """{"member_id":"m1","entry_date":"2026-09-07","text":"Slept badly","tags":[],"record_ids":[]}"""),
        write("cycle_log", "cycle-logs", """{"member_id":"m1","logged_on":"2026-09-07","flow":"medium","symptoms":["cramps"],"exclude_from_processing":false}"""),
        write("newborn_log", "newborn-logs", """{"member_id":"m1","kind":"bottle","started_at":"2026-09-07T05:10:00Z","volume_ml":90.0}"""),
        write("pregnancy_log", "pregnancy-logs", """{"pregnancy_id":"preg-1","kind":"kick_session","started_at":"2026-09-07T20:00:00Z","count":10}"""),
        // A kind this build does not know stays in the durable queue and is COUNTED, never dropped silently.
        write("legacy_kind", "legacy-things", """{"member_id":"m1"}"""),
    )
    private val metformin = com.google.gson.Gson().fromJson(
        """{"id":"metformin","member_id":"m1","kind":"medication","active":true,"name":"Metformin","frequency":"twice_daily"}""",
        com.dossiermd.data.SupplementOut::class.java)

    @Test fun everyQueuedKindProjectsToOneRowWithItsOwnTitleAndAnUnknownKindIsCounted() {
        val projected = projectQueuedEntries(everyKind(), testSession(), mapOf("metformin" to metformin))
        Assert.assertEquals(1, projected.undisplayed)
        val rows = projected.entries.associateBy { it.id.removePrefix("queued:key-") }
        Assert.assertEquals(15, rows.size)
        Assert.assertTrue(rows.values.all { it.queued })
        val titles = rows.mapValues { it.value.title }
        Assert.assertEquals("Weight 71.2 kg", titles["measurement"])
        Assert.assertEquals("Sleep · 7h 30m", titles["sleep"])
        Assert.assertEquals("Paracetamol 500 mg", titles["dose"])
        Assert.assertEquals("Metformin taken", titles["supplement_intake"])
        Assert.assertEquals("Running workout", titles["workout"])
        Assert.assertEquals("Intimacy · protected", titles["intimacy"])
        Assert.assertEquals("Lentil soup · 320 kcal", titles["food_entry"])
        Assert.assertEquals("Saved meal · Breakfast", titles["meal_preset_log"])
        Assert.assertEquals("Daily check-in", titles["checkin"])
        Assert.assertEquals("Stand test", titles["stand_test"])
        Assert.assertEquals("Migraine", titles["episode"])
        Assert.assertEquals("Journal note", titles["journal_entry"])
        Assert.assertEquals("Cycle · Medium flow", titles["cycle_log"])
        Assert.assertEquals("Bottle · 90 ml", titles["newborn_log"])
        Assert.assertEquals("Kick session · 10 kicks", titles["pregnancy_log"])
        // Dates: the captured field, never the replay time.
        Assert.assertEquals("2026-09-07T07:00:00Z", rows.getValue("workout").date)
        Assert.assertEquals("2026-09-07", rows.getValue("journal_entry").date)
        Assert.assertEquals("2026-09-07T05:10:00Z", rows.getValue("newborn_log").date)
        // A replay the server refused is a different state from "waiting to send".
        Assert.assertTrue(rows.getValue("workout").needsReview)
        Assert.assertFalse(rows.getValue("intimacy").needsReview)
        Assert.assertEquals("Needs review", queuedStatusLabel(rows.getValue("workout")))
        Assert.assertEquals("Queued", queuedStatusLabel(rows.getValue("intimacy")))
    }

    @Test fun queuedKindsRespectTheirDomainFlags() {
        val off = testSession().copy(featureFlags = mapOf(
            "measurements" to true, "sleep" to true, "medications" to true, "supplements" to true,
            "exercise" to false, "intimacy_log" to false, "nutrition" to false, "condition_hubs" to false,
            "episodes" to false, "journal" to false, "cycle" to false, "newborn" to false, "pregnancy" to false,
        ))
        val projected = projectQueuedEntries(everyKind(), off, mapOf("metformin" to metformin))
        Assert.assertEquals(setOf("measurement", "sleep", "dose", "supplement_intake"),
            projected.entries.map { it.id.removePrefix("queued:key-") }.toSet())
        // A flagged-off kind is hidden, not "undisplayed": only the unknown kind counts.
        Assert.assertEquals(1, projected.undisplayed)
    }

    @Test fun aRefusedReplayReadsNeedsReviewInTheFeed() {
        val key = KeyGenerator.getInstance("AES").apply { init(256) }.generateKey()
        val vault = OfflineVault(temp.newFolder(), { key })
        val vm = compose.loggedInTestViewModel(api.repository(vault))
        vault.setActiveScope("user-1", FAMILY_ID)
        val queue = vault.queue("user-1")
        runBlocking {
            queue.enqueue(write("workout", "workout-sessions",
                """{"member_id":"m1","performed_on":"2026-09-07","activity_type":"running","status":"completed","started_at":"2026-09-07T07:00:00Z","source":"manual","exercises":[]}""",
                failure = 422))
            queue.enqueue(write("intimacy", "intimacy-log", """{"member_id":"m1","logged_on":"2026-09-07","sexual_activity":"protected"}"""))
        }
        compose.renderScreen { AllEntriesScreen(vm, testSession(), {}, LocalDate.parse("2026-09-07")) }
        compose.awaitText("Running workout")
        compose.awaitText("Intimacy · protected")
        compose.onNodeWithText("Needs review").assertExists()
        compose.onNodeWithText("Queued").assertExists()
        compose.onNodeWithText("Running workout").assertHasNoClickAction()
        compose.onNodeWithText("could not be displayed", substring = true).assertDoesNotExist()
        // The queued rows project before the synced feed lands, so capturing straight after them
        // photographs the in-flight "Refreshing entries…" line and the golden moves on its own.
        compose.waitUntil(20_000) {
            compose.onAllNodesWithText("Refreshing entries", substring = true).fetchSemanticsNodes().isEmpty()
        }
        compose.capture("all-entries-queued-needs-review")
    }

}
