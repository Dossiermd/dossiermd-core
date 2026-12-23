package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.*
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SubTab
import com.dossiermd.ui.theme.ThemeMode
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ExerciseRedesignScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private val day = LocalDate.of(2026,9,6)
    private val gson = Gson()
    @Before fun setup() {
        // These fixtures start without a resumable workout; editor tests persist drafts.
        kotlinx.coroutines.runBlocking {
            val context = org.robolectric.RuntimeEnvironment.getApplication()
            WorkoutDraftStore.clear(context)
            Assert.assertNull(WorkoutDraftStore.load(context))
        }
        ActivePerson.memberId = "mem-1"
        api = FakeApi()
        api.on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","birth_year":1987},{"id":"mem-2","display_name":"Robert Ellison"}]""")
        val exercises = listOf(WorkoutExerciseDto(catalog_item_id="squat",name="Back squat",
            sets=List(4) { WorkoutSetDto(weight=82.5,reps=5) }),
            WorkoutExerciseDto(catalog_item_id="bench",name="Bench press",sets=List(3) { WorkoutSetDto(weight=55.0,reps=5) }))
        val sessions = listOf(
            WorkoutSessionOut("baseline","mem-1","2026-08-10", duration_min=45.0,exercises=exercises),
            WorkoutSessionOut("strength","mem-1","2026-09-01",duration_min=58.0,exercises=exercises),
            WorkoutSessionOut("run","mem-1","2026-09-02",activity_type="running",title="Morning run",
                started_at="2026-09-02T08:00:00Z",ended_at="2026-09-02T08:40:00Z",total_distance_m=5000.0,source="health_connect"),
            WorkoutSessionOut("class","mem-1","2026-09-03",activity_type="pilates",title="Reformer pilates",class_name="Reformer pilates",studio="Studio Nine",duration_min=50.0),
            WorkoutSessionOut("sport","mem-1","2026-09-04",activity_type="sport",title="Tennis",notes="Doubles",duration_min=90.0))
        api.on("families/$FAMILY_ID/workout-sessions", gson.toJson(sessions))
        api.on("families/$FAMILY_ID/workout-goal",gson.toJson(WorkoutGoalOut("mem-1",weekly_sessions_target=4,max_hr_override=180,resting_hr=60)))
        api.on("families/$FAMILY_ID/exercise-catalog",gson.toJson(listOf(
            ExerciseCatalogItemOut("squat","Back squat",primary_muscles=listOf("quadriceps","glutes"),secondary_muscles=listOf("hamstrings")),
            ExerciseCatalogItemOut("bench","Bench press",primary_muscles=listOf("chest"),secondary_muscles=listOf("triceps")))))
        api.on("families/$FAMILY_ID/events", """[{"id":"booked","member_id":"mem-1","event_type":"class","title":"Vinyasa flow","scheduled_for":"2026-09-09T07:00:00Z","status":"scheduled","location":"Studio Nine"}]""")
        api.on("families/$FAMILY_ID/measurements",gson.toJson(listOf(125.0,139.0,145.0,158.0,176.0).mapIndexed { i,value ->
            MeasurementOut("hr$i","mem-1","heart_rate","bpm","2026-09-02T08:${(i+10).toString()}:00Z",value,canonical_value=value,canonical_unit="bpm",canonical_status="ready",canonical_version=1)
        }))
    }
    @After fun teardown() { api.stop(); ActivePerson.memberId=null }

    /** The roster the shell's person chip is built from — Exercise no longer places one of its
     *  own, so a standalone render supplies the slot the shell normally fills. */
    private val memberDtos = listOf(
        MemberDto(id = "mem-1", display_name = "Maya Ellison"),
        MemberDto(id = "mem-2", display_name = "Robert Ellison"),
    )

    private fun render(view: String, theme: ThemeMode=ThemeMode.LIGHT, scale: Float=1f, role:String="owner", onView:(String)->Unit={}) {
        val repo = api.repository()
        compose.renderScreen(widthDp=412,heightDp=892,theme=theme,fontScale=scale,
            trailing = { PersonChip(repo, FAMILY_ID, memberDtos, selectedId = "mem-1") },
            below = { HubSubTabs(EXERCISE_VIEWS.map { SubTab(it.second,it.first) },view,{ onView(it.route) }) }) {
            ExerciseScreen(repo,testSession(role=role),view=view,todayDate=day,onOpenView=onView)
        }
        compose.awaitText("Workouts, goals & details")
        when(view) {
            "overview" -> compose.awaitText("Training consistency")
            "strength" -> compose.awaitText("Weekly sets by muscle")
            "cardio" -> compose.awaitText("Share of recorded readings · last 90 days")
            "classes" -> compose.awaitText("Vinyasa flow")
            "sport" -> compose.awaitText("Tennis")
        }
        compose.onAllNodesWithText("Resume", substring = false).assertCountEquals(0)
    }

    @Test fun `overview hero leads with its actions and the disclosure holds only history`() {
        var opened = ""
        render("overview",onView={opened=it})
        // The action row is under the hero, not behind the disclosure: no tap first.
        compose.shows("Start workout")
        compose.shows("Log")
        compose.shows("Import route")
        compose.capture("screen-exercise-overview")
        compose.onNodeWithText("Strength").performClick()
        Assert.assertEquals("strength",opened)
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.awaitText("Recent workouts")
    }
    @Test fun `strength shows real muscle credit records and volume`() {
        render("strength")
        compose.capture("screen-exercise-strength")
        compose.onNodeWithText("Personal records").performScrollTo()
        compose.capture("screen-exercise-strength-records")
    }
    @Test fun `cardio has recording actions and honest complete-reading zones`() {
        render("cardio")
        // The hero action row logs past sessions; the GPS card records a live one.
        compose.shows("Start workout")
        compose.shows("Log")
        compose.shows("Start")
        compose.shows("Heart-rate zones")
        compose.capture("screen-exercise-cardio")
    }
    @Test fun `classes show actual booked and attended classes`() {
        render("classes")
        compose.shows("Reformer pilates")
        compose.shows("Book a class")
        compose.capture("screen-exercise-classes")
    }
    @Test fun `sport shows canonical activity breakdown and recent title`() {
        render("sport")
        compose.capture("screen-exercise-sport")
    }
    @Test fun `overview dark and enlarged card remain readable`() {
        render("overview",theme=ThemeMode.DARK,scale=2f)
        compose.capture("screen-exercise-overview-dark-large")
        compose.onNodeWithText("A week counts when it hits your 4-workout goal.").performScrollTo()
        compose.capture("screen-exercise-consistency-large")
    }
    @Test fun `cardio dark and enlarged zones remain readable`() {
        render("cardio",theme=ThemeMode.DARK,scale=2f)
        compose.onNodeWithText("Heart-rate zones").performScrollTo()
        compose.capture("screen-exercise-cardio-dark-large")
        compose.onNodeWithText("Across 5 in-workout heart-rate readings · max HR 180 bpm · resting 60 bpm (Karvonen)").performScrollTo()
        compose.capture("screen-exercise-cardio-zones-large")
    }
    @Test fun `viewer cannot start GPS or open cardio logger`() {
        render("cardio",role="viewer")
        compose.onNodeWithText("Start").assertDoesNotExist()
        compose.onNodeWithText("Start workout").assertDoesNotExist()
        compose.onNodeWithText("Log", substring = false).assertDoesNotExist()
        compose.onNodeWithText("Workouts, goals & details", substring = true).performScrollTo().performClick()
        compose.onNodeWithText("Start workout").assertDoesNotExist()
        compose.onNodeWithText("Import route").assertDoesNotExist()
        Assert.assertFalse(api.requests.any { it.startsWith("POST ") })
    }
    @Test fun `failed exact HR read does not display sampled zone percentages`() {
        api.on("families/$FAMILY_ID/measurements","""{"detail":"offline"}""",503)
        val repo=api.repository()
        compose.renderScreen { ExerciseScreen(repo,testSession(),view="cardio",todayDate=day) }
        compose.awaitText("Heart-rate history unavailable. Zones need complete readings.")
        compose.onNodeWithText("Share of recorded readings · last 90 days").assertDoesNotExist()
    }
    @Test fun `exercise and classes flags prevent data reads`() {
        val session=testSession().copy(featureFlags=mapOf("exercise_classes" to false))
        compose.renderScreen { ExerciseScreen(api.repository(),session,view="classes",todayDate=day) }
        compose.awaitText("This exercise view is hidden.")
        Assert.assertFalse(api.requests.any { it.contains("workout-sessions") })
    }
    @Test fun `exact workout and HR helpers bypass wrapped fallback`() = kotlinx.coroutines.runBlocking {
        val repo=api.repository()
        val raw=repo.rawApi
        var wrappedCalls=0
        val wrapped=java.lang.reflect.Proxy.newProxyInstance(ApiService::class.java.classLoader,arrayOf(ApiService::class.java)) { _,method,args ->
            if(method.name in setOf("measurements","workoutSessions")) { wrappedCalls++; throw java.io.IOException("Sampled fallback") }
            method.invoke(raw,*(args?:emptyArray()))
        }
        DossierMDRepository::class.java.getDeclaredField("api").apply { isAccessible=true }.set(repo,wrapped)
        Assert.assertEquals(5,loadExerciseHistory(repo,FAMILY_ID,"mem-1",day).items.size)
        Assert.assertEquals(5,loadExerciseHeartRates(repo,FAMILY_ID,"mem-1",day).size)
        Assert.assertEquals(0,wrappedCalls)
    }
    @Test fun full_heart_rate_route_keeps_aliases_for_the_checked_consumer() = kotlinx.coroutines.runBlocking {
        OfflineState.markOnline()
        val rows=listOf(
            MeasurementOut("bpm","mem-1","heart_rate","bpm","${day}T08:00:00Z",60.0,canonical_value=60.0,canonical_unit="bpm",canonical_status="ready",canonical_version=1),
            MeasurementOut("alias","mem-1","heart_rate","beats/min","${day}T08:01:00Z",80.0,canonical_value=80.0,canonical_unit="bpm",canonical_status="ready",canonical_version=1),
            MeasurementOut("excluded","mem-1","heart_rate","Hz","${day}T08:02:00Z",999.0,canonical_status="unconvertible",canonical_version=1))
        api.on("families/$FAMILY_ID/measurements",gson.toJson(rows))
        val originals=loadExerciseHeartRates(api.repository(),FAMILY_ID,"mem-1",day)
        Assert.assertEquals(3,originals.size)
        Assert.assertEquals(listOf(60.0,80.0),checkedHeartRateRows(originals).map { it.value })
        Assert.assertEquals(70.0,wearableMeasurementTotals(originals).averageHr!!,0.0)
    }

}
