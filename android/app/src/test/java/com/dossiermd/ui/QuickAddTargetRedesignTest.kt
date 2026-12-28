package com.dossiermd.ui

import androidx.compose.ui.test.*
import androidx.compose.ui.test.junit4.v2.createComposeRule
import com.dossiermd.data.MemberDto
import com.dossiermd.data.UsageOut
import com.dossiermd.ui.theme.ThemeMode
import java.io.File
import org.junit.*
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/** Any double-quoted literal on a line — enough to read the key out of both consumer shapes,
 *  `ConsumeQuickAdd("food")` and `ConsumeQuickAdd(if (isMed) "medication" else "supplement")`. */
private val QUOTED = Regex("\"([^\"]+)\"")

/** Every product source under `ui/`. Gradle runs `:app` unit tests with the working directory
 *  set to the module dir (`android/app`), but the walk is bounded and loud rather than assuming
 *  it — the same guard `TwinLogicTest.repoRoot()` uses. */
private fun uiSources(): List<File> {
    var dir: File? = File(".").absoluteFile
    repeat(8) {
        val here = dir
        val ui = here?.let { File(it, "src/main/java/com/dossiermd/ui") }
        if (ui != null && ui.isDirectory) {
            return ui.walkTopDown().filter { it.isFile && it.extension == "kt" }.toList()
        }
        dir = here?.parentFile
    }
    error(
        "Could not locate src/main/java/com/dossiermd/ui by walking up from " +
            File(".").absolutePath + " - the quick-add consumer scan cannot run",
    )
}

@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
@Config(sdk = [36], application = android.app.Application::class)
class QuickAddTargetRedesignTest {
    @get:Rule val compose = createComposeRule()
    private val people = listOf(MemberDto("mem-1", "Maya Ellison"), MemberDto("mem-2", "Robert Ellison"),
        MemberDto("shared", "Shared relative", linked_unit_name = "Another family"))
    @Test fun selectedPersonControlsLabelAndEveryDirectRoute() {
        val target = quickAddPerson(people, "mem-2", "mem-1", false)!!
        var picked = ""
        var voiceOpened = false
        compose.renderScreen {
            QuickAddSheet(testSession(), {}, { route, _ -> picked = route }, { voiceOpened = true }, target.id, target.display_name)
        }
        compose.onNodeWithText("For Robert Ellison", substring = true).assertExists()
        compose.onNodeWithText("Just say it").assertHasClickAction().performClick()
        Assert.assertTrue(voiceOpened)
        compose.onNodeWithText("Reading").performClick()
        Assert.assertEquals("person/mem-2/reading", picked)
        val routes = quickAddTargets(testSession(), target.id).associate { it.key to it.route }
        Assert.assertEquals("nutrition/mem-2", routes["food"])
        Assert.assertEquals("exercise/mem-2", routes["workout"])
        Assert.assertEquals("sleep/mem-2", routes["sleep"])
    }
    @Test fun sharedPersonFallsBackToEligibleSelfAndLabelMatches() {
        Assert.assertEquals("mem-1", quickAddPerson(people, "shared", "mem-1", false)?.id)
        Assert.assertNull(quickAddPerson(people.filter { it.id == "shared" }, "shared", null, false))
    }
    @Test fun nobodyStandsInWhileTheOwnPersonIsNotKnown() {
        Assert.assertEquals("mem-1", quickAddPerson(people, null, null, false)?.id)
        Assert.assertNull(quickAddPerson(people, null, null, true))
        Assert.assertNull(quickAddPerson(people, "shared", null, true))
        Assert.assertEquals("mem-2", quickAddPerson(people, "mem-2", null, true)?.id)
    }
    @Test fun disabledDomainsAndViewerDoNotOfferWriteTargets() {
        val disabled = testSession().copy(featureFlags = mapOf("nutrition" to false, "exercise" to false,
            "medications" to false, "supplements" to false, "documents" to false,
            "intimacy_log" to false, "sleep" to false, "cycle" to false))
        // Reading and Event carry no flag; Person carries none either, only the solo predicate,
        // and this unit has no usage loaded so it is not solo.
        Assert.assertEquals(
            listOf("measurement", "event", "person"),
            quickAddTargets(disabled, "mem-2").map { it.key },
        )
        Assert.assertTrue(quickAddTargets(testSession(role = "viewer"), "mem-2").isEmpty())
        // A RESOLVED roster with no writable local person (a unit whose people all belong to
        // another account) is offered nothing — there is nowhere safe to write.
        Assert.assertTrue(quickAddTargets(testSession(), null).isEmpty())
    }

    /**
     * A read-only membership must be offered nothing,
     * and it must be the ROLE that decides, not the flags. The failing case was a fixture that
     * left `medications` unlisted under the old absent-means-on resolver. Asked properly here:
     * every domain on, every non-editing role, nothing offered.
     */
    @Test fun aReadOnlyMembershipIsOfferedNoTargetWhateverIsSwitchedOn() {
        Assert.assertTrue(canEdit(testSession()))
        val viewer = testSession(role = "viewer")
        Assert.assertFalse("A viewer must not be able to edit", canEdit(viewer))
        Assert.assertTrue(
            "A viewer was offered ${quickAddTargets(viewer, "mem-2").map { it.label }}",
            quickAddTargets(viewer, "mem-2").isEmpty(),
        )
        // …and with no roster resolved either, where the fallback hands an EDITOR a full sheet:
        // the fallback must not become a way around the role gate.
        Assert.assertTrue(quickAddTargets(viewer, null, rosterResolved = false).isEmpty())
    }

    /**
     * The whole drawn set, in order. Frame 42's seven are Reading, Supplement, Food, Workout,
     * Event, Document, Person; this build adds the regimen pair (Medication to the regimen, Dose
     * for something taken) and keeps Log sleep and Intimacy after the drawn seven.
     */
    @Test fun theSheetOffersTheDrawnSevenPlusTheRegimenPairSleepAndIntimacy() {
        Assert.assertEquals(
            listOf(
                "measurement", "medication", "dose", "supplement", "food", "workout",
                "event", "document", "person", "sleep", "cycle", "intimacy",
            ),
            quickAddTargets(testSession(), "mem-2").map { it.key },
        )
        val byKey = quickAddTargets(testSession(), "mem-2").associateBy { it.key }
        Assert.assertEquals("Medication", byKey.getValue("medication").label)
        Assert.assertEquals("Dose", byKey.getValue("dose").label)
        Assert.assertEquals("Medication or supplement taken", byKey.getValue("dose").note)
        Assert.assertEquals("Person", byKey.getValue("person").label)
        Assert.assertEquals("By relation to someone", byKey.getValue("person").note)
        Assert.assertEquals("family-tree", byKey.getValue("person").route)
        // Supplement was the one member-scoped target still opening the hub's last person.
        Assert.assertEquals("supplements/mem-2", byKey.getValue("supplement").route)
        Assert.assertEquals("medications/mem-2", byKey.getValue("medication").route)
    }

    /**
     * "Dose" follows either regimen flag, and lands on the screen whose domain is actually on —
     * a Dose card that opened Medications' feature-off page would be a dead end dressed as a
     * quick-log.
     */
    @Test fun doseFollowsEitherRegimenFlagAndNeverOpensAFeatureOffPage() {
        fun dose(vararg off: String) = quickAddTargets(
            testSession(featureFlags = TEST_FEATURE_FLAGS + off.associateWith { false }),
            "mem-2",
        ).firstOrNull { it.key == "dose" }
        Assert.assertEquals("medications/mem-2", dose()?.route)
        Assert.assertEquals("medications/mem-2", dose("supplements")?.route)
        Assert.assertEquals("supplements/mem-2", dose("medications")?.route)
        Assert.assertNull(dose("medications", "supplements"))
    }

    /** A one-seat unit has no tree and no People list, so "add a person by relation" is a
     *  destination that is not there. A family keeps it — including one that shrank its plan. */
    @Test fun aSoloUnitIsNotOfferedThePersonTarget() {
        fun keys(usage: UsageOut?) =
            quickAddTargets(testSession(usage = usage), "mem-1").map { it.key }
        Assert.assertFalse(
            keys(UsageOut(members_used = 1, member_seats = 1, users_used = 1, user_seats = 1))
                .contains("person"),
        )
        Assert.assertTrue(
            keys(UsageOut(members_used = 3, member_seats = 6, users_used = 2, user_seats = 4))
                .contains("person"),
        )
        // Downgraded plan, people still present: never hide an existing surface.
        Assert.assertTrue(
            keys(UsageOut(members_used = 4, member_seats = 1, users_used = 1, user_seats = 1))
                .contains("person"),
        )
    }

    /**
     * The sheet used to be EMPTY until a local member resolved — a cold start or an
     * offline vault with no roster opened a titled sheet with nothing in it. It now falls back
     * to the caller's own person, and then to the un-scoped hub route, which every one of those
     * screens can open (they all carry a person switcher).
     *
     * Only while the roster is UNRESOLVED: `disabledDomainsAndViewerDoNotOfferWriteTargets`
     * pins the other case, where the list has arrived and holds nobody writable.
     */
    @Test fun anUnresolvedRosterFallsBackToSelfThenToTheUnScopedRoutes() {
        val viaSelf = quickAddTargets(testSession(), null, rosterResolved = false)
            .associate { it.key to it.route }
        Assert.assertEquals("person/mem-1/reading", viaSelf["measurement"])
        Assert.assertEquals("medications/mem-1", viaSelf["dose"])
        Assert.assertEquals("nutrition/mem-1", viaSelf["food"])

        val unscoped = quickAddTargets(testSession(selfMemberId = null), null, rosterResolved = false)
        Assert.assertTrue(unscoped.isNotEmpty())
        val routes = unscoped.associate { it.key to it.route }
        Assert.assertEquals(Dest.Measurements.route, routes["measurement"])
        Assert.assertEquals(Dest.Medications.route, routes["medication"])
        Assert.assertEquals(Dest.Medications.route, routes["dose"])
        Assert.assertEquals(Dest.Supplements.route, routes["supplement"])
        Assert.assertEquals(Dest.Nutrition.route, routes["food"])
        Assert.assertEquals(Dest.Exercise.route, routes["workout"])
        Assert.assertEquals(Dest.Sleep.route, routes["sleep"])
        // No personal record ⇒ no intimacy log to write into.
        Assert.assertFalse(unscoped.any { it.key == "intimacy" })
        // No route may be left holding the literal "null" a naive interpolation would produce.
        Assert.assertTrue(unscoped.none { it.route.contains("null") })
    }

    /**
     * Cycle day opens the Cycle screen of the person the sheet is FOR — unlike Intimacy, which is
     * always the caller's own — so another adult's day (intimacy included) can be logged from
     * here. It follows the cycle flag and is offered for everyone: the Cycle screen itself has
     * no sex or age gate, and this is only a way in to it.
     */
    @Test fun cycleDayOpensTheSelectedPersonsCycleScreen() {
        val cycle = quickAddTargets(testSession(), "mem-2").single { it.key == "cycle" }
        Assert.assertEquals("Cycle day", cycle.label)
        Assert.assertEquals("cycle/mem-2", cycle.route)
        // A roster that has not arrived falls back to the signed-in person, like every other target.
        Assert.assertEquals(
            "cycle/mem-1",
            quickAddTargets(testSession(), null, rosterResolved = false).single { it.key == "cycle" }.route,
        )
        val cycleOff = testSession().copy(featureFlags = mapOf("cycle" to false))
        Assert.assertTrue(quickAddTargets(cycleOff, "mem-2").none { it.key == "cycle" })
    }

    /**
     * Every intent the sheet or the Search palette can emit must be read by something.
     *
     * A target whose key nobody consumes navigates and then opens nothing — and worse, leaves
     * `PendingAdd.target` set for whatever composes next. That was literally true on this branch
     * for "dose": Search's "Log a dose" set it, no screen read it, and the user landed on a
     * profile with no form. The scan reads the product sources rather than a hand-typed list, so
     * it cannot go stale when a target is added.
     */
    @Test fun everyQuickAddKeyHasAConsumer() {
        val sources = uiSources()
        val consumers = sources.flatMap { file ->
            file.readLines().filter { it.contains("ConsumeQuickAdd(") || it.contains("PendingAdd.target ==") }
        }
        Assert.assertTrue("Found no quick-add consumers at all — the scan is stale", consumers.isNotEmpty())
        val consumed = consumers.flatMap { line -> QUOTED.findAll(line).map { it.groupValues[1] } }.toSet()
        // Everything an editor with every domain on can be shown, plus the un-scoped variants.
        val emitted = (
            quickAddTargets(testSession(), "mem-2") +
                quickAddTargets(testSession(selfMemberId = null), null, rosterResolved = false)
            ).map { it.key }.toSet()
        // Intimacy is the one target QuickAddSheet handles itself (it calls onIntimacy and never
        // sets a pending key), because it is always the caller's OWN log rather than the sheet's
        // selected person. Everything else must be consumed by a screen.
        val needsConsumer = emitted - "intimacy"
        Assert.assertTrue("Sheet emits nothing — the scan is stale", needsConsumer.size >= 9)
        Assert.assertEquals(
            "Quick-add keys with no ConsumeQuickAdd / PendingAdd consumer",
            emptySet<String>(),
            needsConsumer - consumed,
        )
    }

    /** The Search palette's create rows are add-sheet targets looked up by key, not a second
     *  declaration of them — so "Log a dose" cannot drift back to a route with no form on it. */
    @Test fun theSearchPaletteReusesTheSheetsTargets() {
        val source = uiSources().single { it.name == "SearchScreen.kt" }.readText()
        Assert.assertTrue(
            "Search must build its create rows from quickAddTargets",
            source.contains("quickAddTargets(session, personId") && source.contains("SEARCH_ADD_ROWS"),
        )
        val dose = quickAddTargets(testSession(), "mem-1").single { it.key == "dose" }
        Assert.assertEquals("medications/mem-1", dose.route)
    }

    /** The other half: with nothing to offer yet the sheet says so, rather than drawing a
     *  heading over an empty grid. */
    @Test fun anUnresolvedSheetSaysItIsLoadingRatherThanDrawingAnEmptyGrid() {
        compose.renderScreen {
            com.dossiermd.ui.design.AddSheet(
                forPersonName = null,
                targets = emptyList(),
                onVoice = null,
                onTarget = {},
                onDismiss = {},
            )
        }
        compose.onNodeWithText("Loading people…").assertExists()
        compose.onNodeWithText("The form opens ready to fill").assertExists()
    }

    /** Medications and supplements are separate flags everywhere else; the sheet's two regimen
     *  targets follow their own, so hiding one never hides the other. */
    @Test fun eachRegimenTargetFollowsItsOwnFlag() {
        fun keys(vararg off: String) = quickAddTargets(
            testSession(featureFlags = TEST_FEATURE_FLAGS + off.associateWith { false }),
            "mem-2",
        ).map { it.key }
        Assert.assertTrue(keys().containsAll(listOf("medication", "supplement")))
        Assert.assertEquals(
            listOf("supplement"),
            keys("medications").filter { it == "medication" || it == "supplement" },
        )
        Assert.assertEquals(
            listOf("medication"),
            keys("supplements").filter { it == "medication" || it == "supplement" },
        )
        Assert.assertTrue(
            quickAddTargets(
                testSession(role = "viewer"),
                "mem-2",
            ).none { it.key == "medication" },
        )
    }

    /**
     * The regimen targets route to their own screens, **scoped to the person the sheet is for**,
     * which is what removes the second "who is this for?" step.
     *
     * These used to be the bare hub routes, so a sheet reading "For Robert" opened Medications on
     * whichever person that screen happened to be showing last (the same nit
     * the Supplement target had).
     */
    @Test fun regimenTargetsRouteToTheirOwnScreensScopedToTheSheetsPerson() {
        val routes = quickAddTargets(testSession(), "mem-2").associate { it.key to it.route }
        Assert.assertEquals("${Dest.Medications.route}/mem-2", routes["medication"])
        Assert.assertEquals("${Dest.Supplements.route}/mem-2", routes["supplement"])
    }
    @Test fun unavailableVoiceDoesNotPresentAnInertAction() {
        compose.renderScreen {
            QuickAddSheet(testSession(), {}, { _, _ -> }, null, "mem-2", "Robert Ellison")
        }
        compose.onNodeWithText("Just say it").assertDoesNotExist()
        compose.onNodeWithText("Reading").assertExists()
    }
    @Test fun enlargedQuickAddKeepsSelectedPersonAndActions() {
        compose.renderScreen(fontScale = 2f) {
            QuickAddSheet(testSession(), {}, { _, _ -> }, {}, "mem-2", "Robert Ellison")
        }
        compose.captureDialog("quick-add-selected-large")
        // Eleven targets at a 2× font run past the fold — which is what the sheet's own scroll is
        // for. Capture first, then prove the last two are reachable rather than cut off: a target
        // a finger cannot get to is the same defect as a target that was never offered.
        compose.onNodeWithText("Person", substring = false).performScrollTo().assertIsDisplayed()
        compose.onNodeWithText("Log sleep", substring = false).performScrollTo().assertIsDisplayed()
    }
    @Test fun darkQuickAddUsesAvailableTargets() {
        compose.renderScreen(theme = ThemeMode.DARK) {
            QuickAddSheet(testSession(), {}, { _, _ -> }, {}, "mem-2", "Robert Ellison")
        }
        compose.captureDialog("quick-add-selected-dark")
    }
}
