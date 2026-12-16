package com.dossiermd.ui

import android.content.res.Configuration
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.size
import androidx.compose.material3.Button
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalConfiguration
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.test.junit4.createComposeRule
import androidx.compose.ui.test.onAllNodesWithText
import androidx.compose.ui.test.onRoot
import androidx.compose.ui.unit.Density
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.design.DossierBottomBar
import com.dossiermd.ui.design.DossierNavRail
import com.dossiermd.ui.design.HouseholdRail
import com.dossiermd.ui.design.RailPerson
import com.dossiermd.ui.design.RecordListBody
import com.dossiermd.ui.design.RecordRow
import com.dossiermd.ui.design.RecordSection
import com.dossiermd.ui.design.RowTrail
import com.dossiermd.ui.design.ScreenHeader
import com.dossiermd.ui.design.StatusTag
import com.dossiermd.ui.theme.DossierMDTheme
import com.dossiermd.ui.theme.ThemeMode
import com.dossiermd.ui.theme.Tone
import com.github.takahirom.roborazzi.RoborazziOptions
import com.github.takahirom.roborazzi.captureRoboImage
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config
import org.robolectric.annotation.GraphicsMode

/**
 * What the redesigned screens actually look like.
 *
 * Every other test in this module asserts DATA — that a dose is due, that a score is 72. None of it
 * would catch a status tag whose tone text dropped below AA, a header whose eyebrow and title lost
 * their measured gap, a bar that wrapped onto two lines at a 2.0x font scale, or a tinted card that
 * went unreadable in dark mode. Those are the failures a redesign actually suffers, and they are
 * invisible to any assertion that is not an image.
 *
 * **The suite is drawn against the archetypes, not against all eighty-four screens** — the same
 * principle the design's own `states`, `adaptive` and `themes` files use. A list behaves the same
 * whether it holds allergies or API keys, so it is captured once and the eighty-four screens
 * inherit the guarantee by composing the same pieces.
 *
 * Goldens are checked in under `src/test/snapshots` and re-recorded with
 * `./gradlew :app:recordRoborazziDebug`; CI gates them with `verifyRoborazziDebug`. A plain
 * `testDebugUnitTest` makes every capture a no-op by design, so each test also asserts on the
 * semantics tree — a golden that merely matches a previously-blank golden proves nothing, and
 * these still have to pass as ordinary tests.
 */
@RunWith(RobolectricTestRunner::class)
@GraphicsMode(GraphicsMode.Mode.NATIVE)
// A plain Application: these captures render design components in isolation, and
// DossierMDApp.onCreate() builds the whole DI graph + WorkManager reminders, which
// Robolectric has no initialised WorkManager for.
@Config(sdk = [36], application = android.app.Application::class)
class RedesignScreenshotTest {

    @get:Rule
    val compose = createComposeRule()

    private companion object {
        /** Anti-aliasing and font hinting differ enough between machines to need a tolerance. */
        val OPTIONS = RoborazziOptions(
            compareOptions = RoborazziOptions.CompareOptions(changeThreshold = 0.01f),
        )

        /** The drawings' frame: a 412x892 phone with an 812dp content region. */
        const val PHONE_W = 412
        const val PHONE_H = 812

        /** Above 600dp the bar becomes a rail; above 840dp a list destination splits in two. */
        const val TABLET_W = 1024
        const val TABLET_H = 688
    }

    /**
     * Render [content] in a fixed frame under a named theme, width and font scale, then capture it.
     *
     * The width and font scale are provided rather than set as Robolectric qualifiers because the
     * shell reads them from `LocalConfiguration` and `LocalDensity` — overriding those is what
     * makes an adaptive or 2.0x capture deterministic rather than dependent on the emulated device.
     */
    private fun capture(
        name: String,
        theme: ThemeMode = ThemeMode.LIGHT,
        highContrast: Boolean = false,
        widthDp: Int = PHONE_W,
        heightDp: Int = PHONE_H,
        fontScale: Float = 1f,
        content: @Composable () -> Unit,
    ) {
        compose.setContent {
            val base = LocalConfiguration.current
            val config = Configuration(base).apply {
                screenWidthDp = widthDp
                screenHeightDp = heightDp
            }
            val density = LocalDensity.current
            CompositionLocalProvider(
                LocalConfiguration provides config,
                LocalDensity provides Density(density.density, fontScale),
            ) {
                DossierMDTheme(mode = theme, highContrast = highContrast) {
                    Box(
                        Modifier
                            .size(widthDp.dp, heightDp.dp)
                            .background(MaterialTheme.colorScheme.background),
                    ) { content() }
                }
            }
        }
        compose.onRoot().captureRoboImage("src/test/snapshots/$name.png", OPTIONS)
    }

    /**
     * A capture is a no-op under a plain `testDebugUnitTest`, so every test also asserts that the
     * string it is depicting is actually in the tree. Without this the suite would pass green on a
     * screen that rendered nothing at all, and only fail once someone re-recorded the goldens.
     */
    private fun matches(text: String) =
        compose.onAllNodesWithText(text, substring = true).fetchSemanticsNodes().size

    // Presence, not uniqueness. The drawings deliberately repeat a word inside one block —
    // "Sleep" is the eyebrow AND the selected sub-tab, "Queued" is the row tag AND the banner —
    // so onNodeWithText's implicit "exactly one" is the wrong assertion for what this checks.
    private fun shows(text: String) {
        assertTrue("expected \"$text\" in the tree", matches(text) > 0)
    }

    private fun doesNotShow(text: String) {
        assertTrue("expected no \"$text\" in the tree", matches(text) == 0)
    }

    // ---------------------------------------------------------------------------------------
    // The header block
    // ---------------------------------------------------------------------------------------

    /**
     * The band every screen starts with. It is captured on its own because the measured gaps —
     * 5dp eyebrow to title, 4dp title to intro — are the thing being asserted, and they are
     * invisible once a screenful of cards sits under them.
     */
    @Test
    fun `header block`() {
        capture("header-block") { Fixtures.Header() }
        shows("Immunisations")
        shows("MORE · RECORDS")
    }

    @Test
    fun `header block with a sub-tab row and a person chip`() {
        capture("header-block-hub") { Fixtures.HubHeader() }
        shows("Sleep")
        shows("Nutrition")
    }

    // ---------------------------------------------------------------------------------------
    // The list archetype — sixteen screens, one component
    // ---------------------------------------------------------------------------------------

    @Test
    fun `record list`() {
        capture("record-list") { Fixtures.RecordList() }
        shows("Tetanus booster — Robert")
        shows("Overdue")
    }

    @Test
    fun `record list in dark`() {
        capture("record-list-dark", theme = ThemeMode.DARK) { Fixtures.RecordList() }
        shows("Overdue")
    }

    /**
     * High contrast is where tone-coded rows fail first: it widens the gap between surfaces and
     * pushes the tone fills around, while the tones themselves do not move. This is the capture
     * that catches a tag that stopped being legible without anyone changing the tag.
     */
    @Test
    fun `record list in high contrast`() {
        capture("record-list-high-contrast", highContrast = true) { Fixtures.RecordList() }
        shows("Overdue")
    }

    /**
     * The severe-allergy card is the only tinted section in the set, and it carries the whole
     * tinted-fill rule: the fill comes from the tone token and the text from foreground, including
     * the subtitles, which drop below AA if they stay muted.
     */
    @Test
    fun `record list with a tinted section`() {
        capture("record-list-tinted") { Fixtures.TintedRecordList() }
        shows("Peanuts — Theo")
        shows("Severe")
    }

    // ---------------------------------------------------------------------------------------
    // The status tag
    // ---------------------------------------------------------------------------------------

    /**
     * Every tone at once, so a change to one is visible against the others. Sage means in range,
     * ochre due, clay overdue; steel and plum are categorical and carry no severity.
     */
    @Test
    fun `status tags across every tone`() {
        capture("status-tags", heightDp = 200) { Fixtures.StatusTags() }
        shows("In range")
        shows("Overdue")
    }

    @Test
    fun `status tags in dark`() {
        capture("status-tags-dark", theme = ThemeMode.DARK, heightDp = 200) { Fixtures.StatusTags() }
        shows("In range")
    }

    @Test
    fun `status tags in high contrast`() {
        capture("status-tags-high-contrast", highContrast = true, heightDp = 200) {
            Fixtures.StatusTags()
        }
        shows("In range")
    }

    // ---------------------------------------------------------------------------------------
    // The bar, the rail, and what the font scale does to them
    // ---------------------------------------------------------------------------------------

    @Test
    fun `five tab bar`() {
        capture("tab-bar", heightDp = 120) { Fixtures.Bar() }
        shows("Track")
        shows("Records")
        shows("More")
    }

    /**
     * Past 1.6x the bar drops its labels for icons at a 56dp target. Five words at 2.0x wrap onto
     * two lines and take a third of the bar's height with them.
     */
    @Test
    fun `five tab bar drops its labels past a 1_6x font scale`() {
        capture("tab-bar-2x", heightDp = 140, fontScale = 2f) { Fixtures.Bar() }
        // The labels are gone from the tree, not merely from the pixels — they became content
        // descriptions on the icons instead, which is what keeps the bar usable with TalkBack.
        doesNotShow("Track")
    }

    /**
     * A read-only viewer gets no add action. The slot stays empty rather than the four tabs
     * redistributing, so a permission change never moves a tab under the thumb.
     */
    @Test
    fun `five tab bar without the add action`() {
        capture("tab-bar-view-only", heightDp = 120) { Fixtures.Bar(canAdd = false) }
        shows("Today")
    }

    @Test
    fun `nav rail`() {
        capture("nav-rail", widthDp = 120, heightDp = 480) { Fixtures.Rail() }
        shows("Track")
    }

    // ---------------------------------------------------------------------------------------
    // The household rail
    // ---------------------------------------------------------------------------------------

    @Test
    fun `household rail`() {
        capture("household-rail", heightDp = 120) { Fixtures.Household() }
        shows("Maya")
        shows("Robert")
    }

    /**
     * A household can hold more people than a rail. Beyond four it scrolls at a fixed item width
     * rather than shrinking every avatar to nothing.
     */
    @Test
    fun `household rail with more people than fit`() {
        capture("household-rail-overflow", heightDp = 120) { Fixtures.Household(many = true) }
        shows("Maya")
    }

    // ---------------------------------------------------------------------------------------
    // States — drawn once per archetype, not once per screen
    // ---------------------------------------------------------------------------------------

    @Test
    fun `empty state`() {
        capture("state-empty") { Fixtures.Empty() }
        shows("No readings yet")
        shows("Log a reading")
    }

    /**
     * An error says what failed, whether the data is safe, and what the one action is. The status
     * code is present but demoted — a support conversation has it without the user reading it.
     */
    @Test
    fun `error state`() {
        capture("state-error") { Fixtures.Error() }
        shows("Could not load immunisations")
        shows("HTTP 503 · 07:52")
    }

    /**
     * A failed refresh must never wipe a list the user could still read. The readings stay and the
     * banner dates them, which is the only honest way to show stale clinical data.
     */
    @Test
    fun `stale data keeps its readings and dates them`() {
        capture("state-stale") { Fixtures.Stale() }
        shows("Showing readings from 07:05")
        shows("128 / 82 mmHg")
    }

    /**
     * Offline is not an error. Reading works from the local copy; writing queues and says so, and
     * queued entries stay in the feed in position rather than moving to a pending tray.
     */
    @Test
    fun `offline state with queued writes`() {
        capture("state-offline") { Fixtures.Offline() }
        shows("Offline · 3 entries waiting to sync")
        shows("Queued")
    }

    /**
     * The skeleton is the layout with its text removed, not a spinner on an empty page. Row heights
     * match the real rows, so nothing jumps when the data lands.
     */
    @Test
    fun `loading skeleton`() {
        capture("state-loading") { Fixtures.Loading() }
        shows("Care team")
    }

    /**
     * Real drug names are long. Titles wrap to two lines then ellipsis, subtitles wrap to two
     * lines then ellipsis (one line clipped multi-part subtitles mid-word), and the time
     * column never shrinks — a clipped dose is a safety problem, not a layout one.
     */
    @Test
    fun `long content holds the trailing column`() {
        capture("state-long-content") { Fixtures.LongContent() }
        shows("08:00")
    }

    // ---------------------------------------------------------------------------------------
    // Adaptive
    // ---------------------------------------------------------------------------------------

    /**
     * At 840dp and up, a list destination is list and detail side by side. This is the one adaptive
     * change that alters behaviour rather than layout, and `ShellNavigationTest` asserts the
     * behaviour half; this is the layout half.
     */
    @Test
    fun `two pane at 1024dp`() {
        capture("adaptive-two-pane", widthDp = TABLET_W, heightDp = TABLET_H) {
            Fixtures.TwoPane()
        }
        shows("Measurements")
        shows("128 / 82 mmHg")
    }

    /**
     * Rows grow rather than truncate, and trailing metadata moves below the title once it no longer
     * fits. The status tag keeps its tone and its size — a pill that grows reads as a button.
     */
    @Test
    fun `list archetype at a 2x font scale`() {
        capture("adaptive-2x-list", fontScale = 2f) { Fixtures.RecordList() }
        shows("Overdue")
    }
}

// -------------------------------------------------------------------------------------------
// Fixtures
// -------------------------------------------------------------------------------------------

/**
 * The content each capture renders.
 *
 * They are deliberately plain data rather than real screens: a screen needs a view model, a session
 * and a network, and a golden that depends on any of those stops being a test of the design. What
 * is being asserted here is that the archetypes look right when given content, which is exactly the
 * guarantee the eighty-four screens inherit by composing them.
 */
private object Fixtures {

    /** A row at the real height with its text removed. */
    private val SkeletonRow = RecordRow("\u2007\u2007\u2007\u2007\u2007\u2007\u2007\u2007", "\u2007\u2007\u2007\u2007\u2007")

    @Composable
    fun Header() {
        ScreenHeader(
            title = "Immunisations",
            eyebrow = "More · Records",
            intro = "The schedule for each person, and what has actually been given.",
        )
    }

    @Composable
    fun HubHeader() {
        ScreenHeader(
            title = "Sleep",
            eyebrow = "Track",
            below = {
                com.dossiermd.ui.design.HubSubTabs(
                    tabs = listOf(
                        com.dossiermd.ui.design.SubTab("Measurements", "measurements"),
                        com.dossiermd.ui.design.SubTab("Sleep", "sleep"),
                        com.dossiermd.ui.design.SubTab("Nutrition", "nutrition"),
                        com.dossiermd.ui.design.SubTab("Journal", "journal"),
                        com.dossiermd.ui.design.SubTab("Exercise", "exercise"),
                    ),
                    selected = "sleep",
                    onSelect = {},
                )
            },
        )
    }

    /** Immunisations, which is the list archetype at its most demanding: three sections, three
     *  different tones, and a row whose trailing value is a date rather than a status. */
    @Composable
    fun RecordList() {
        RecordListBody(
            listOf(
                RecordSection(
                    "Needs attention",
                    listOf(
                        RecordRow(
                            "Tetanus booster — Robert",
                            "Last dose 2014 · due every 10 years",
                            RowTrail.Tag("Overdue", Tone.CLAY),
                        ),
                        RecordRow(
                            "Influenza — Nadia",
                            "Season 2026/27 opens 1 Sep",
                            RowTrail.Tag("Due soon", Tone.OCHRE),
                        ),
                    ),
                ),
                RecordSection(
                    "Full schedule",
                    listOf(
                        RecordRow(
                            "MMR — Theo",
                            "2 of 2 doses · complete",
                            RowTrail.Tag("Complete", Tone.SAGE),
                        ),
                        RecordRow(
                            "HPV — Theo",
                            "Due at age 12 · Mar 2031",
                            RowTrail.Tag("Scheduled", Tone.MUTED),
                        ),
                    ),
                ),
                RecordSection(
                    "Recorded doses",
                    listOf(
                        RecordRow(
                            "Influenza 2025/26",
                            "Robert · 4 Oct 2025 · Northgate Surgery",
                            RowTrail.Plain("4 Oct"),
                        ),
                    ),
                ),
            ),
        )
    }

    @Composable
    fun TintedRecordList() {
        RecordListBody(
            listOf(
                RecordSection(
                    "Emergency — severe allergies",
                    listOf(
                        RecordRow(
                            "Peanuts — Theo",
                            "Anaphylaxis · EpiPen Jr 0.15 mg in school bag",
                            RowTrail.Tag("Severe", Tone.CLAY),
                        ),
                    ),
                    tone = Tone.CLAY,
                ),
                RecordSection(
                    "Active",
                    listOf(
                        RecordRow(
                            "Penicillin — Robert",
                            "Rash and swelling · recorded 2016",
                            RowTrail.Tag("Moderate", Tone.OCHRE),
                        ),
                    ),
                ),
            ),
        )
    }

    @Composable
    fun StatusTags() {
        Column(Modifier.fillMaxSize()) {
            Row { StatusTag("In range", Tone.SAGE) }
            Row { StatusTag("Due", Tone.OCHRE) }
            Row { StatusTag("Overdue", Tone.CLAY) }
            Row { StatusTag("Unit", Tone.STEEL) }
            Row { StatusTag("Note", Tone.PLUM) }
            Row { StatusTag("Scheduled", Tone.MUTED) }
        }
    }

    /** The shell's own bar — Today · Trends · + · Records · More, the same for every unit. */
    private val TABS = tabDestinations()

    @Composable
    fun Bar(canAdd: Boolean = true) {
        Column(Modifier.fillMaxSize()) {
            Box(Modifier.weight(1f))
            DossierBottomBar(
                destinations = TABS,
                selectedRoute = TRENDS_ROUTE,
                onSelect = {},
                onAdd = if (canAdd) ({}) else null,
            )
        }
    }

    @Composable
    fun Rail() {
        DossierNavRail(
            destinations = TABS,
            selectedRoute = TRENDS_ROUTE,
            onSelect = {},
            onAdd = {},
        )
    }

    @Composable
    fun Household(many: Boolean = false) {
        val base = listOf(
            RailPerson("m1", "Maya Ellison", "Maya", Tone.SAGE, "nothing due"),
            RailPerson("m2", "Robert Ellison", "Robert", Tone.OCHRE, "a dose due"),
            RailPerson("m3", "Nadia Ellison", "Nadia"),
            RailPerson("m4", "Theo Ellison", "Theo", Tone.SAGE, "nothing due"),
        )
        val people = if (many) {
            base + listOf(
                RailPerson("m5", "Iris Ellison", "Iris"),
                RailPerson("m6", "Priya Basran", "Priya"),
                RailPerson("m7", "Elena Ellison", "Elena"),
            )
        } else {
            base
        }
        HouseholdRail(
            people = people,
            selectedId = "m1",
            onSelect = {},
            avatar = { person ->
                GeneratedCircle(person.name, com.dossiermd.ui.theme.Space.iconTile)
            },
        )
    }

    @Composable
    fun Empty() {
        Column(Modifier.fillMaxSize()) {
            ScreenHeader(title = "Measurements", eyebrow = "Track")
            com.dossiermd.ui.design.CentredState {
                Text("No readings yet", style = MaterialTheme.typography.headlineSmall)
                Text(
                    "Blood pressure, weight, glucose and anything else you measure. Log one by " +
                        "hand, speak it, or connect a device that sends them automatically.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Button(onClick = {}) { Text("Log a reading") }
            }
        }
    }

    @Composable
    fun Error() {
        Column(Modifier.fillMaxSize()) {
            ScreenHeader(title = "Immunisations", eyebrow = "More · Records")
            com.dossiermd.ui.design.CentredState {
                Text(
                    "Could not load immunisations",
                    style = MaterialTheme.typography.headlineSmall,
                )
                Text(
                    "The server did not answer. Nothing has been lost — this screen only reads, " +
                        "so your record is untouched.",
                    style = MaterialTheme.typography.bodyMedium,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
                Button(onClick = {}) { Text("Try again") }
                Text(
                    "HTTP 503 · 07:52",
                    style = MaterialTheme.typography.bodySmall,
                    color = MaterialTheme.colorScheme.onSurfaceVariant,
                )
            }
        }
    }

    @Composable
    fun Stale() {
        Column(Modifier.fillMaxSize()) {
            ScreenHeader(title = "Blood pressure", eyebrow = "Track · Measurements")
            com.dossiermd.ui.design.ScreenBanner(
                background = com.dossiermd.ui.theme.toneTint(Tone.OCHRE),
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        "Showing readings from 07:05",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        "The refresh failed, so this may be out of date.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.8f),
                    )
                }
                Text(
                    "Retry",
                    style = MaterialTheme.typography.labelMedium,
                    color = MaterialTheme.colorScheme.primary,
                )
            }
            RecordListBody(
                listOf(
                    RecordSection(
                        "Recent",
                        listOf(
                            RecordRow("128 / 82 mmHg", "Robert · OMRON M7", RowTrail.Plain("07:05")),
                            RecordRow("131 / 84 mmHg", "Robert · OMRON M7", RowTrail.Plain("Yesterday")),
                            RecordRow("127 / 80 mmHg", "Robert · spoken", RowTrail.Plain("29 Aug")),
                        ),
                    ),
                ),
            )
        }
    }

    @Composable
    fun Offline() {
        Column(Modifier.fillMaxSize()) {
            ScreenHeader(title = "All entries", eyebrow = "Track")
            com.dossiermd.ui.design.ScreenBanner(
                background = MaterialTheme.colorScheme.surfaceVariant,
            ) {
                Column(Modifier.weight(1f)) {
                    Text(
                        "Offline · 3 entries waiting to sync",
                        style = MaterialTheme.typography.labelMedium,
                        color = MaterialTheme.colorScheme.onSurface,
                    )
                    Text(
                        "They are saved on this device and will send themselves when you are " +
                            "back on.",
                        style = MaterialTheme.typography.bodySmall,
                        color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.8f),
                    )
                }
            }
            RecordListBody(
                listOf(
                    RecordSection(
                        "Waiting to send",
                        listOf(
                            RecordRow(
                                "Blood pressure 138/86",
                                "Robert · spoken at 11:04",
                                RowTrail.Tag("Queued", Tone.OCHRE),
                            ),
                            RecordRow(
                                "Metformin taken",
                                "Robert · 12:00 dose",
                                RowTrail.Tag("Queued", Tone.OCHRE),
                            ),
                        ),
                        tone = Tone.OCHRE,
                    ),
                ),
            )
        }
    }

    @Composable
    fun Loading() {
        Column(Modifier.fillMaxSize()) {
            ScreenHeader(title = "Care team", eyebrow = "More · Records")
            RecordListBody(
                listOf(
                    // The skeleton is the layout with its text removed: the rows are the real
                    // rows at the real heights, so nothing jumps when the data lands.
                    RecordSection("General practice", List(3) { SkeletonRow }),
                    RecordSection("Endocrinology", List(2) { SkeletonRow }),
                ),
            )
        }
    }

    @Composable
    fun LongContent() {
        RecordListBody(
            listOf(
                RecordSection(
                    "All regimens",
                    listOf(
                        RecordRow(
                            "Hydrochlorothiazide / lisinopril 12.5 mg / 20 mg combination tablet",
                            "Robert · one in the morning with food, one at night if systolic " +
                                "stays above 150",
                            RowTrail.Plain("08:00"),
                        ),
                        RecordRow(
                            "Insulin glargine (Lantus) 100 units/mL prefilled pen",
                            "Robert · 18 units at 22:00, adjust by provider instruction only",
                            RowTrail.Plain("22:00"),
                        ),
                    ),
                ),
            ),
        )
    }

    @Composable
    fun TwoPane() {
        Row(Modifier.fillMaxSize()) {
            DossierNavRail(
                destinations = TABS,
                selectedRoute = TRENDS_ROUTE,
                onSelect = {},
                onAdd = {},
            )
            Column(Modifier.size(340.dp, 688.dp)) {
                ScreenHeader(title = "Measurements", eyebrow = "Track")
                RecordListBody(
                    listOf(
                        RecordSection(
                            "Recent",
                            listOf(
                                RecordRow("Blood pressure", "Robert · 07:05", RowTrail.Plain("Today")),
                                RecordRow("Weight", "Maya · Withings", RowTrail.Plain("Today")),
                                RecordRow("Sleep", "Maya · Fitbit", RowTrail.Plain("06:40")),
                            ),
                        ),
                    ),
                )
            }
            Column(Modifier.weight(1f)) {
                ScreenHeader(title = "128 / 82 mmHg", eyebrow = "Robert · blood pressure")
                RecordListBody(
                    listOf(
                        RecordSection(
                            "Last 30 days",
                            listOf(
                                RecordRow("Average", "18 readings", RowTrail.Plain("128/82")),
                                RecordRow("In band", "Target 110–135", RowTrail.Tag("14 of 18", Tone.SAGE)),
                            ),
                        ),
                    ),
                )
            }
        }
    }
}
