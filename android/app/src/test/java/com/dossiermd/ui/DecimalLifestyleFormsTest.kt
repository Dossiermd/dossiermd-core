package com.dossiermd.ui

import androidx.compose.runtime.key
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.semantics.SemanticsProperties
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.JsonParser
import org.junit.*
import org.junit.Assert.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class DecimalLifestyleFormsTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val sessionCleanup = SessionHarnessCleanupRule()
    @get:Rule val temp = org.junit.rules.TemporaryFolder()
    private var ownedVault: com.dossiermd.data.offline.OfflineVault? = null
    private lateinit var api: FakeApi
    private val base = "families/$FAMILY_ID"
    private val members = """[{"id":"mem-1","display_name":"Maya","is_self":true}]"""
    private val valid = listOf("6,2" to 6.2, "6.2" to 6.2, " 6,2 " to 6.2, ",5" to 0.5, ".5" to 0.5, "6," to 6.0, "6." to 6.0, "1,234" to 1.234)
    private val invalid = listOf("1,234,567", "1.234,5", "1,234.5", "1 234", "1\u00a0234", "1\u202f234", "1'234", "6,,2", "6..2", "1e3", "1E-7", "0x10", "NaN", "Infinity", "+", ",", "−6", "６.２")
    private var sessionRepo: DossierMDRepository? = null
    private val models = androidx.lifecycle.ViewModelStore()
    private lateinit var previousPreferences: AccountFormatPreferences
    private lateinit var previousRuntime: DisplayRuntime
    private lateinit var previousTemperatureUnit: String
    private lateinit var previousUnitSystem: String
    @Before fun setup() {
        val format = DateFormatPrefs.context
        val previousTimeZone = DateFormatPrefs.timeZone
        previousPreferences = AccountFormatPreferences(format.country, format.dateStyle, format.timeStyle, previousTimeZone)
        previousRuntime = deviceDisplayRuntime(); previousTemperatureUnit = TempUnitPrefs.unit; previousUnitSystem = UnitSystemPrefs.system
        OfflineState.markOnline()
        api = FakeApi().on("$base/members", members)
            .on("$base/insurance-policies", "[]").on("$base/insurance-claims", "[]").on("$base/medical-expenses", "[]")
            .on("$base/sleep-entries", "[]").on("$base/events", "[]").on("$base/newborn-logs", "[]")
            .on("$base/episodes", "[]").on("$base/measurements", "[]")
    }
    @After fun close() { models.clear(); ownedVault?.wipeAll(); sessionRepo?.let { compose.clearSessionStore(it.tokens) }; api.stop(); OfflineState.markOnline(); DateFormatPrefs.apply(previousPreferences, previousRuntime); TempUnitPrefs.set(previousTemperatureUnit); UnitSystemPrefs.set(previousUnitSystem) }
    private fun field(label: String) = compose.onNode(hasSetTextAction() and hasText(label, substring = false))
    private fun replace(label: String, raw: String) {
        // The form composes after the previous tap: wait for the field instead of failing on an absent node.
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasSetTextAction() and hasText(label, substring = false)).fetchSemanticsNodes().isNotEmpty()
        }
        val node = field(label)
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
        node.performTextReplacement(raw)
        node.assertTextContains(raw)
    }
    private fun tap(label: String) {
        // Same race as [replace]: "Bottle" is composed by the previous tap (CI, 2026-11-05).
        compose.waitUntilShowing(20_000) {
            compose.onAllNodes(hasText(label, substring = false) and hasClickAction()).fetchSemanticsNodes().isNotEmpty()
        }
        val node = compose.onAllNodes(hasText(label, substring = false) and hasClickAction()).onLast()
        if (hasAnyAncestor(hasScrollAction()).matches(node.fetchSemanticsNode())) node.performScrollTo()
        node.performClick()
    }
    private fun writes(path: String) = api.requestBodies.filter { it.first in listOf("POST", "PUT", "PATCH") && it.second == "$base/$path" }

    // DECIMAL_FORM_CASE D16.cigarettes
    // DECIMAL_FORM_CASE D16.years
    // DECIMAL_FORM_CASE D16.alcohol
    @Test fun commaAndDotReachTheRealSaveAndMalformedNonblankBlocksTheRealSave() {
        val path = "members/mem-1/social-history"
        val fixture = """{"member_id":"mem-1","smoking_status":"current","drug_use_notes":"Private fictional note"}"""
        api.on("$base/$path", fixture).onMethod("$base/$path", "PUT", fixture)
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { SocialHistorySection(repo, FAMILY_ID, "mem-1", true) } }
        for ((label, jsonKey) in listOf("Cigarettes / day" to "cigarettes_per_day", "Years smoked" to "smoking_years", "Alcohol (units / week)" to "alcohol_units_per_week")) {
            for ((raw, expected) in valid) {
                compose.awaitText("Social history")
                compose.waitUntil(10_000) { compose.onAllNodesWithContentDescription("Edit social history").fetchSemanticsNodes().isNotEmpty() }
                compose.onNodeWithContentDescription("Edit social history").performClick()
                // Opening this form must settle; raw AlertDialog wrap-width measurement looped here.
                compose.waitForIdle()
                val before = writes(path).size
                for (bad in if (raw == valid.first().first) invalid else emptyList()) {
                    replace(label, bad)
                    field(label).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error))
                    compose.onNodeWithText("Save", substring = false).assertIsNotEnabled()
                    assertEquals(before, writes(path).size)
                }
                replace(label, raw); tap("Save")
                compose.waitUntil(10_000) { writes(path).size == before + 1 }
                val saved = JsonParser.parseString(writes(path).last().third).asJsonObject
                assertEquals(expected, saved[jsonKey].asDouble, 0.0)
                assertEquals("Private fictional note", saved["drug_use_notes"].asString)
                compose.runOnIdle { scenario.value++ }
            }
        }
    }

    private fun rejects(label: String, save: String, path: String) {
        val before = writes(path).size
        for (bad in invalid) {
            replace(label, bad)
            field(label).assert(SemanticsMatcher.keyIsDefined(SemanticsProperties.Error))
            compose.onAllNodesWithText(save, substring = false).onLast().assertIsNotEnabled()
            assertEquals(before, writes(path).size)
        }
    }

    // DECIMAL_FORM_CASE D17.target
    @Test fun goalPreservesBothTargetWritesAndTheSelectedUnit() {
        val path = "members/mem-1/weight-goal"
        val goal = """{"member_id":"mem-1","target_value":0.0000001,"unit":"lb","start_value":90,"start_date":"2026-10-01","active":true}"""
        api.on("$base/$path", goal).onMethod("$base/$path", "PUT", goal)
            .on("$base/metric-ranges", """[{"id":"r","member_id":"mem-1","metric_type":"weight","unit":"lb","low":130,"high":180}]""")
            .onMethod("$base/metric-ranges", "PUT", """{"id":"r","member_id":"mem-1","metric_type":"weight","unit":"lb"}""")
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { WeightGoalSection(repo, FAMILY_ID, "mem-1", true) } }
        for ((raw, expected) in valid) {
            compose.awaitText("Edit goal"); tap("Edit goal")
            compose.waitForIdle()
            field("Target weight").assertTextContains("0.0000001")
            if (scenario.value == 0) rejects("Target weight", "Save", path)
            replace("Target weight", raw); val before = writes(path).size; tap("Save")
            compose.waitUntil(10_000) { writes(path).size == before + 1 && writes("metric-ranges").size == before + 1 }
            val body = JsonParser.parseString(writes(path).last().third).asJsonObject
            assertEquals(expected, body["target_value"].asDouble, 0.0); assertEquals("lb", body["unit"].asString)
            val range = JsonParser.parseString(writes("metric-ranges").last().third).asJsonObject
            assertEquals(expected, range["target"].asDouble, 0.0); assertEquals("lb", range["unit"].asString)
            assertEquals(130.0, range["low"].asDouble, 0.0); assertEquals(180.0, range["high"].asDouble, 0.0)
            compose.runOnIdle { scenario.value++ }
        }
    }

    @Test fun aDeceasedPersonKeepsTheirGoalAndIsNeverAskedToSetOne() {
        val path = "$base/members/mem-1/weight-goal"
        val scenario = mutableStateOf(0); val repo = api.repository()
        api.on(path, "null")
        compose.renderScreen { key(scenario.value) { WeightGoalSection(repo, FAMILY_ID, "mem-1", true, isDeceased = true) } }
        compose.waitForIdle()
        compose.onNodeWithText("Set a goal").assertDoesNotExist()
        compose.onNodeWithText("Couldn't load the weight goal.").assertDoesNotExist()
        api.on(path, """{"member_id":"mem-1","target_value":70,"unit":"kg","start_value":90,"active":true}""")
        compose.runOnIdle { scenario.value++ }
        compose.awaitText("Edit goal")
    }

    @Test fun aRangeUnitTheGoalCannotUseStopsTheSaveBeforeAnythingIsStored() {
        val path = "members/mem-1/weight-goal"
        val goal = """{"member_id":"mem-1","target_value":70,"unit":"kg","start_value":90,"start_date":"2026-10-01","active":true}"""
        api.on("$base/$path", goal).onMethod("$base/$path", "PUT", goal)
            .on("$base/metric-ranges", """[{"id":"r","member_id":"mem-1","metric_type":"weight","unit":"units","low":9,"high":11}]""")
        val repo = api.repository()
        compose.renderScreen { WeightGoalSection(repo, FAMILY_ID, "mem-1", true) }
        compose.awaitText("Edit goal"); tap("Edit goal")
        replace("Target weight", "71"); tap("Save")
        compose.awaitText("This person's weight range has a unit the goal can't use. Set the range again, then save the goal.")
        assertEquals(0, writes(path).size); assertEquals(0, writes("metric-ranges").size)
    }

    @Test fun aPersonWithNoGoalIsAskedToSetOne() {
        api.on("$base/members/mem-1/weight-goal", "null")
        val repo = api.repository()
        compose.renderScreen { WeightGoalSection(repo, FAMILY_ID, "mem-1", true) }
        compose.awaitText("Set a goal")
        compose.onNodeWithText("Couldn't load the weight goal.").assertDoesNotExist()
    }

    @Test fun aGoalThatCouldNotBeReadSaysSo() {
        api.on("$base/members/mem-1/weight-goal", "{}", 500)
        val repo = api.repository()
        compose.renderScreen { WeightGoalSection(repo, FAMILY_ID, "mem-1", true, isDeceased = true) }
        compose.awaitText("Couldn't load the weight goal.")
        compose.onNodeWithText("Set a goal").assertDoesNotExist()
    }

    // DECIMAL_FORM_CASE D18.hours
    // DECIMAL_FORM_CASE D18.minutes
    // DECIMAL_FORM_CASE D18.latency
    @Test fun sleepComponentsReachTheRealSaveWithoutChangingCounters() {
        val path = "sleep-entries"
        api.onMethod("$base/$path", "POST", """{"id":"s","member_id":"mem-1","night_of":"2026-10-01","source":"manual"}""")
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true) } }
        for (label in listOf("Hours", "Minutes", "Time to fall asleep (min)")) for ((raw, expected) in valid) {
            compose.awaitText("Just how long"); tap("Just how long")
            replace("Hours", if (label == "Time to fall asleep (min)") "8" else "0"); replace("Minutes", "0")
            if (raw == valid.first().first) rejects(label, "Save", path)
            replace(label, raw); val before = writes(path).size; tap("Save")
            compose.waitUntil(10_000) { writes(path).size == before + 1 }
            val body = JsonParser.parseString(writes(path).last().third).asJsonObject
            assertEquals(if (label == "Hours") expected * 60 else if (label == "Minutes") expected else 480.0, body["duration_min"].asDouble, 0.0)
            if (label == "Time to fall asleep (min)") assertEquals(expected, body["latency_min"].asDouble, 0.0)
            assertEquals(0, body["awakenings"].asInt); assertEquals(0, body["nocturia"].asInt)
            compose.runOnIdle { scenario.value++ }
        }
    }

    @Test fun sleepDurationPrefillCarriesRoundedMinutesAndPreservesPrecision() {
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true) } }
        for ((duration, hours, minutes) in listOf(Triple(479.6, "8", "0"), Triple(479.4, "7", "59"), Triple(0.4, "0", "0"))) {
            val fixture = """{"id":"night","member_id":"mem-1","night_of":"2026-10-01","duration_min":$duration,"latency_min":$duration,"source":"manual"}"""
            api.on("$base/sleep-entries", "[$fixture]")
                .onMethod("$base/sleep-entries", "POST", """{"detail":{"entry_id":"night"}}""", 409)
                .onMethod("$base/sleep-entries/night", "PATCH", fixture)
            compose.runOnIdle { scenario.value++ }
            compose.awaitText("Just how long"); tap("Save"); compose.awaitText("Edit that night"); tap("Edit that night")
            compose.awaitText("Edit night")
            field("Hours").assertTextContains(hours); field("Minutes").assertTextContains(minutes)
            val before = writes("sleep-entries/night").size
            replace("Hours", ""); replace("Minutes", "")
            compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
            assertEquals(before, writes("sleep-entries/night").size)
            replace("Hours", hours); replace("Minutes", minutes)
            tap("Save")
            compose.waitUntil(10_000) { writes("sleep-entries/night").size == before + 1 }
            val body = JsonParser.parseString(writes("sleep-entries/night").last().third).asJsonObject
            assertEquals(duration, body["duration_min"].asDouble, 0.0)
            // A sleep edit PATCHes only edited fields: the untouched latency is preserved by omission.
            assertTrue(!body.has("latency_min"))
        }
    }

    // TWIN: AddSleepDialog.test.tsx / DecimalLifestyleFormsTests.swift sleep bounds.
    @Test fun sleepBoundsBlockWritesAndOfflineQueueUntilCorrected() {
        val vault = com.dossiermd.data.offline.OfflineVault(temp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        ownedVault = vault; vault.setActiveScope("user-1", FAMILY_ID)
        val offlineRepo = api.repository(vault); sessionRepo = offlineRepo
        kotlinx.coroutines.runBlocking { offlineRepo.tokens.save(TokenPair("synthetic-access", "synthetic-refresh")) }
        val queue = offlineRepo.offlineQueue()!!
        val onlineRepo = api.repository()
        api.onMethod("$base/sleep-entries", "POST", """{"id":"s","member_id":"mem-1","night_of":"2026-10-01","source":"manual"}""")
        val offline = mutableStateOf(false)
        compose.renderScreen { key(offline.value) {
            SleepScreen(if (offline.value) offlineRepo else onlineRepo, testSession(), preselectMemberId = "mem-1", openLogger = true)
        } }
        for (isOffline in listOf(false, true)) {
            if (isOffline) { OfflineState.markOffline(1L); compose.runOnIdle { offline.value = true } }
            compose.awaitText("Just how long"); tap("Just how long")
            val before = writes("sleep-entries").size
            for ((hours, minutes, latency) in listOf(
                Triple("-0.25", "30", ""), Triple("8", "-30", ""), Triple("8", "0", "-0.5"),
                Triple("24.1", "0", ""), Triple("8", "59.1", ""), Triple("24", "0", "1440.1"),
                Triple("24", "1", ""), Triple("8", "0", "481"), Triple("0", "0", ""),
            )) {
                replace("Hours", hours); replace("Minutes", minutes); replace("Time to fall asleep (min)", latency)
                compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
                assertEquals(before, writes("sleep-entries").size)
                assertTrue(kotlinx.coroutines.runBlocking { queue.snapshot() }.isEmpty())
            }
            tap("Bed & wake time")
            // The default 23:00–07:00 night is at most nine hours, even across a DST change.
            for (latency in listOf("-0.5", "600")) {
                replace("Time to fall asleep (min)", latency)
                compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
                assertEquals(before, writes("sleep-entries").size)
                assertTrue(kotlinx.coroutines.runBlocking { queue.snapshot() }.isEmpty())
            }
            tap("Just how long"); replace("Hours", "24"); replace("Minutes", "0"); replace("Time to fall asleep (min)", "1440")
            tap("Save")
            val body = if (isOffline) {
                compose.waitUntil(10_000) { kotlinx.coroutines.runBlocking { queue.snapshot() }.size == 1 }
                JsonParser.parseString(kotlinx.coroutines.runBlocking { queue.snapshot() }.single().bodyJson).asJsonObject
            } else {
                compose.waitUntil(10_000) { writes("sleep-entries").size == before + 1 }
                JsonParser.parseString(writes("sleep-entries").last().third).asJsonObject
            }
            assertEquals(1440.0, body["duration_min"].asDouble, 0.0)
            assertEquals(1440.0, body["latency_min"].asDouble, 0.0)
        }
    }

    // DECIMAL_FORM_CASE D20.volume
    @Test fun bothNewbornKindsKeepTheRawVolumeAndCaptureTheSameMillilitres() {
        val path = "newborn-logs"
        api.onMethod("$base/$path", "POST", """{"id":"n","member_id":"mem-1","kind":"bottle","started_at":"2026-10-01T08:05:00Z","volume_ml":6.2}""")
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { NewbornScreen(repo, testSession(), preselectMemberId = "mem-1") } }
        for (kind in listOf("bottle", "pump")) for ((raw, expected) in valid) {
            compose.awaitText("Feed")
            if (kind == "bottle") { tap("Feed"); tap("Bottle") } else tap("Pumping")
            if (raw == valid.first().first) rejects("Volume (ml)", "Log", path)
            replace("Volume (ml)", raw); val before = writes(path).size; tap("Log")
            compose.waitUntil(10_000) { writes(path).size == before + 1 }
            val body = JsonParser.parseString(writes(path).last().third).asJsonObject
            assertEquals(expected, body["volume_ml"].asDouble, 0.0); assertEquals(kind, body["kind"].asString)
            compose.runOnIdle { scenario.value++ }
        }
    }

    // DECIMAL_FORM_CASE D19.hours
    @Test fun episodeDecimalHoursUseTheExistingWindowAndOngoingIgnoresInactiveText() {
        val path = "episodes"
        api.onMethod("$base/$path", "POST", """{"id":"e","member_id":"mem-1","started_at":"2026-10-01T08:05:00Z","kind":"migraine"}""")
        val scenario = mutableStateOf(0); val repo = api.repository()
        compose.renderScreen { key(scenario.value) { EpisodesScreen(repo, testSession(), preselectMemberId = "mem-1") } }
        for ((raw, expected) in valid) {
            compose.awaitText("Log episode"); tap("Log episode")
            compose.waitUntilShowing(20_000) { compose.onAllNodesWithText("Hours", substring = false).fetchSemanticsNodes().isNotEmpty() }
            tap("Hours")
            if (raw == valid.first().first) rejects("Duration (hours)", "Save", path)
            replace("Duration (hours)", raw); val before = writes(path).size; tap("Save")
            compose.waitUntil(10_000) { writes(path).size == before + 1 }
            val body = JsonParser.parseString(writes(path).last().third).asJsonObject
            assertEquals((expected * 60).toLong() * 60_000.0, (measuredMillis(body["ended_at"].asString) - measuredMillis(body["started_at"].asString)).toDouble(), 1.0)
            compose.runOnIdle { scenario.value++ }
        }
    }

    // DECIMAL_FORM_CASE D21.bbt
    @Test fun cycleCommaIsNeverFilteredIntoDigits() {
        api.on("$base/cycle-logs", "[]").on("$base/pregnancies", "[]")
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$base/usage", """{"default_private":true}""")
            .onMethod("$base/cycle-logs", "POST", """{"id":"c","member_id":"mem-1","logged_on":"2026-10-01","symptoms":[]}""")
        val repo = api.repository(); sessionRepo = repo; val vm = compose.loggedInTestViewModel(repo)
        models.put("cycle", vm)
        TempUnitPrefs.set("c")
        compose.renderScreen { CycleScreen(vm, testSession(), preselectMemberId = "mem-1", currentDay = "2026-10-01") }
        compose.awaitText("Temperature"); tap("Temperature")
        compose.awaitText("Basal temp (°C)")
        // Wait for the real privacy prerequisite before testing decimal-only refusal.
        compose.waitUntil(10_000) {
            compose.onAllNodes(hasText("Save day", substring = false) and isEnabled()).fetchSemanticsNodes().isNotEmpty()
        }
        rejects("Basal temp (°C)", "Save day", "cycle-logs")
        replace("Basal temp (°C)", "36,2")
        compose.onNodeWithText("Save day", substring = false).assertIsEnabled()
        tap("Save day")
        compose.waitUntil(10_000) { writes("cycle-logs").size == 1 }
        val body = JsonParser.parseString(writes("cycle-logs").single().third).asJsonObject
        assertEquals(36.2, body["bbt"].asDouble, 0.0)
        assertTrue(body["exclude_from_processing"].asBoolean)
        models.clear(); compose.clearSessionStore(repo.tokens)
    }

    @Test fun decimalSleepEditKeepsInstantsAtLondonDstAndKathmandu() {
        val scenario = mutableStateOf(0); val repo = api.repository()
        val cases = listOf("Europe/London", "Asia/Kathmandu").flatMap { zone -> listOf("2026-03-29", "2026-10-25").map { zone to it } }
        fun fixture(day: String) = """{"id":"night","member_id":"mem-1","night_of":"$day","sleep_start":"${day}T03:00:00Z","sleep_end":"${day}T10:00:00Z","duration_min":420,"latency_min":6.2,"source":"manual"}"""
        api.onMethod("$base/sleep-entries", "POST", """{"detail":{"entry_id":"night"}}""", 409)
        val first = fixture(cases.first().second)
        api.on("$base/sleep-entries", "[$first]")
        compose.renderScreen { key(scenario.value) { SleepScreen(repo, testSession(), preselectMemberId = "mem-1", openLogger = true) } }
        for ((index, pair) in cases.withIndex()) {
            val (zone, day) = pair; DateFormatPrefs.timeZone = zone
            val entry = fixture(day)
            api.on("$base/sleep-entries", "[$entry]").onMethod("$base/sleep-entries/night", "PATCH", entry)
            if (index > 0) compose.runOnIdle { scenario.value++ }
            compose.awaitText("Just how long"); tap("Save"); compose.awaitText("Edit that night"); tap("Edit that night")
            compose.awaitText("Edit night"); field("Time to fall asleep (min)").assertTextContains("6.2")
            val before = writes("sleep-entries/night").size
            replace("Time to fall asleep (min)", "-0.5")
            compose.onNodeWithText("Save", substring = false).assertIsNotEnabled().tapEvenIfDisabled()
            assertEquals(before, writes("sleep-entries/night").size)
            replace("Time to fall asleep (min)", "6,2"); tap("Save")
            compose.waitUntil(10_000) { writes("sleep-entries/night").size == before + 1 }
            val body = JsonParser.parseString(writes("sleep-entries/night").last().third).asJsonObject
            // A sleep edit PATCHes only edited fields: untouched bed and wake instants are preserved by omission.
            assertTrue(!body.has("sleep_start") && !body.has("sleep_end"))
            assertEquals(6.2, body["latency_min"].asDouble, 0.0)
            assertTrue(!body.has("duration_min") || body["duration_min"].isJsonNull)
        }
    }

    @Test fun reviewedEpisodeDecimalKeepsOriginalInstantsAcrossZones() {
        val vault = com.dossiermd.data.offline.OfflineVault(temp.root) { javax.crypto.spec.SecretKeySpec(ByteArray(32) { 7 }, "AES") }
        ownedVault = vault; vault.setActiveScope("user-1", FAMILY_ID)
        // Offline member authority comes from the vault; HTTP fixtures cannot satisfy it.
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, members)
        vault.write("user-1", FAMILY_ID, VaultDatasets.EPISODES, "[]")
        vault.write("user-1", FAMILY_ID, VaultDatasets.SLEEP_ENTRIES, "[]")
        val repo = api.repository(vault); sessionRepo = repo
        kotlinx.coroutines.runBlocking { repo.tokens.save(TokenPair("synthetic-access", "synthetic-refresh")) }
        OfflineState.markOffline(1L)
        val scenario = mutableStateOf(0)
        compose.renderScreen { key(scenario.value) { EpisodesScreen(repo, testSession(), preselectMemberId = "mem-1") } }
        for (zone in listOf("Europe/London", "Asia/Kathmandu")) for (day in listOf("2026-03-29", "2026-10-25")) {
            DateFormatPrefs.timeZone = zone
            val original = """{"member_id":"mem-1","started_at":"${day}T03:00:00Z","ended_at":"${day}T09:12:00Z","kind":"migraine","notes":"Private synthetic note"}"""
            val queue = repo.offlineQueue()!!
            kotlinx.coroutines.runBlocking { queue.enqueue(com.dossiermd.data.offline.OfflineQueue.PendingWrite(
                idempotencyKey = "review-${zone.replace("/", "-")}-$day", kind = "episode", familyId = FAMILY_ID, pathSuffix = "episodes", bodyJson = original,
                capturedAtEpochMs = 1L, failureStatus = 422)) }
            compose.runOnIdle { scenario.value++ }
            compose.awaitText("Review episode"); tap("Review episode")
            field("Duration (minutes)").assertTextContains("372"); tap("Hours"); replace("Duration (hours)", "6,2"); tap("Save")
            compose.waitUntil(10_000) { kotlinx.coroutines.runBlocking { queue.snapshot() }.any { it.failureStatus == null } }
            val captured = kotlinx.coroutines.runBlocking { queue.snapshot() }.single { it.failureStatus == null }
            val body = JsonParser.parseString(captured.bodyJson).asJsonObject
            assertEquals(measuredMillis("${day}T03:00:00Z"), measuredMillis(body["started_at"].asString))
            assertEquals(measuredMillis("${day}T09:12:00Z"), measuredMillis(body["ended_at"].asString))
            assertEquals("Private synthetic note", body["notes"].asString)
            // New scoped directory per case is unnecessary: retire the finished capture explicitly.
            kotlinx.coroutines.runBlocking { queue.remove(captured.idempotencyKey) }
        }
    }
}
