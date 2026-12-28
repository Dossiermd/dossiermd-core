package com.dossiermd.ui

import androidx.compose.ui.test.assertIsDisplayed
import androidx.compose.ui.test.assertIsEnabled
import androidx.compose.ui.test.assertIsNotEnabled
import androidx.compose.ui.test.junit4.v2.createComposeRule
import androidx.compose.ui.test.onNodeWithContentDescription
import androidx.compose.ui.test.onNodeWithText
import com.dossiermd.data.MemberDto
import com.dossiermd.data.offline.OfflineVault
import com.dossiermd.data.offline.VaultDatasets
import com.google.gson.Gson
import java.time.LocalDate
import javax.crypto.spec.SecretKeySpec
import org.junit.After
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * The Emergency (ICE) card's "Share as text" control, driven through the real screen.
 *
 * The emergency card's headline safety claim rests on one expression -- `enabled = card.shareable` --
 * and an `enabled` flag is exactly the kind of line a unit test over the pure functions cannot
 * see. `EmergencyCardTest` pins what the payload SAYS; this pins whether a human can get at it.
 *
 * The condition is deliberately "any section landed", not "all of them":
 *   - nothing landed   -> withheld. That document is only "could not be read" lines and a
 *                         caveat, handed over with no way to tell it apart from a real card.
 *   - something landed -> offered. The payload names the sections that did not, in place, so a
 *                         partial card informs rather than misleads -- and withholding it would
 *                         mean refusing to hand over a verified adrenaline auto-injector because
 *                         an unrelated read timed out.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class EmergencyShareControlTest {
    @get:Rule val compose = createComposeRule()
    @get:Rule val tmp = TemporaryFolder()

    private lateinit var api: FakeApi
    private val gson = Gson()
    private val base = "families/$FAMILY_ID"
    private val today = LocalDate.of(2026, 9, 7)
    private val member = MemberDto("mem-1", "Leo Whitaker", is_self = true, birth_date = "2018-04-02")

    private val peanuts =
        """[{"id":"rec-1","member_id":"mem-1","record_type":"allergy","title":"Peanuts",""" +
            """"body":"Carries adrenaline auto-injector."}]"""
    // `nutrients` and `reminder_times` are spelled out because Gson ignores Kotlin's defaults and
    // writes null into their non-null fields when the JSON omits them. The real server always
    // sends both; a fixture that does not hands the NutrientsCard's evidence reducer
    // (`nutrientIntake`, over the card's OWN unfiltered `supplements` read) a null map.
    private val salbutamol =
        """[{"id":"sup-1","member_id":"mem-1","kind":"medication","name":"Salbutamol",""" +
            """"active":true,"frequency":"as_needed","nutrients":{},"reminder_times":[]}]"""

    private val aunt =
        """[{"id":"cp-1","member_id":"mem-1","name":"Rosa Whitaker","phone":"555-0123","contact_relationship":"Aunt",""" +
            """"roles":["care_provider","emergency_contact"],"record_ids":[]},""" +
            """{"id":"cp-2","member_id":"mem-1","name":"Dr Marsh","phone":"555-0199","roles":["care_provider"],"record_ids":[]}]"""

    @Before fun setup() {
        ActivePerson.memberId = null
        OfflineState.markOnline()
        api = FakeApi().withEmptyAssessments()
        api.on("$base/members", gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", gson.toJson(member))
        api.on("$base/usage", "{}")
        api.on("$base/care-providers", aunt)
    }

    @After fun teardown() {
        api.stop()
        ActivePerson.memberId = null
        OfflineState.markOnline()
    }

    /** Open the person's Profile tab, where the ICE card lives. */
    private fun openProfile(session: com.dossiermd.data.Session = testSession(), model: MainViewModel? = null, landmark: String = "No assessments yet") {
        val vm = model ?: testViewModel(api.repository())
        compose.renderScreen(heightDp = 892) {
            PersonScreen(vm, session, "mem-1", {}, today = today)
        }
        // The tab row is drawn once the person has loaded: wait for it, and for the reads that
        // re-lay out the header, before tapping.
        compose.awaitText("Profile")
        compose.settleFakeApi()
        compose.onNodeWithText("Profile").performClick()
        compose.awaitText(landmark)
    }

    @Test fun `share is withheld while nothing behind the card has landed`() {
        api.on("$base/records", "{}", 503)
        api.on("$base/supplements", "{}", 503)
        api.on("$base/care-providers", "{}", 503)
        openProfile()

        compose.awaitText("this person's medications")
        compose.onNodeWithText("Share as text").performScrollTo().assertIsNotEnabled()
        // ...and the failure is SAID, per section, rather than rendered as an absence.
        compose.onNodeWithText("this person's allergies", substring = true).assertExists()
        compose.onNodeWithText("None recorded in DossierMD").assertDoesNotExist()
    }

    @Test fun `share is offered as soon as one section has landed`() {
        api.on("$base/records", peanuts)
        api.on("$base/supplements", "{}", 503)
        openProfile()

        compose.awaitText("Carries adrenaline auto-injector.")
        // The verified allergy is on screen even though medications failed -- that is the ruling.
        compose.onNodeWithText("this person's medications", substring = true).assertExists()
        compose.onNodeWithText("Share as text").performScrollTo().assertIsEnabled()
    }

    @Test fun `share is offered when every section has landed`() {
        api.on("$base/records", peanuts)
        api.on("$base/supplements", salbutamol)
        openProfile()

        compose.awaitText("Salbutamol")
        compose.onNodeWithText("Share as text").performScrollTo().assertIsEnabled()
    }

    @Test fun `an emergency contact shows with a link that dials it, and a doctor does not`() {
        api.on("$base/records", peanuts)
        api.on("$base/supplements", salbutamol)
        openProfile()

        compose.awaitText("Rosa Whitaker (Aunt)")
        compose.onNodeWithContentDescription("Call Rosa Whitaker, 555-0123").assertExists()
        compose.onNodeWithText("Dr Marsh", substring = true).assertDoesNotExist()
    }

    @Test fun `an unchecked care team setting is said, and never reads as no contacts section`() {
        api.on("$base/records", peanuts)
        api.on("$base/supplements", salbutamol)
        openProfile(testSession(featureFlags = emptyMap(), flagResolution = com.dossiermd.data.FlagResolution.ERROR))

        compose.awaitText("this person's emergency contacts")
        compose.onNodeWithText("No emergency contact recorded").assertDoesNotExist()
    }

    @Test fun `a section that failed recovers on its own retry`() {
        api.on("$base/records", peanuts)
        api.on("$base/supplements", "{}", 503)
        openProfile()

        compose.awaitText("Carries adrenaline auto-injector.")
        // `on` and not `onQuery`: the status code is keyed on the PATH, so a query route added
        // over a 503'd path still answers 503.
        api.on("$base/supplements", salbutamol)
        // The allergy text lands with the records read; the medications section's retry lands with
        // ITS failure, which can be later. Clicking before it exists found no node.
        compose.awaitText("Try again")
        compose.onNodeWithText("Try again").performScrollTo().performClick()
        compose.awaitText("Salbutamol")
    }

    @Test fun `a profile read from the saved roster is marked as a saved copy`() {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32), "AES") }
        val vm = testViewModel(api.repository(vault))
        // A start with no sign-in clears the vault: let it finish before saving the roster.
        compose.waitForSessionCondition(20_000) { vm.auth is AuthState.LoggedOut }
        vault.setActiveScope("u", FAMILY_ID)
        vault.write("u", FAMILY_ID, VaultDatasets.MEMBERS, gson.toJson(listOf(member)))
        api.on("$base/members/mem-1", "{}", 503)
        openProfile(model = vm, landmark = "Saved copy")

        compose.onNodeWithText("Saved copy", substring = true).performScrollTo().assertIsDisplayed()
    }

    @Test fun `without a connection the card shows the saved emergency contacts`() {
        val (vault, vm) = savedVault()
        vault.write("user-1", FAMILY_ID, VaultDatasets.RECORDS, """{"complete":true,"rows":$peanuts}""")
        vault.write("user-1", FAMILY_ID, VaultDatasets.SUPPLEMENTS, salbutamol)
        vault.write("user-1", FAMILY_ID, VaultDatasets.CARE_PROVIDERS, aunt)
        for (path in listOf("members", "members/mem-1", "records", "supplements", "care-providers")) api.on("$base/$path", "{}", 503)
        openProfile(model = vm, landmark = "Rosa Whitaker (Aunt)")

        compose.onNodeWithContentDescription("Call Rosa Whitaker, 555-0123").assertExists()
        compose.onNodeWithText("Dr Marsh", substring = true).assertDoesNotExist()
        compose.onNodeWithText("Carries adrenaline auto-injector.", substring = true).assertExists()
    }

    // TWIN: iOS HubPresentationTests.testAPersonDossierMDRefusesIsReplacedByNotFound.
    @Test fun `a person DossierMD says is gone is not shown from the saved copy`() {
        val (_, vm) = savedVault()
        api.on("$base/members/mem-1", """{"detail":"Member not found"}""", 404)
        var people = 0
        compose.renderScreen(heightDp = 892) { PersonScreen(vm, testSession(), "mem-1", {}, today = today, onBackToPeople = { people++ }) }

        compose.awaitText("Person not found")
        compose.onNodeWithText("They may have been removed, or belong to another family.").assertIsDisplayed()
        compose.onNodeWithText("Leo Whitaker").assertDoesNotExist()
        // The connection drops: DossierMD's answer still stands.
        api.on("$base/members/mem-1", "{}", 503)
        compose.runOnIdle { OfflineState.markOffline(1L) }
        compose.settleFakeApi()
        compose.onNodeWithText("Leo Whitaker").assertDoesNotExist()
        compose.onNodeWithText("Back to people").performClick()
        compose.runOnIdle { org.junit.Assert.assertEquals(1, people) }
    }

    /** The vault of a signed-in user, holding the roster. */
    private fun savedVault(): Pair<OfflineVault, MainViewModel> {
        val vault = OfflineVault(tmp.root) { SecretKeySpec(ByteArray(32), "AES") }
        val vm = testViewModel(api.repository(vault))
        // A start with no sign-in clears the vault: let it finish before saving anything.
        compose.waitForSessionCondition(20_000) { vm.auth is AuthState.LoggedOut }
        vault.setActiveScope("user-1", FAMILY_ID)
        vault.write("user-1", FAMILY_ID, VaultDatasets.MEMBERS, gson.toJson(listOf(member)))
        return vault to vm
    }
}
