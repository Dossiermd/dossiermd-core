package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.theme.ThemeMode
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class MoreCardParityTest {
    @get:Rule val compose = createComposeRule()
    @Test fun lightCardsKeepEveryExactDestination() = check(false)
    @Test fun darkDoubleTextCardsKeepEveryExactDestination() = check(true)
    private fun check(large: Boolean) {
        // The rendered More projection; raw registries still own utility routes.
        val entries = moreGroups.flatMap { group ->
            group.dests.filter { it.placement != NavPlacement.UTILITY || it == Dest.Notifications }
                .sortedBy { if (it.placement == NavPlacement.PINNED) 2 else if (it in morePrimaryDestinations) 0 else 1 }.map {
                val (label, summary) = morePresentation(it)
                HubEntry(it.route, label, it.icon, group.title.orEmpty(), summary.ifBlank { null })
            }
        }
        val projected = entries + HubEntry(settingsPanelRoute("features"), "More features", Dest.Settings.icon, "System")
        val selected = mutableListOf<String>()
        compose.renderScreen(theme = if (large) ThemeMode.DARK else ThemeMode.LIGHT, fontScale = if (large) 2f else 1f) {
            MoreScreen(projected, moreGroups.mapNotNull { it.title }, selected::add)
        }
        compose.awaitText("More")
        compose.capture(if (large) "more-bordered-groups-dark-large" else "more-bordered-groups-light")
        projected.forEach { entry ->
            val row = compose.onNode(hasText(entry.label, substring = false) and hasClickAction())
            row.performScrollTo().assertIsDisplayed()
            val bounds = row.getUnclippedBoundsInRoot()
            assertTrue((bounds.bottom - bounds.top).value >= 44f)
            row.performClick()
            assertEquals(entry.route, selected.last())
        }
        assertEquals(projected.map { it.route }, selected)
    }
}
