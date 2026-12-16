package com.dossiermd.ui

import org.junit.Assert.*
import androidx.navigation.NavHostController
import androidx.navigation.compose.ComposeNavigator
import androidx.navigation.compose.composable
import androidx.navigation.createGraph
import kotlinx.coroutines.launch
import kotlinx.coroutines.test.runTest
import kotlinx.coroutines.test.runCurrent
import org.robolectric.RuntimeEnvironment
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class DebugRouteEntryTest {
    private val routes = setOf("home", "exercise/cardio", "person/{memberId}", "document/{documentId}",
        "sleep?log={log}", "assistant?member={member}&ask={ask}", "measurements/{memberId}?metric={metric}")

    @Test fun registeredStaticConcreteAndOptionalQueryTargetsAreAccepted() {
        for (route in listOf("home", "exercise/cardio", "person/member-123", "document/doc-1", "sleep",
            "sleep?log=true", "assistant?member=member-123&ask=Labs%20%26%20sleep", "measurements/member-123?metric=blood_pressure")) {
            assertTrue(route, validDebugRoute(route, routes))
        }
    }
    @Test fun malformedUnregisteredAndUnexpectedQueryTargetsAreRejected() {
        for (route in listOf("", "/home", "home/", "home//x", "unknown", "exercise/sport", "person/{memberId}",
            "person/../home", "person/%2e%2e", "https://example.com/home", "home#fragment", "home?", "home?log=true",
            "sleep?unknown=true", "sleep?log=true&log=false", "sleep?log=%0A", "sleep?log=%ZZ", "sleep?log=true?other=x", "home\n", " home")) {
            assertFalse(route, validDebugRoute(route, routes))
        }
    }
    @Test fun consumeIsOneShotAndOnlyUsesActuallyRegisteredTemplates() {
        DebugRouteEntry.register("test-debug-static")
        DebugRouteEntry.receive("test-debug-static")
        assertEquals("test-debug-static", DebugRouteEntry.consume())
        assertNull(DebugRouteEntry.pendingRoute)
        assertNull(DebugRouteEntry.consume())
        DebugRouteEntry.receive("test-debug-unregistered")
        assertNull(DebugRouteEntry.consume())
        assertNull(DebugRouteEntry.pendingRoute)
    }
    @Test fun activeAliasResolvesWholePathSegmentsAndQueryValuesBeforeValidation() {
        assertEquals("person/member-123", resolveDebugRoute("person/_active", "member-123", routes))
        assertEquals("measurements/member-123?metric=blood_pressure",
            resolveDebugRoute("measurements/_active?metric=blood_pressure", "member-123", routes))
        assertEquals("assistant?member=member-123&ask=health%20summary",
            resolveDebugRoute("assistant?member=_active&ask=health%20summary", "member-123", routes))
        assertEquals("assistant?ask=keep_active_text",
            resolveDebugRoute("assistant?ask=keep_active_text", null, routes))
        assertNull(resolveDebugRoute("unregistered/_active", "member-123", routes))
    }

    @Test fun activeAliasRejectsMissingOrInvalidMemberWithoutBlockingStaticRoutes() {
        for (member in listOf(null, "", "bad/member", "_active")) {
            assertNull(resolveDebugRoute("person/_active", member, routes))
            assertNull(resolveDebugRoute("assistant?member=_active", member, routes))
        }
        assertEquals("home", resolveDebugRoute("home", null, routes))
        DebugRouteEntry.register("person/{memberId}")
        DebugRouteEntry.receive("person/_active")
        assertNull(DebugRouteEntry.consume())
        assertNull(DebugRouteEntry.pendingRoute)
        DebugRouteEntry.receive("person/_active")
        assertEquals("person/member-123", DebugRouteEntry.consume("member-123"))
        assertNull(DebugRouteEntry.consume("member-123"))
    }

    @OptIn(kotlinx.coroutines.ExperimentalCoroutinesApi::class)
    @Test fun coldStartDeliveryWaitsForRealGraphBeforeConsumingRoute() = runTest {
        val controller = NavHostController(RuntimeEnvironment.getApplication())
        controller.navigatorProvider.addNavigator(ComposeNavigator())
        controller.setViewModelStore(androidx.lifecycle.ViewModelStore())
        val owner = object : androidx.lifecycle.LifecycleOwner {
            override val lifecycle = androidx.lifecycle.LifecycleRegistry(this)
        }
        owner.lifecycle.currentState = androidx.lifecycle.Lifecycle.State.RESUMED
        controller.setLifecycleOwner(owner)
        DebugRouteEntry.register("home")
        DebugRouteEntry.register("search")
        DebugRouteEntry.receive("search")
        val delivery = launch { DebugRouteEntry.deliver(controller) }
        runCurrent()
        assertNull(controller.currentBackStackEntry)
        assertEquals("search", DebugRouteEntry.pendingRoute)
        assertFalse(delivery.isCompleted)
        controller.graph = controller.createGraph(startDestination = "home") {
            composable("home") {}
            composable("search") {}
        }
        runCurrent()
        assertEquals("search", controller.currentDestination?.route)
        assertNull(DebugRouteEntry.pendingRoute)
        assertTrue(delivery.isCompleted)
        DebugRouteEntry.receive("not-a-registered-route")
        DebugRouteEntry.deliver(controller)
        assertEquals("search", controller.currentDestination?.route)
        assertNull(DebugRouteEntry.pendingRoute)
        DebugRouteEntry.receive("home")
        DebugRouteEntry.deliver(controller)
        assertEquals("home", controller.currentDestination?.route)
    }

}
