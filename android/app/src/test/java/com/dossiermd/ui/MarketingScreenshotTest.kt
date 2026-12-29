package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Surface
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.ComposeContentTestRule
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithText
import androidx.compose.ui.test.onAllNodesWithContentDescription
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onFirst
import androidx.compose.ui.test.performTextInput
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.MemberDto
import com.dossiermd.data.UsageOut
import com.dossiermd.data.WorkoutExerciseDto
import com.dossiermd.data.WorkoutGoalOut
import com.dossiermd.data.WorkoutSessionOut
import com.dossiermd.data.WorkoutSetDto
import com.dossiermd.ui.design.DossierBottomBar
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SubTab
import com.dossiermd.ui.theme.ThemeMode
import java.time.LocalDate
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The phone screenshots on the public marketing site, drawn by the real screens.
 *
 * The site used to show hand-drawn phones and web components squeezed into a phone frame, neither
 * of which looked like this app. These captures are the real Compose screens over the shared fake
 * API, with the app's own bottom bar under them, at 2x density so they stay sharp on the site.
 *
 * **Fictional data only.** The Morgan family (Nicole Morgan, Jamie Turner, Leo and Freya Turner,
 * Margaret and Richard Morgan; the tree adds Anne Turner, Tom and Ava Morgan) is one invented
 * household, so every preview tells one story: Nicole's
 * thyroid results coming back into range after a dose change. No real person or record.
 *
 * **Fixed dates.** Every recorded date is a literal and "today" is Monday 7 September 2026, handed
 * to the screens that take a day, so a golden never re-records itself. The screens are rendered
 * directly rather than through `MainShell`, which reads the real clock, on the themed surface the
 * app's root paints. The account shows long dates ("7 Sep 2026") and a 12-hour clock in UTC.
 *
 * **Keeping the site in step.** The goldens are `marketing-*.png` in `src/test/snapshots`, gated by
 * `verifyRoborazziDebug` like every other golden: a change to one of these screens changes its
 * golden. The site's sync script converts them into the site's images and records
 * each golden's SHA-256, and the site's own test fails when a golden no longer
 * matches what the site shows. After re-recording, run the script and commit both.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MarketingScreenshotTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()

    private lateinit var api: FakeApi
    private var repo: DossierMDRepository? = null
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)

    @Before fun setUp() {
        DateFormatPrefs.apply(AccountFormatPreferences(country = "GB", date_style = "long", time_style = "h12", timezone = "UTC"))
        ActivePerson.memberId = null
        PendingAdd.target = null
        OfflineState.markOnline()
        api = FakeApi()
    }

    @After fun tearDown() {
        api.stop()
        repo?.let { compose.clearSessionStore(it.tokens) }
        ActivePerson.memberId = null
        PendingAdd.target = null
        DateFormatPrefs.clear()
    }

    // -----------------------------------------------------------------------------------
    // The Morgan family (fictional)
    // -----------------------------------------------------------------------------------

    private val household = """[
      {"id":"mem-1","display_name":"Nicole Morgan","relationship_label":"Self","is_self":true,"user_id":"user-1","sex":"female","birth_date":"1988-04-14"},
      {"id":"mem-2","display_name":"Jamie Turner","relationship_label":"Partner","sex":"male","birth_date":"1987-11-02"},
      {"id":"mem-3","display_name":"Leo Turner","relationship_label":"Son","sex":"male","birth_date":"2018-06-21"},
      {"id":"mem-4","display_name":"Freya Turner","relationship_label":"Daughter","sex":"female","birth_date":"2021-02-09"}]"""

    /** A family plan with room to spare, so the household rail and the people surfaces show. */
    private val usage = UsageOut(members_used = 4, member_seats = 6, users_used = 2, user_seats = 4)

    private fun session(role: String = "owner") = testSession(role = role, displayName = "Nicole Morgan", usage = usage)

    private fun reading(id: String, member: String, metric: String, unit: String, at: String, value: Number, value2: Number? = null) =
        """{"id":"$id","member_id":"$member","metric_type":"$metric","unit":"$unit","measured_at":"$at","value":$value${value2?.let { ",\"value2\":$it" } ?: ""}}"""

    /** A reading the phone filed from Health Connect. */
    private fun hc(id: String, metric: String, unit: String, at: String, value: Number, app: String = "Pixel Watch", value2: Number? = null) =
        reading(id, "mem-1", metric, unit, at, value, value2).removeSuffix("}") +
            ""","source":"device","source_id":"src-1","source_app":"$app"}"""

    // -----------------------------------------------------------------------------------
    // Frame: the screen above the app's own bottom bar, at 2x density
    // -----------------------------------------------------------------------------------

    private fun ComposeContentTestRule.marketing(
        tab: String?,
        theme: ThemeMode = ThemeMode.LIGHT,
        heightDp: Int = 892,
        content: @Composable () -> Unit,
    ) {
        // 2x: 824 px wide, sharp at the site's ~330 px phone on a 2x display. renderScreen adds
        // the width and height qualifiers on top of this one.
        RuntimeEnvironment.setQualifiers("xhdpi")
        renderScreen(theme = theme, heightDp = heightDp) {
            // The app's root paints this surface behind every screen (AppRoot), which also sets
            // the content colour that unstyled text, such as a field label, inherits.
            Surface(Modifier.fillMaxSize(), color = MaterialTheme.colorScheme.background) {
                Column(Modifier.fillMaxSize()) {
                    Box(Modifier.weight(1f)) { content() }
                    if (tab != null) DossierBottomBar(destinations = tabDestinations(), selectedRoute = tab, onSelect = {}, onAdd = {})
                }
            }
        }
    }

    // -----------------------------------------------------------------------------------
    // Today
    // -----------------------------------------------------------------------------------

    @Test fun today() {
        api.on("$base/members", household)
            .on("$base/supplements", """[
              {"id":"levo","member_id":"mem-1","kind":"medication","active":true,"name":"Levothyroxine","dose":75,"dose_unit":"mcg","frequency":"daily","target_per_day":1,"started_on":"2026-06-04","timing":"before breakfast"},
              {"id":"vitd","member_id":"mem-1","kind":"supplement","active":true,"name":"Vitamin D3","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-03-01","timing":"with breakfast"},
              {"id":"omega","member_id":"mem-1","kind":"supplement","active":true,"name":"Omega-3","dose":1,"dose_unit":"g","frequency":"daily","target_per_day":1,"started_on":"2026-03-01","timing":"evening"}]""")
            .on("$base/supplement-intakes", """[
              {"id":"in-1","supplement_id":"levo","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T06:42:00Z"},
              {"id":"in-2","supplement_id":"vitd","member_id":"mem-1","taken_on":"2026-09-07","taken_at":"2026-09-07T07:55:00Z"}]""")
            .on("$base/sleep-entries", """[{"id":"sl-1","member_id":"mem-1","night_of":"2026-09-07","source":"device","duration_basis":"device","sleep_start":"2026-09-06T22:41:00Z","sleep_end":"2026-09-07T07:05:00Z","duration_min":488}]""")
            .on("$base/measurements", "[]")
            .onQuery("$base/measurements", mapOf("metric_type" to "steps"), canonicalReadingsJson("""[
              ${reading("st-1", "mem-1", "steps", "steps", "2026-09-05T19:00:00Z", 9412)},
              ${reading("st-2", "mem-1", "steps", "steps", "2026-09-06T19:00:00Z", 8036)},
              ${reading("st-3", "mem-1", "steps", "steps", "2026-09-07T11:00:00Z", 6218)}]"""))
            .onQuery("$base/measurements", mapOf("metric_type" to "other"), """[
              {"id":"w-1","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"2026-09-07T07:30:00Z","value":500,"canonical_status":"custom","canonical_version":1},
              {"id":"w-2","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"2026-09-07T10:15:00Z","value":330,"canonical_status":"custom","canonical_version":1},
              {"id":"w-3","member_id":"mem-1","metric_type":"other","custom_metric":"hydration","unit":"ml","measured_at":"2026-09-07T12:40:00Z","value":400,"canonical_status":"custom","canonical_version":1}]""")
            // Jamie's mornings have crept up over a week: the household check on Today names him.
            .onQuery("$base/measurements", mapOf("metric_type" to "blood_pressure"), "[]")
            .onQuery("$base/measurements", mapOf("metric_type" to "blood_pressure", "member_id" to "mem-2"), canonicalReadingsJson("""[
              ${reading("bp-1", "mem-2", "blood_pressure", "mmHg", "2026-09-02T07:08:00Z", 118, 76)},
              ${reading("bp-2", "mem-2", "blood_pressure", "mmHg", "2026-09-03T07:11:00Z", 121, 78)},
              ${reading("bp-3", "mem-2", "blood_pressure", "mmHg", "2026-09-04T07:05:00Z", 126, 81)},
              ${reading("bp-4", "mem-2", "blood_pressure", "mmHg", "2026-09-05T07:10:00Z", 129, 83)},
              ${reading("bp-5", "mem-2", "blood_pressure", "mmHg", "2026-09-06T07:05:00Z", 133, 85)},
              ${reading("bp-6", "mem-2", "blood_pressure", "mmHg", "2026-09-07T07:12:00Z", 136, 86)}]"""))
            .on("$base/nutrition-goal", """{"member_id":"mem-1","calorie_target":2000,"water_target_ml":2000}""")
            .on("$base/cycle-preference", """{"member_id":"mem-1"}""")
            .on("$base/events", """[
              {"id":"e-1","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-10","scheduled_time":"09:20","status":"scheduled","title":"GP review · thyroid results"},
              {"id":"e-2","member_id":"mem-1","event_type":"appointment","scheduled_for":"2026-09-18","scheduled_time":"11:00","status":"scheduled","title":"Flu vaccination"}]""")
            .onSummaryPolicies(
                FAMILY_ID,
                totals = testStepsTotals(listOf(9412.0, 8036.0, 6218.0)),
            ) { _, metric -> testGeneralRange(metric) }
        val r = api.repository().also { repo = it }
        val s = session()
        val vm = compose.loggedInTestViewModel(r, s)
        compose.marketing(tab = Dest.Home.route) {
            TodayScreen(
                vm, s, today,
                onOpen = {}, onQuickLog = { _, _ -> }, onLogReading = {},
                nowMillis = { 1_788_782_400_000L },
                captureInstant = { "2026-09-07T13:00:00Z" },
            )
        }
        compose.awaitText("Levothyroxine 75 mcg")
        compose.awaitText("6,218")
        compose.awaitText("GP review · thyroid results")
        compose.awaitText("outside your range")
        compose.capture("marketing-today")
    }

    // -----------------------------------------------------------------------------------
    // Medications: today's doses for the whole household
    // -----------------------------------------------------------------------------------

    @Test fun medications() {
        ActivePerson.memberId = "mem-1"
        api.on("$base/members", household)
        api.onQuery("$base/supplements", mapOf("kind" to "medication"), """[
          {"id":"levo","member_id":"mem-1","kind":"medication","active":true,"name":"Levothyroxine","dose":75,"dose_unit":"mcg","frequency":"daily","target_per_day":1,"started_on":"2026-06-04","timing":"morning","intake_timing":"empty_stomach","reminder_times":["06:45"]},
          {"id":"ramipril","member_id":"mem-2","kind":"medication","active":true,"name":"Ramipril","dose":2.5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-05-12","timing":"morning","reminder_times":["07:30"]},
          {"id":"cetirizine","member_id":"mem-3","kind":"medication","active":true,"name":"Cetirizine","dose":5,"dose_unit":"mg","frequency":"daily","target_per_day":1,"started_on":"2026-04-01","timing":"evening","reminder_times":["19:00"]},
          {"id":"amox","member_id":"mem-4","kind":"medication","active":false,"name":"Amoxicillin","frequency":"thrice_daily","ended_on":"2026-08-22"}]""")
        api.onQuery("$base/supplements", mapOf("kind" to "supplement"), """[
          {"id":"vitd","member_id":"mem-1","kind":"supplement","active":true,"name":"Vitamin D3","dose":1000,"dose_unit":"IU","frequency":"daily","target_per_day":1,"started_on":"2026-03-01","timing":"morning","intake_timing":"with_food","reminder_times":["08:00"]},
          {"id":"omega","member_id":"mem-1","kind":"supplement","active":true,"name":"Omega-3","dose":1,"dose_unit":"g","frequency":"daily","target_per_day":1,"started_on":"2026-03-01","timing":"evening","reminder_times":["20:00"]}]""")
        // Seven weeks of doses that get steadier: a few misses a week early on, none lately, so the
        // weekly adherence line climbs. Today's evening cetirizine is still to come.
        val missed = mapOf(
            10 to "ramipril", 15 to "cetirizine", 19 to "ramipril", 22 to "ramipril", 26 to "cetirizine",
            29 to "cetirizine", 31 to "ramipril", 33 to "levo", 36 to "ramipril", 38 to "cetirizine",
            40 to "cetirizine", 43 to "ramipril", 44 to "cetirizine", 46 to "levo", 48 to "cetirizine",
        )
        val times = mapOf("levo" to "06:42", "ramipril" to "07:31", "vitd" to "07:55", "cetirizine" to "19:04")
        val history = (0 until 49).flatMap { n ->
            val d = today.minusDays(n.toLong())
            listOf("levo" to "mem-1", "ramipril" to "mem-2", "cetirizine" to "mem-3", "vitd" to "mem-1")
                .filter { (id, _) -> missed[n] != id && !(n == 0 && id == "cetirizine") }
                .map { (id, member) ->
                    """{"id":"$id-$n","supplement_id":"$id","member_id":"$member","taken_on":"$d","taken_at":"${d}T${times.getValue(id)}:00Z"}"""
                }
        }
        api.on("$base/supplement-intakes", "[${history.joinToString(",")}]")
        api.onQuery("$base/supplement-intakes", mapOf("start" to today.toString(), "end" to today.toString()),
            "[${history.filter { it.contains("\"taken_on\":\"$today\"") }.joinToString(",")}]")
        val vm = testViewModel(api.repository().also { repo = it })
        compose.marketing(tab = TRENDS_ROUTE) {
            SupplementsScreen(vm, session(), "medication", day = today, captureInstant = { "2026-09-07T13:00:00Z" })
        }
        compose.awaitText("Adherence · 7 weeks")
        compose.awaitText("Supplements logged today")
        compose.capture("marketing-medications")
    }

    // -----------------------------------------------------------------------------------
    // Sleep: one night from the watch, with its stages
    // -----------------------------------------------------------------------------------

    @Test fun sleepNight() {
        api.on("$base/members", household)
        api.on("$base/sleep-entries", """[
          {"id":"sl-1","member_id":"mem-1","night_of":"2026-09-07","source":"device","duration_basis":"device","source_app":"Pixel Watch",
           "sleep_start":"2026-09-06T22:41:00+00:00","sleep_end":"2026-09-07T07:05:00+00:00",
           "duration_min":488,"quality":4,"awakenings":1,"nocturia":0,"latency_min":9,
           "journal":"Walked after dinner, no screens after ten.",
           "stages":[
             {"stage":"awake","start":"2026-09-06T22:41:00Z","end":"2026-09-06T22:50:00Z"},
             {"stage":"light","start":"2026-09-06T22:50:00Z","end":"2026-09-06T23:15:00Z"},
             {"stage":"deep","start":"2026-09-06T23:15:00Z","end":"2026-09-07T00:05:00Z"},
             {"stage":"light","start":"2026-09-07T00:05:00Z","end":"2026-09-07T00:40:00Z"},
             {"stage":"rem","start":"2026-09-07T00:40:00Z","end":"2026-09-07T01:02:00Z"},
             {"stage":"light","start":"2026-09-07T01:02:00Z","end":"2026-09-07T01:45:00Z"},
             {"stage":"deep","start":"2026-09-07T01:45:00Z","end":"2026-09-07T02:15:00Z"},
             {"stage":"light","start":"2026-09-07T02:15:00Z","end":"2026-09-07T02:55:00Z"},
             {"stage":"rem","start":"2026-09-07T02:55:00Z","end":"2026-09-07T03:35:00Z"},
             {"stage":"awake","start":"2026-09-07T03:35:00Z","end":"2026-09-07T03:42:00Z"},
             {"stage":"light","start":"2026-09-07T03:42:00Z","end":"2026-09-07T04:40:00Z"},
             {"stage":"rem","start":"2026-09-07T04:40:00Z","end":"2026-09-07T05:22:00Z"},
             {"stage":"light","start":"2026-09-07T05:22:00Z","end":"2026-09-07T06:15:00Z"},
             {"stage":"rem","start":"2026-09-07T06:15:00Z","end":"2026-09-07T06:35:00Z"},
             {"stage":"light","start":"2026-09-07T06:35:00Z","end":"2026-09-07T07:05:00Z"}
           ]}]""")
        compose.marketing(tab = TRENDS_ROUTE) {
            SleepScreen(api.repository().also { repo = it }, session(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Walked after dinner")
        compose.onNodeWithText("Walked after dinner, no screens after ten.", substring = true).performScrollTo().performClick()
        compose.waitForIdle()
        compose.awaitText("Sleep efficiency")
        compose.capture("marketing-sleep-night")
    }

    // -----------------------------------------------------------------------------------
    // Lab results: Nicole's thyroid function, back in range after a dose change
    // -----------------------------------------------------------------------------------

    @Test fun labTrend() {
        ActivePerson.memberId = "mem-1"
        // TSH and free T4 over seven months: high at diagnosis, settling after the June dose change.
        val draws = listOf(
            Triple("2026-02-12", 6.8, 11.4), Triple("2026-04-03", 5.2, 12.6), Triple("2026-06-04", 4.6, 13.5),
            Triple("2026-08-10", 2.9, 15.1), Triple("2026-09-02", 2.1, 16.0),
        )
        fun panel(i: Int, d: Triple<String, Double, Double>) = """{"id":"tp-$i","member_id":"mem-1","panel_type":"thyroid","panel_name":"Thyroid function","collected_on":"${d.first}","fasting":false,"source":"lab_import","lab_name":"Meridian Labs",
            "results":[
              {"id":"tsh-$i","analyte":"tsh","value":${d.second},"unit":"mIU/L","ref_low":0.4,"ref_high":4.0,"ref_source":"report","flag":"${if (d.second > 4.0) "high" else "normal"}"},
              {"id":"ft4-$i","analyte":"free_t4","value":${d.third},"unit":"pmol/L","ref_low":12.0,"ref_high":22.0,"ref_source":"report","flag":"${if (d.third < 12.0) "low" else "normal"}"}]}"""
        api.on("$base/members", household)
            .on("$base/lab-catalog", """{"analytes":[
                {"key":"tsh","label":"TSH","unit":"mIU/L","ref_low":0.4,"ref_high":4.0,"category":"thyroid"},
                {"key":"free_t4","label":"Free T4","unit":"pmol/L","ref_low":12,"ref_high":22,"category":"thyroid"}],
              "panels":[{"key":"thyroid","label":"Thyroid function","analytes":["tsh","free_t4"]}]}""")
            .on("$base/lab-panels", draws.withIndex().reversed().joinToString(",", "[", "]") { (i, d) -> panel(i, d) })
            .onQuery("$base/lab-results", mapOf("analyte" to "tsh"), draws.withIndex().joinToString(",", "[", "]") { (i, d) ->
                """{"id":"tsh-$i","panel_id":"tp-$i","collected_on":"${d.first}","value":${d.second},"unit":"mIU/L","ref_low":0.4,"ref_high":4.0,"ref_source":"report","flag":"${if (d.second > 4.0) "high" else "normal"}"}"""
            })
        compose.marketing(tab = RECORDS_ROUTE) {
            LabsScreen(api.repository().also { repo = it }, session(), preselectMemberId = "mem-1")
        }
        compose.awaitText("Meridian Labs")
        // The trend loads after the panels, and its range menu shows only once the chart has points.
        val range = "Time range, All time. Change"
        compose.waitUntilShowing(20_000) { compose.onAllNodesWithContentDescription(range).fetchSemanticsNodes().isNotEmpty() }
        compose.onAllNodesWithContentDescription("Date axis", substring = true).onFirst().performScrollTo()
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Add another reading", substring = true).fetchSemanticsNodes().isEmpty() }
        compose.waitForIdle()
        compose.capture("marketing-lab-trend")
    }

    // -----------------------------------------------------------------------------------
    // Documents: the household's paperwork, with the camera one tap away
    // -----------------------------------------------------------------------------------

    @Test fun documents() {
        // Only the lab report went through extraction; letters and photos are filed as they are
        // (no parse status, so their rows carry no extraction note).
        fun doc(id: String, member: String, name: String, type: String, date: String, size: Long, mime: String = "application/pdf", extracted: Int? = null) =
            """{"id":"$id","member_id":"$member","filename":"$name","content_type":"$mime","document_type":"$type","document_date":"$date","size_bytes":$size,${extracted?.let { "\"extracted_count\":$it," } ?: ""}${if (extracted != null) "\"parse_status\":\"parsed\"," else ""}"linked_record_ids":[],"tags":[],"exclude_from_processing":false,"scan_status":"clean"}"""
        api.on("$base/members", household)
            .on("$base/documents", listOf(
                doc("d-1", "mem-1", "Thyroid function — Meridian Labs.pdf", "lab_report", "2026-09-02", 412_000, extracted = 2),
                doc("d-2", "mem-1", "Endocrinology clinic letter.pdf", "letter", "2026-06-11", 238_000),
                doc("d-3", "mem-3", "Vaccination record.jpg", "vaccination_record", "2026-05-19", 1_840_000, "image/jpeg"),
                doc("d-4", "mem-2", "Blood pressure plan — GP.pdf", "letter", "2026-05-12", 186_000),
                doc("d-5", "mem-4", "Discharge summary — children's ward.pdf", "discharge_summary", "2026-03-27", 960_000),
            ).joinToString(",", "[", "]"))
            .on("$base/collections", """[{"id":"c-1","member_id":"mem-3","name":"Wrist X-ray","document_type":"imaging","collection_date":"2026-01-08","document_count":12,"size_bytes":21500000,"linked_record_ids":[]}]""")
            .on("$base/records", "[]")
            .on("$base/lab-catalog", "{}")
        val vm = testViewModel(api.repository().also { repo = it })
        compose.marketing(tab = RECORDS_ROUTE) {
            DocumentsScreen(vm, testSession(displayName = "Nicole Morgan", usage = usage.copy(storage_used_bytes = 26_000_000)), {})
        }
        compose.awaitText("Wrist X-ray")
        compose.awaitText("Endocrinology clinic letter")
        compose.capture("marketing-documents")
    }

    // -----------------------------------------------------------------------------------
    // Health Connect: what the phone and watch bring in
    // -----------------------------------------------------------------------------------

    @Test fun healthConnect() {
        api.on("$base/members", household)
            .on("$base/health-sources", """[{"id":"src-1","member_id":"mem-1","kind":"google_health","label":"Pixel 9 · Health Connect","reading_count":2846,"last_synced_at":"2026-09-07T12:52:00Z"}]""")
            .on("$base/integrations", "[]")
            // The latest of each type over the past week: the watch, a blood pressure cuff and a scale.
            .on("$base/measurements", canonicalReadingsJson("""[
              ${hc("hc-1", "blood_pressure", "mmHg", "2026-09-07T07:20:00Z", 116, "BP monitor", value2 = 74)},
              ${hc("hc-2", "heart_rate", "bpm", "2026-09-07T12:24:00Z", 72)},
              ${hc("hc-3", "weight", "kg", "2026-09-07T06:58:00Z", 64.2, "Smart scale")},
              ${hc("hc-4", "steps", "steps", "2026-09-07T12:30:00Z", 6218)},
              ${hc("hc-5", "oxygen_saturation", "%", "2026-09-07T06:40:00Z", 97)}]""").removeSuffix("]") + """,
              {"id":"hc-6","member_id":"mem-1","metric_type":"other","custom_metric":"resting_heart_rate","unit":"bpm","measured_at":"2026-09-07T06:40:00Z","value":58,"source":"device","source_id":"src-1","source_app":"Pixel Watch","canonical_status":"custom","canonical_version":1}]""")
            .on("$base/sleep-entries", """[{"id":"sl-1","member_id":"mem-1","night_of":"2026-09-07","source":"health_app","source_app":"Pixel Watch","duration_min":486,"duration_basis":"device","sleep_start":"2026-09-06T22:41:00Z","sleep_end":"2026-09-07T07:05:00Z"}]""")
        val vm = testViewModel(api.repository().also { repo = it })
        val access = com.dossiermd.health.HealthConnectAccess(true, false, true, listOf("Steps", "Heart rate", "Resting heart rate",
            "Heart rate variability", "Weight", "Height", "Body fat", "Basal metabolic rate", "Blood pressure", "Oxygen saturation",
            "Respiratory rate", "VO₂ max", "Sleep session", "Exercise session", "Distance",
            "Total calories burned", "Active calories burned", "Floors climbed", "Hydration").map { it to true })
        compose.marketing(tab = MORE_ROUTE) {
            VitalsScreen(vm, session(), {}, accessReader = { access }, now = java.time.Instant.parse("2026-09-07T13:00:00Z"))
        }
        compose.awaitText("Total readings encrypted and filed")
        compose.waitUntil(20_000) { compose.onAllNodesWithText("Loading recent readings…").fetchSemanticsNodes().isEmpty() }
        compose.capture("marketing-health-connect")
    }

    // -----------------------------------------------------------------------------------
    // Exercise: eight steady weeks of runs, strength and a weekly class
    // -----------------------------------------------------------------------------------

    @Test fun exercise() {
        ActivePerson.memberId = "mem-1"
        kotlinx.coroutines.runBlocking { WorkoutDraftStore.clear(RuntimeEnvironment.getApplication()) }
        val gson = com.google.gson.Gson()
        val day = LocalDate.of(2026, 9, 6)
        fun set(kg: Double, reps: Int) = WorkoutSetDto(weight = kg, reps = reps)
        // Eight weeks of the same routine, a little stronger and a little further each week: a
        // short run, a strength session, a reformer class and a long run.
        val sessions = (0 until 8).flatMap { week ->
            val monday = LocalDate.of(2026, 8, 31).minusWeeks(week.toLong())
            val gym = monday.plusDays(2)
            val load = 2.5 * (7 - week)
            listOf(
                WorkoutSessionOut("run-a-$week", "mem-1", monday.plusDays(1).toString(), activity_type = "running", title = "Morning run",
                    started_at = "${monday.plusDays(1)}T06:30:00Z", ended_at = "${monday.plusDays(1)}T07:02:00Z", total_distance_m = 5600.0 - week * 60, source = "health_connect"),
                WorkoutSessionOut("gym-$week", "mem-1", gym.toString(), title = "Lower body",
                    started_at = "${gym}T18:00:00Z", ended_at = "${gym}T18:46:00Z", exercises = listOf(
                        WorkoutExerciseDto(name = "Back squat", sets = List(3) { set(45.0 + load, 8) }),
                        WorkoutExerciseDto(name = "Romanian deadlift", sets = List(3) { set(40.0 + load, 10) }),
                        WorkoutExerciseDto(name = "Walking lunge", sets = List(3) { set(12.0, 12) }),
                    )),
                WorkoutSessionOut("class-$week", "mem-1", monday.plusDays(3).toString(), activity_type = "pilates", title = "Reformer pilates",
                    class_name = "Reformer pilates", studio = "Harbour Studio", duration_min = 50.0),
                WorkoutSessionOut("run-b-$week", "mem-1", monday.plusDays(5).toString(), activity_type = "running", title = "Long run",
                    started_at = "${monday.plusDays(5)}T08:00:00Z", ended_at = "${monday.plusDays(5)}T08:58:00Z", total_distance_m = 10200.0 - week * 150, source = "health_connect"),
            ).filter { it.performed_on <= day.toString() }
        }
        api.on("$base/members", household)
            .on("$base/workout-sessions", gson.toJson(sessions))
            .on("$base/workout-goal", gson.toJson(WorkoutGoalOut("mem-1", weekly_sessions_target = 4, max_hr_override = 186, resting_hr = 58)))
            .on("$base/exercise-catalog", "[]")
            .on("$base/events", """[{"id":"booked","member_id":"mem-1","event_type":"class","title":"Reformer pilates","scheduled_for":"2026-09-10T18:30:00Z","status":"scheduled","location":"Harbour Studio"}]""")
            .on("$base/measurements", "[]")
        val r = api.repository().also { repo = it }
        val roster = listOf(MemberDto(id = "mem-1", display_name = "Nicole Morgan"), MemberDto(id = "mem-2", display_name = "Jamie Turner"))
        RuntimeEnvironment.setQualifiers("xhdpi")
        compose.renderScreen(heightDp = 892,
            trailing = { PersonChip(r, FAMILY_ID, roster, selectedId = "mem-1") },
            below = { HubSubTabs(EXERCISE_VIEWS.map { SubTab(it.second, it.first) }, "overview", {}) }) {
            Column(Modifier.fillMaxSize()) {
                Box(Modifier.weight(1f)) { ExerciseScreen(r, session(), view = "overview", todayDate = day, onOpenView = {}) }
                DossierBottomBar(destinations = tabDestinations(), selectedRoute = TRENDS_ROUTE, onSelect = {}, onAdd = {})
            }
        }
        compose.awaitText("Training consistency")
        compose.capture("marketing-exercise")
    }

    // -----------------------------------------------------------------------------------
    // App lock: the PIN screen, dark
    // -----------------------------------------------------------------------------------

    @Test fun appLock() {
        val vm = testViewModel(api.repository().also { repo = it })
        compose.marketing(tab = null, theme = ThemeMode.DARK) { PinLockScreen(vm) }
        compose.awaitText("Enter your PIN to continue.")
        compose.onNode(androidx.compose.ui.test.hasSetTextAction()).performTextInput("2580")
        compose.waitForIdle()
        compose.capture("marketing-app-lock")
    }

    // -----------------------------------------------------------------------------------
    // Family tree: three generations, and where a thyroid condition runs
    // -----------------------------------------------------------------------------------

    @Test fun familyTree() {
        // Three generations, three to a row, so "Fit to screen" keeps every name legible: Nicole's
        // parents and Jamie's mother; Nicole's brother Tom beside Nicole and Jamie; Tom's daughter
        // beside Leo and Freya. Every hereditary record belongs to someone in the view.
        val people = """[
          {"id":"mem-1","display_name":"Nicole Morgan","is_self":true,"user_id":"user-1","sex":"female","birth_date":"1988-04-14"},
          {"id":"mem-2","display_name":"Jamie Turner","sex":"male","birth_date":"1987-11-02"},
          {"id":"mem-3","display_name":"Leo Turner","sex":"male","birth_date":"2018-06-21"},
          {"id":"mem-4","display_name":"Freya Turner","sex":"female","birth_date":"2021-02-09"},
          {"id":"mem-5","display_name":"Margaret Morgan","sex":"female","birth_date":"1961-08-30"},
          {"id":"mem-6","display_name":"Richard Morgan","sex":"male","birth_date":"1959-01-17"},
          {"id":"mem-7","display_name":"Anne Turner","sex":"female","birth_date":"1958-05-03"},
          {"id":"mem-8","display_name":"Tom Morgan","sex":"male","birth_date":"1985-09-12"},
          {"id":"mem-9","display_name":"Ava Morgan","sex":"female","birth_date":"2016-03-27"}]"""
        fun node(id: String, name: String, year: Int, degree: Int?, gen: Int, relation: String, self: Boolean = false) =
            """{"id":"$id","display_name":"$name","is_self":$self,"birth_year":$year,"degree":${degree ?: "null"},"generation":$gen,"relation":"$relation"}"""
        fun parent(from: String, to: String) = """{"from_member_id":"$from","to_member_id":"$to","relation_type":"parent"}"""
        fun partner(from: String, to: String) = """{"from_member_id":"$from","to_member_id":"$to","relation_type":"partner"}"""
        api.on("$base/members", people)
            .on("$base/tree", """{"root_member_id":"mem-1","nodes":[
                ${node("mem-6", "Richard Morgan", 1959, 1, -1, "Father")},
                ${node("mem-5", "Margaret Morgan", 1961, 1, -1, "Mother")},
                ${node("mem-7", "Anne Turner", 1958, null, -1, "Mother-in-law")},
                ${node("mem-8", "Tom Morgan", 1985, 2, 0, "Brother")},
                ${node("mem-1", "Nicole Morgan", 1988, 0, 0, "You", self = true)},
                ${node("mem-2", "Jamie Turner", 1987, null, 0, "Partner")},
                ${node("mem-9", "Ava Morgan", 2016, 3, 1, "Niece")},
                ${node("mem-3", "Leo Turner", 2018, 1, 1, "Son")},
                ${node("mem-4", "Freya Turner", 2021, 1, 1, "Daughter")}],
              "edges":[
                ${partner("mem-6", "mem-5")},
                ${parent("mem-6", "mem-8")}, ${parent("mem-5", "mem-8")},
                ${parent("mem-6", "mem-1")}, ${parent("mem-5", "mem-1")},
                ${parent("mem-7", "mem-2")},
                ${partner("mem-1", "mem-2")},
                ${parent("mem-8", "mem-9")},
                ${parent("mem-1", "mem-3")}, ${parent("mem-2", "mem-3")},
                ${parent("mem-1", "mem-4")}, ${parent("mem-2", "mem-4")}]}""")
            .on("$base/tree/connected", """{"root_logical_id":"self","units":[{"family_id":"$FAMILY_ID","name":"Morgan family"}],"nodes":[],"edges":[]}""")
            .on("$base/records", """[
              {"id":"r-1","member_id":"mem-5","record_type":"condition","title":"Hypothyroidism","is_hereditary":true},
              {"id":"r-2","member_id":"mem-1","record_type":"condition","title":"Hypothyroidism","is_hereditary":true},
              {"id":"r-3","member_id":"mem-6","record_type":"condition","title":"Type 2 diabetes","is_hereditary":true},
              {"id":"r-4","member_id":"mem-7","record_type":"condition","title":"High blood pressure","is_hereditary":true}]""")
            .on("$base/family-history", """{"entries":[]}""")
        val vm = testViewModel(api.repository().also { repo = it })
        val s = testSession(displayName = "Nicole Morgan", usage = usage, onboarding = mapOf("welcome" to "done", "people" to "done"))
        compose.marketing(tab = MORE_ROUTE) { TreeScreen(vm, s) {} }
        compose.awaitText("Nicole Morgan (you)")
        compose.awaitText("Daughter")
        compose.onNodeWithText("Fit to screen").performClick()
        compose.awaitText("Actual size")
        compose.capture("marketing-family-tree")
    }
}
