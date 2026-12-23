package com.dossiermd.ui

import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.padding
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.ui.design.DossierShell
import com.dossiermd.ui.theme.ThemeMode
import com.github.takahirom.roborazzi.captureRoboImage
import com.google.gson.Gson
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode
import java.time.LocalDate
import java.time.Instant

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk=[36], application=android.app.Application::class)
class PersonPickerIntegrationTest {
    @get:Rule val compose=createComposeRule()
    private lateinit var api:FakeApi
    private val first=MemberDto("mem-1","Maya Ellison",is_self=true)
    private val second=MemberDto("mem-2","Alexandria-Catherine Montgomery-Worthington")
    @Before fun setup() {
        api=FakeApi().withAdaptiveMeasurementFixture()
        ActivePerson.memberId="mem-1"
        api.on("families/$FAMILY_ID/members",Gson().toJson(listOf(first,second)))
        val secondReading="""[{"id":"second-bp","member_id":"mem-2","metric_type":"blood_pressure","unit":"mmHg","measured_at":"2026-09-08T08:00:00Z","value":117,"value2":74,"source":"manual"}]"""
        api.onQuery("families/$FAMILY_ID/measurements",mapOf("member_id" to "mem-2"),canonicalReadingsJson(secondReading))
        api.onQuery("families/$FAMILY_ID/metric-ranges",mapOf("member_id" to "mem-2"),"[]")
        api.onQuery("families/$FAMILY_ID/measurements/daily",mapOf("member_id" to "mem-2"),"""{"coverage":{"complete":true,"rebuilding":false,"truncated":false},"days":[{"member_id":"mem-2","metric_type":"blood_pressure","day":"2026-09-08","hour":8,"grain":"hour","count":1,"mean":117,"min":117,"max":117,"first":117,"last":117,"total":117,"unit":"mmHg","value2_mean":74}]}""")
    }
    @After fun close() { api.stop();ActivePerson.memberId=null }
    @Test fun openedLightPickerUsesActualMemberAndChangesReadingQuery() = picker("person-picker-open-light")
    @Test fun openedDarkPickerKeepsActiveMarker() = picker("person-picker-open-dark",ThemeMode.DARK)
    @Test fun openedLargePickerKeepsFullNamesReachable() = picker("person-picker-open-large",scale=2f)
    @Test fun singlePersonDoesNotOfferASelector() {
        api.on("families/$FAMILY_ID/members",Gson().toJson(listOf(first)))
        render(people=listOf(first))
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").assertDoesNotExist()
        // Not an exact match: the hero's value+unit merged into one `ValueUnit` text node
        // ("one number+unit"), so the accessible text is "128/82  mmHg", not "128/82"
        // standalone, and it also now appears in more than one merged node (hero, recent row).
        compose.awaitText("128/82")
    }
    private fun picker(name:String,theme:ThemeMode=ThemeMode.LIGHT,scale:Float=1f) {
        render(theme,scale)
        compose.onNodeWithContentDescription("Showing Maya Ellison. Switch person").performClick()
        compose.onNode(isPopup()).assertExists()
        compose.onAllNodesWithContentDescription("Selected").assertCountEquals(1)
        compose.onNode(hasText(first.display_name) and hasContentDescription("Selected")).assertExists()
        compose.onNodeWithText(second.display_name,substring=false).assertIsDisplayed()
        compose.waitForIdle()
        if (scale >= 1.6f) {
            val row = compose.onNodeWithText(second.display_name, substring=false).getUnclippedBoundsInRoot()
            Assert.assertTrue("Enlarged menu uses the available phone width", (row.right - row.left).value >= 370f)
            Assert.assertTrue("Full long name fits vertically within the popup", (row.bottom - row.top).value < 160f)
        }
        compose.onNode(isPopup()).captureRoboImage("src/test/snapshots/$name.png",SCREENSHOT_OPTIONS)
        compose.onNodeWithText(second.display_name,substring=false).performClick()
        compose.awaitText("117/74")
        compose.onNodeWithContentDescription("Showing ${second.display_name}. Switch person").assertIsDisplayed()
        Assert.assertEquals("mem-2",ActivePerson.memberId)
        Assert.assertTrue(api.requestUrls.any { it.contains("/measurements?") && it.contains("member_id=mem-2") })
        compose.onNodeWithText("128/82",substring=false).assertDoesNotExist()
        compose.onNodeWithContentDescription("Showing ${second.display_name}. Switch person").performClick()
        compose.onAllNodesWithContentDescription("Selected").assertCountEquals(1)
        compose.onNode(hasText(second.display_name) and hasContentDescription("Selected")).assertExists()
    }
    private fun render(theme:ThemeMode=ThemeMode.LIGHT,scale:Float=1f,people:List<MemberDto> = listOf(first,second)) {
        val vm=testViewModel(api.repository())
        compose.renderScreen(theme=theme,widthDp=412,heightDp=892,fontScale=scale,
            trailing={ PersonChip(vm.repo,FAMILY_ID,people) }) {
            DossierShell(tabDestinations(),TRENDS_ROUTE,{},{}) { padding ->
                Box(Modifier.fillMaxSize().padding(padding)) {
                    MeasurementsScreen(vm,testSession(onboarding=mapOf("welcome" to "done","measurements" to "done")),
                        preselectMetric="blood_pressure",currentDay=LocalDate.of(2026,9,8),
                        currentTimeMillis=Instant.parse("2026-09-08T12:00:00Z").toEpochMilli(),
                        onLogReading = { _, _, _ -> })
                }
            }
        }
        compose.awaitText("128/82")
        compose.awaitText("Target 110")
        compose.awaitMeasurementDetail()
        compose.waitForIdle()
    }
}
