package com.dossiermd.ui

import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.LocalScreenBack
import com.dossiermd.ui.design.PersonSwitcherChip
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.SegmentedControl
import com.dossiermd.ui.design.SubTab
import com.dossiermd.ui.design.SwitchablePerson
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.theme.ThemeMode
import java.time.LocalDate
import org.junit.After
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** The one-line header of a page opened from a tab: Back, title, person, and a hub's tabs under them. */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class PushedHeaderScreenshotTest {
    @get:Rule val compose = createComposeRule()
    private var api: FakeApi? = null

    @After fun teardown() {
        api?.stop()
        ActivePerson.memberId = null
    }

    private val chip: @Composable () -> Unit = {
        PersonSwitcherChip(
            people = listOf(SwitchablePerson("mem-1", "Maya Ellison"), SwitchablePerson("mem-2", "Robert Ellison")),
            selectedId = "mem-1",
            onSelect = {},
            avatar = { _, size -> Box(Modifier.size(size).background(MaterialTheme.colorScheme.primary, CircleShape)) },
        )
    }

    private fun treatments(cycles: String, theme: ThemeMode) {
        ActivePerson.memberId = "mem-1"
        val fake = FakeApi()
            .on("families/$FAMILY_ID/members", """[{"id":"mem-1","display_name":"Maya Ellison","is_self":true}]""")
            .on("families/$FAMILY_ID/treatment-cycles", cycles)
        api = fake
        val repo = fake.repository()
        compose.renderScreen(
            theme = theme,
            trailing = chip,
            below = {
                HubSubTabs(
                    listOf(SubTab("Medications", "m"), SubTab("Supplements", "s"), SubTab("Treatment cycles", "t")),
                    selected = "t",
                    onSelect = {},
                )
            },
        ) {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                TreatmentScreen(repo, testSession(), LocalDate.of(2026, 9, 6))
            }
        }
        compose.awaitText("Add treatment")
    }

    @Test fun hubPageWithTabs() {
        treatments(
            """[{"id":"c1","member_id":"mem-1","started_on":"2026-08-10","cycle_length_days":14,"cycles_planned":6,"status":"active","regimen":"Adalimumab"}]""",
            ThemeMode.LIGHT,
        )
        compose.capture("pushed-header-treatments")
    }

    @Test fun hubPageWithNothingRecorded() {
        treatments("[]", ThemeMode.DARK)
        compose.capture("pushed-header-treatments-empty-dark")
    }

    @Test fun everyShape() = shapes(1f, "pushed-header-shapes")

    @Test fun everyShapeWithLargeText() = shapes(2f, "pushed-header-shapes-large")

    private fun shapes(fontScale: Float, name: String) {
        compose.renderScreen(fontScale = fontScale, heightDp = 1100) {
            CompositionLocalProvider(LocalScreenBack provides {}) {
                Column {
                    ScreenHeader("Lab results", trailing = chip)
                    ScreenHeader("Measurement data", trailing = chip)
                    ScreenHeader("Where readings come from")
                    ScreenHeader("Crohn's disease", eyebrow = "Maya Ellison", trailing = { TextButton(onClick = {}) { Text("Edit") } })
                    ScreenHeader("Robert Ellison", intro = "Father · 62 years", trailing = { TextButton(onClick = {}) { Text("Timeline") } })
                    ScreenHeader("Family tree", trailing = {
                        SegmentedControl(listOf("Graph" to "Graph", "List" to "List", "Connected" to "Connected"), selected = "Graph", onSelect = {})
                    })
                    ScreenHeader("Full blood count and differential with film", trailing = chip)
                    ScreenHeader("A discharge letter from the Northgate hospital cardiology department, September 2026")
                }
            }
        }
        compose.capture(name)
    }
}
