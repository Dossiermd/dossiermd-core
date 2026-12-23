package com.dossiermd.ui

import androidx.navigation.NavHostController
import androidx.navigation.compose.ComposeNavigator
import androidx.navigation.compose.composable
import androidx.navigation.createGraph
import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import org.junit.Assert.*
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class OperatorDisabledRouteTest {
    @get:Rule val compose = createComposeRule()

    @Test fun redirectDiscardsSavedHomeStackContainingRejectedDestination() {
        val nav = NavHostController(RuntimeEnvironment.getApplication())
        nav.navigatorProvider.addNavigator(ComposeNavigator())
        nav.setViewModelStore(androidx.lifecycle.ViewModelStore())
        val owner = object : androidx.lifecycle.LifecycleOwner {
            override val lifecycle = androidx.lifecycle.LifecycleRegistry(this)
        }
        owner.lifecycle.currentState = androidx.lifecycle.Lifecycle.State.RESUMED
        nav.setLifecycleOwner(owner)
        nav.graph = nav.createGraph(startDestination = "me") {
            composable("me") {}
            composable("home") {}
            composable("cycle") {}
            composable("more") {}
        }
        nav.navigate("home")
        nav.navigate("cycle")
        nav.navigate("more") { popUpTo("me") { saveState = true }; restoreState = true }
        // A normal tab switch intentionally restores its whole stack, including Cycle.
        nav.navigate("home") { popUpTo("me") { saveState = true }; restoreState = true }
        assertEquals("cycle", nav.currentDestination?.route)
        redirectDisabledRouteHome(nav)
        assertEquals("home", nav.currentDestination?.route)
        assertFalse(nav.popBackStack())
    }

    @Test fun forcedDisabledStartCanRedirectToCleanHomeWithoutReturningToDisabledPage() {
        val nav = NavHostController(RuntimeEnvironment.getApplication())
        nav.navigatorProvider.addNavigator(ComposeNavigator())
        nav.setViewModelStore(androidx.lifecycle.ViewModelStore())
        val owner = object : androidx.lifecycle.LifecycleOwner {
            override val lifecycle = androidx.lifecycle.LifecycleRegistry(this)
        }
        owner.lifecycle.currentState = androidx.lifecycle.Lifecycle.State.RESUMED
        nav.setLifecycleOwner(owner)
        nav.graph = nav.createGraph(startDestination = "cycle") {
            composable("cycle") {}
            composable("home") {}
        }
        redirectDisabledRouteHome(nav)
        assertEquals("home", nav.currentDestination?.route)
        assertFalse(nav.popBackStack())
    }

    @Test fun pendingRedirectAlwaysHasReadableContentAndManualRecovery() {
        var requests = 0
        compose.renderScreen { OperatorDisabledRoute { requests++ } }
        compose.onNodeWithText("Page unavailable").assertIsDisplayed()
        compose.onNodeWithText("Return to Today to continue.").assertIsDisplayed()
        compose.runOnIdle { assertEquals(1, requests) }
        compose.onNodeWithText("Go to Today").performClick()
        compose.runOnIdle { assertEquals(2, requests) }
    }
}
