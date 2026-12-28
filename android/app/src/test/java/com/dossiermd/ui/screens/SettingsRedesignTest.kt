package com.dossiermd.ui.screens

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.ui.performClick
import com.dossiermd.ui.performScrollTo
import com.dossiermd.data.ApiEnv
import com.dossiermd.data.ApiEnvironment
import com.dossiermd.ui.*
import com.dossiermd.ui.theme.ThemeMode
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class SettingsRedesignTest {
    @get:Rule val sessionHarnessCleanup = SessionHarnessCleanupRule()
    @get:Rule val compose = createComposeRule()
    private lateinit var api: FakeApi
    private lateinit var previousEnvironment: ApiEnv
    @Before fun setup() {
        previousEnvironment = ApiEnvironment.current
        // Production rendering shows the configured host; keep screenshot data independent of
        // each developer's BuildConfig DEV URL. All actual requests still use FakeApi.
        ApiEnvironment.set(ApiEnv.PROD_EU)
        api = FakeApi().on("families/$FAMILY_ID/usage", """{"members_used":4,"users_used":2,"nutrition_units":"metric","preferred_taxonomy":"none","storage_used_bytes":0}""")
            .on("me", com.google.gson.Gson().toJson(testSession().me))
            .onQuery("feature-flags", mapOf("family_id" to FAMILY_ID), com.google.gson.Gson().toJson(testSession().featureFlags))
            .on("auth/close-account/preview", """{"erase":[],"shared":[]}""")
    }
    @After fun teardown() {
        try { api.stop() } finally { ApiEnvironment.set(previousEnvironment) }
    }

    private fun vm(populated: Boolean = true, session: com.dossiermd.data.Session = testSession()): MainViewModel {
        val repo = api.repository()
        if (populated) org.robolectric.util.ReflectionHelpers.setField(repo.health, "lastSources",
            setOf("com.sec.android.app.shealth", "com.fitbit.FitbitMobile"))
        return compose.loggedInTestViewModel(repo, session)
    }

    @Test fun lightAccountSummaryAndProfileSave() {
        val vm = vm()
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.onNodeWithText("Ellison household · ${java.net.URI(ApiEnv.PROD_EU.baseUrl).host}").assertIsDisplayed()
        compose.onNodeWithText("Your data").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").assertIsDisplayed()
        compose.capture("settings-redesign")
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Robert Updated")
        api.onMethod("me", "PATCH", com.google.gson.Gson().toJson(testSession().me.copy(display_name = "Robert Updated")), 200)
        compose.onNodeWithText("Save profile").performScrollTo().performClick()
        compose.awaitText("Saved")
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.onNodeWithText("Advanced").performScrollTo().assertIsDisplayed()
    }

    @Test fun darkAppearanceUsesRealPreferenceAndEmptyHealthState() {
        val vm = vm(populated = false)
        compose.renderScreen(theme = ThemeMode.DARK) { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.openSettingsSection("data")
        compose.shows("No apps in this phone's last sync")
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.capture("settings-redesign-dark")
        compose.openSettingsSection("appearance")
        compose.onNodeWithText("Dark").assertIsDisplayed().performClick()
        compose.awaitText("Saved on this device")
        compose.runOnIdle { Assert.assertEquals(ThemeMode.DARK, vm.themeMode) }
        compose.onNodeWithText("High contrast").performScrollTo().assertExists()
        compose.shows("High contrast")
    }

    @Test fun largeTextAdvancedPreservesExternalDestinationsAndPinnedSignout() {
        val vm = vm()
        var data = 0; var imports = 0; var security = 0; var keys = 0
        compose.renderScreen(fontScale = 2f) {
            SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session, onOpenData = { data++ }, onOpenImport = { imports++ },
                onOpenSecurity = { security++ }, onOpenApiKeys = { keys++ })
        }
        compose.awaitText("Profile")
        compose.capture("settings-redesign-large-text")
        compose.openSettingsSection("data")
        compose.onNodeWithText("Download and back up your data").performScrollTo().performClick()
        compose.onNodeWithText("Import data").performScrollTo().performClick()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.openSettingsSection("security")
        compose.onNodeWithText("Open security settings").performScrollTo().performClick()
        compose.onNodeWithText("Close account").performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Sign out").performScrollTo().assertIsDisplayed()
        compose.onNodeWithContentDescription("Back to settings").performScrollTo().performClick()
        compose.openSettingsSection("advanced")
        compose.onNodeWithText("API keys").performScrollTo().performClick()
        Assert.assertEquals(listOf(1, 1, 1, 1), listOf(data, imports, security, keys))
    }

    @Test fun viewerCanReadButCannotChangeFamilyNutritionUnits() {
        val vm = vm(session = testSession(role = "viewer"))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.awaitText("Profile")
        compose.openSettingsSection("formats")
        compose.awaitText("Imperial (oz / fl oz)")
        compose.onNodeWithText("Imperial (oz / fl oz)").performScrollTo().assertIsNotEnabled()
        compose.onNodeWithText("Metric").assertIsEnabled()
        Assert.assertFalse(api.requests.any { it.startsWith("PATCH families/") })
    }
    @Test fun sectionsAt390() {
        val vm = vm()
        compose.renderScreen(widthDp = 390) { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.onNodeWithText("Profile").assertExists()
        compose.capture("settings-sections-390")
    }
    @Test fun explicitUnsavedProfile() {
        val vm = vm()
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("profile")
        compose.onNodeWithText("Display name").performTextReplacement("Robert draft")
        compose.shows("Unsaved changes")
        compose.capture("settings-profile-unsaved")
    }
    @Test fun featuresKeepTheSavingReceipt() {
        api.onMethod("me", "PATCH", "{}", bodyDelayMs = 5_000)
        val vm = vm()
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("features")
        compose.onNodeWithContentDescription("Journal").performScrollTo().performClick()
        compose.awaitText("Saving…")
        compose.shows("Saving…")
        compose.capture("settings-features-saving")
    }
    @Test fun featuresRetainRetryInLargeDarkText() {
        api.onMethod("me", "PATCH", "{}", 503)
        val vm = vm()
        compose.renderScreen(theme = ThemeMode.DARK, fontScale = 2f) {
            SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session)
        }
        compose.openSettingsSection("features")
        compose.onNodeWithContentDescription("Journal").performScrollTo().performClick()
        compose.waitForSessionCondition(20_000) { api.requests.any { it == "PATCH me" } }
        compose.awaitText("Couldn't save. Try again.")
        compose.shows("Couldn't save. Try again.")
        compose.onNodeWithContentDescription("Journal").assertIsOn()
        compose.onNodeWithContentDescription("Retry Journal: Off").performScrollTo().assertIsDisplayed()
        compose.capture("settings-features-failed-large-dark")
        api.onMethod("me", "PATCH", com.google.gson.Gson().toJson(testSession().me.copy(hidden_features = listOf("journal"))), 200)
        compose.onNodeWithContentDescription("Retry Journal: Off").performClick()
        compose.awaitText("Saved")
        compose.onNodeWithContentDescription("Journal").assertIsOff()
        Assert.assertEquals(2, api.requests.count { it == "PATCH me" })
    }
    @Test fun advancedLargeHighContrast() {
        val vm = vm()
        compose.renderScreen(fontScale = 2f, highContrast = true) {
            SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session)
        }
        compose.openSettingsSection("advanced")
        compose.awaitText("SNOMED CT")
        compose.capture("settings-advanced-large-high-contrast")
    }
    @Test fun soloFamilyAccess() {
        val usage = com.dossiermd.data.UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1)
        api.on("families/$FAMILY_ID/usage", com.google.gson.Gson().toJson(usage))
        val vm = vm(session = testSession(usage = usage))
        compose.renderScreen { SettingsScreen(vm, (vm.auth as AuthState.LoggedIn).session) }
        compose.openSettingsSection("family")
        compose.awaitText("You have no shared families to leave.")
        compose.awaitNoLoader()
        compose.shows("Sharing & access")
        compose.onNodeWithText("People with sign-in access").assertDoesNotExist()
        compose.capture("settings-family-access-solo")
    }

}
