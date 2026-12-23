package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.performClick
import org.junit.After
import org.junit.Assert
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Regression coverage: API keys had no back chevron — the system back gesture was
 *  the only way out, unlike sibling More leaves (Devices, Activity log). */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class ApiKeysScreenTest {
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi

    @Before fun setup() { api = FakeApi().on("me/api-tokens", "[]") }
    @After fun teardown() { api.stop() }

    @Test fun backChevronCallsOnBack() {
        var backCount = 0
        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession(), onBack = { backCount++ }) }
        compose.awaitText("You have no API keys.")
        compose.onNodeWithContentDescription("Back").assertIsDisplayed().performClick()
        Assert.assertEquals(1, backCount)
    }

    @Test fun noBackChevronWhenOnBackOmitted() {
        compose.renderScreen { StandaloneApiKeysScreen(api.repository(), testSession()) }
        compose.awaitText("You have no API keys.")
        Assert.assertEquals(0, compose.countOf("Back"))
    }
}
