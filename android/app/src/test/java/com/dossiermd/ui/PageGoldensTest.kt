package com.dossiermd.ui

import androidx.compose.runtime.Composable
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.ClientUpgradeState
import com.dossiermd.data.UPDATE_REQUIRED_TITLE
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** One light and one double-size picture of each page that no other suite draws. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PageGoldensTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private val api = FakeApi().on("families/$FAMILY_ID/members",
        """[{"id":"mem-1","family_id":"$FAMILY_ID","display_name":"Robert Ellison","is_self":true}]""")

    @Before fun setup() { ActivePerson.clear(); OfflineState.markOnline() }
    @After fun teardown() { ClientUpgradeState.clear(); api.stop(); ActivePerson.clear() }

    private fun picture(name: String, large: Boolean, ready: String, content: @Composable () -> Unit) {
        compose.renderScreen(fontScale = if (large) 2f else 1f, content = content)
        compose.awaitText(ready)
        compose.capture("page-$name" + if (large) "-large" else "")
    }

    private fun updateRequired(large: Boolean) {
        ClientUpgradeState.raise()
        picture("update-required", large, UPDATE_REQUIRED_TITLE) { UpdateRequiredScreen(check = { null }, onOpenStore = {}) }
    }
    @Test fun updateRequired() = updateRequired(false)
    @Test fun updateRequiredLarge() = updateRequired(true)

    private fun measurementData(large: Boolean) {
        api.onReadings(FAMILY_ID, """[
          {"id":"r1","member_id":"mem-1","metric_type":"weight","value":82.4,"unit":"kg","measured_at":"2026-11-03T07:10:00Z","source":"manual"},
          {"id":"r2","member_id":"mem-1","metric_type":"weight","value":82.9,"unit":"kg","measured_at":"2026-10-27T07:05:00Z","source":"withings"},
          {"id":"r3","member_id":"mem-1","metric_type":"height","value":181,"unit":"cm","measured_at":"2026-10-20T09:00:00Z","source":"manual","notes":"At the clinic"}
        ]""")
        val vm = compose.loggedInTestViewModel(api.repository())
        picture("measurement-data", large, "82.4") { MeasurementDataScreen(vm, testSession()) }
    }
    @Test fun measurementData() = measurementData(false)
    @Test fun measurementDataLarge() = measurementData(true)

    private fun intimacy(large: Boolean) {
        api.on("families/$FAMILY_ID/cycle-logs", """[
          {"id":"c1","member_id":"mem-1","logged_on":"2026-11-02","sexual_activity":"protected"},
          {"id":"c2","member_id":"mem-1","logged_on":"2026-10-25","sexual_activity":"unprotected"}
        ]""")
        val vm = compose.loggedInTestViewModel(api.repository())
        picture("intimacy", large, "Intimacy days") { CycleScreen(vm, testSession(), intimacyOnly = true) }
    }
    @Test fun intimacy() = intimacy(false)
    @Test fun intimacyLarge() = intimacy(true)

    private fun security(large: Boolean) {
        api.on("auth/2fa/status", """{"enabled":false}""")
            .on("auth/vault-keys", """{"user_id":"user-1","has_secret_key":false,"family_keys":[],"vault_epoch":{}}""")
            .on("auth/vault-epoch", """{"epoch":{}}""")
        val vm = compose.loggedInTestViewModel(api.repository())
        picture("security", large, "Password") { SecurityScreen(vm, testSession()) }
    }
    @Test fun security() = security(false)
    @Test fun securityLarge() = security(true)

    private fun aiAssistants(large: Boolean) {
        api.onMethod("me/mcp", "GET", """{"available":true,"endpoint_url":"https://dossiermd.example.org/api/v1/mcp","grants":[
          {"id":"g1","family_id":"$FAMILY_ID","family_name":"Ellison household","name":"Claude","client_name":"Claude",
           "redirect_host":"claude.ai","scope":"write","kind":"oauth","created_at":"2026-11-01T10:00:00Z"}]}""")
        val session = testSession(featureFlags = TEST_FEATURE_FLAGS + ("mcp_connector" to true))
        picture("ai-assistants", large, "Data goes to claude.ai") { AiAssistantsScreen(api.repository(), session) }
    }
    @Test fun aiAssistants() = aiAssistants(false)
    @Test fun aiAssistantsLarge() = aiAssistants(true)

    private fun yearInReview(large: Boolean) {
        // The page covers the twelve months up to today: dates hang on this month, so the picture never ages.
        fun month(back: Long) = todayDate().withDayOfMonth(1).minusMonths(back).toString()
        api.on("families/$FAMILY_ID/workout-sessions", """[
          {"id":"w1","member_id":"mem-1","performed_on":"${month(1)}","activity_type":"running","started_at":"${month(1)}T08:00:00Z","ended_at":"${month(1)}T08:42:00Z","total_distance_m":7200,"status":"completed","exercises":[]},
          {"id":"w2","member_id":"mem-1","performed_on":"${month(3)}","activity_type":"running","started_at":"${month(3)}T08:00:00Z","ended_at":"${month(3)}T08:35:00Z","total_distance_m":6000,"status":"completed","exercises":[]}
        ]""")
            .on("families/$FAMILY_ID/episodes", """[
          {"id":"e1","member_id":"mem-1","kind":"headache","started_at":"${month(2)}T12:00:00Z"},
          {"id":"e2","member_id":"mem-1","kind":"headache","started_at":"${month(8)}T12:00:00Z"},
          {"id":"e3","member_id":"mem-1","kind":"headache","started_at":"${month(9)}T12:00:00Z"}
        ]""")
            .on("families/$FAMILY_ID/events", """[{"id":"v1","member_id":"mem-1","title":"Dentist","event_type":"appointment","scheduled_for":"${month(4)}","status":"completed"}]""")
            .on("families/$FAMILY_ID/sleep-entries", """[{"id":"s1","member_id":"mem-1","night_of":"${month(1)}","duration_min":440},
          {"id":"s2","member_id":"mem-1","night_of":"${month(2)}","duration_min":425}]""")
        picture("year-in-review", large, "episodes logged") { YearReviewScreen(api.repository(), testSession()) }
    }
    @Test fun yearInReview() = yearInReview(false)
    @Test fun yearInReviewLarge() = yearInReview(true)
}
