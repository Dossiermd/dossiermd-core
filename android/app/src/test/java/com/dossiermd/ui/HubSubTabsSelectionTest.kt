package com.dossiermd.ui

import androidx.compose.material3.Text
import androidx.compose.runtime.mutableStateOf
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.design.HubSubTabs
import com.dossiermd.ui.design.SubTab
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@Config(sdk=[36], application=android.app.Application::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
class HubSubTabsSelectionTest {
    @get:Rule val compose=createComposeRule()
    @Test fun phoneRevealsDeepLinkedAssessmentsAndEpisodesWithoutStealingManualScroll() = check(1f)
    @Test fun enlargedRevealsDeepLinkedAssessmentsAndEpisodesWithoutStealingManualScroll() = check(2f)
    private fun check(scale:Float) {
        val selected=mutableStateOf("assessments")
        val unrelated=mutableStateOf(0)
        // The Track pill row that used to wrap this is gone, but HubSubTabs is still every hub's one
        // row of sub-views. The Trends library's own list is long enough to overflow a phone at any
        // font scale, which is the case the reveal-once rule exists for.
        val tabs=trendsDests.map { SubTab(it.label,it.route) }
        Assert.assertTrue(tabs.any { it.route=="assessments" })
        Assert.assertTrue(tabs.any { it.route=="episodes" })
        compose.renderScreen(fontScale=scale) {
            ScreenColumn("Trends", below={ HubSubTabs(tabs,selected.value,{selected.value=it.route}) }) {
                Text("Unrelated refresh ${unrelated.value}")
            }
        }
        fun awaitVisible(label:String) {
            compose.onNodeWithText(label,substring=false).assertExists()
            compose.waitUntil(10_000) {
                runCatching {
                    val node=compose.onNodeWithText(label,substring=false)
                    val bounds=node.getUnclippedBoundsInRoot()
                    val viewport=compose.onRoot().getUnclippedBoundsInRoot()
                    node.isDisplayed() && bounds.left>=viewport.left && bounds.right<=viewport.right
                }.getOrDefault(false)
            }
            compose.onNodeWithText(label,substring=false).assertIsSelected()
        }
        awaitVisible("Assessments")
        compose.capture(if(scale==1f) "hub-tabs-selected-assessments" else "hub-tabs-selected-assessments-large")
        // A user can still scroll to the first tab; ordinary recomposition must not yank it back.
        compose.onNodeWithText("Measurements",substring=false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Assessments",substring=false).assertIsNotDisplayed()
        compose.runOnIdle { unrelated.value++ }
        compose.onNodeWithText("Measurements",substring=false).assertIsDisplayed()
        compose.onNodeWithText("Assessments",substring=false).assertIsNotDisplayed()
        compose.runOnIdle { selected.value="episodes" }
        awaitVisible("Episodes")
        compose.capture(if(scale==1f) "hub-tabs-selected-episodes" else "hub-tabs-selected-episodes-large")
        compose.onNodeWithText("Measurements",substring=false).performScrollTo().performClick()
        awaitVisible("Measurements")
        Assert.assertEquals("measurements",selected.value)
    }
}
