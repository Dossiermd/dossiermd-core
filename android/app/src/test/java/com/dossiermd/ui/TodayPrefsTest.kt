package com.dossiermd.ui

import com.dossiermd.ui.design.AddTarget
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.annotation.Config

@RunWith(RobolectricTestRunner::class)
@Config(sdk = [36], application = android.app.Application::class)
class TodayPrefsTest {
    private val day = 24L * 60 * 60 * 1000
    private val now = 100 * day
    private val targets = listOf(
        AddTarget("Reading", "BP, weight, glucose", "person/mem-1/reading", "measurement"),
        AddTarget("Dose", "Medication or supplement taken", "medications/mem-1", "dose"),
        AddTarget("Food", "Today's diary", "nutrition/mem-1", "food"),
        AddTarget("Workout", "Strength or cardio", "exercise/mem-1", "workout"),
        AddTarget("Event", "Appointment or reminder", "calendar", "event"),
        AddTarget("Document", "Scan, photo or file", "documents", "document"),
        AddTarget("Person", "By relation to someone", "family-tree", "person"),
        AddTarget("Log sleep", "Last night's rest", "sleep/mem-1", "sleep"),
        AddTarget("Intimacy", "Protected or not", "person/mem-1", "intimacy"),
    )

    @Test fun hiddenNeverShowsPinnedAlwaysShowsOtherwiseOnlyWithContent() {
        val prefs = TodayPrefs(hidden = setOf("coming_up"), pinned = setOf("due_now", "coming_up", "worth_a_look"))
        assertFalse(prefs.shows(TodayCard.COMING_UP, hasContent = true))
        assertTrue(prefs.shows(TodayCard.DUE_NOW, hasContent = false))
        assertFalse(prefs.shows(TodayCard.WORTH_A_LOOK, hasContent = false)) // not pinnable
        assertTrue(prefs.shows(TodayCard.QUICK_LOG, hasContent = true))
        assertFalse(prefs.shows(TodayCard.QUICK_LOG, hasContent = false))
    }

    @Test fun roundTripsAndIgnoresGarbage() {
        val prefs = TodayPrefs(setOf("coming_up"), setOf("due_now"), QUICK_MODE_CHOSEN, listOf("dose", "food"))
        assertEquals(prefs, TodayPrefs.decode(prefs.encode()))
        assertEquals(TodayPrefs(), TodayPrefs.decode("not json"))
        assertEquals(TodayPrefs(), TodayPrefs.decode(null))
        assertEquals(QUICK_MODE_LEARNED, TodayPrefs.decode("""{"quickMode":"sideways"}""").quickMode)
    }

    /**
     * A corrupt store: Gson fills a Kotlin `List<String>` with nulls, and `encode`'s
     * `sorted()` then threw on the next save — uncaught in the ViewModel scope, so the app crashed.
     * Decoding drops null elements and duplicates, and keeps the first four choices.
     */
    @Test fun aCorruptStoreDecodesWithoutNullsDuplicatesOrMoreThanFourChoices() {
        val prefs = TodayPrefs.decode(
            """{"hidden":[null,"coming_up","coming_up"],"pinned":["due_now",null],"quickMode":"chosen",
               "quickChosen":[null,"food","food","dose","sleep","workout","measurement"]}""",
        )
        assertEquals(setOf("coming_up"), prefs.hidden)
        assertEquals(setOf("due_now"), prefs.pinned)
        assertEquals(listOf("food", "dose", "sleep", "workout"), prefs.quickChosen)
        assertEquals(prefs, TodayPrefs.decode(prefs.encode()))
    }

    @Test fun chosenIsCappedAtFour() {
        var prefs = TodayPrefs()
        listOf("a", "b", "c", "d", "e").forEach { prefs = prefs.toggleChosen(it) }
        assertEquals(listOf("a", "b", "c", "d"), prefs.quickChosen)
        assertEquals(listOf("b", "c", "d"), prefs.toggleChosen("a").quickChosen)
    }

    @Test fun candidatesPutPinnedReadingsFirstAndDropNonLogs() {
        val c = quickLogCandidates(targets, listOf("blood_pressure", "weight"), "mem-1")
        assertEquals(
            listOf("reading:blood_pressure", "reading:weight", "measurement", "dose", "food", "workout", "sleep"),
            c.map { it.key },
        )
        assertEquals("person/mem-1/reading?metric=blood_pressure", c.first().route)
        assertEquals("Blood pressure", c.first().label)
    }

    @Test fun learnedRanksByThirtyDayCountThenCandidateOrder() {
        val c = quickLogCandidates(targets, emptyList(), "mem-1")
        val usage = listOf(
            QuickLogPick("food", now - 1 * day), QuickLogPick("food", now - 2 * day),
            QuickLogPick("sleep", now - 3 * day), QuickLogPick("workout", now - 40 * day),
        )
        assertEquals(listOf("food", "sleep", "measurement", "dose"), rankQuickLogTargets(c, usage, now, TodayPrefs()).map { it.key })
    }

    @Test fun chosenKeepsTheUsersOrderAndSkipsUnavailable() {
        val c = quickLogCandidates(targets, emptyList(), "mem-1")
        val prefs = TodayPrefs(quickMode = QUICK_MODE_CHOSEN, quickChosen = listOf("sleep", "gone", "dose"))
        assertEquals(listOf("sleep", "dose"), rankQuickLogTargets(c, emptyList(), now, prefs).map { it.key })
    }

    @Test fun usagePrunesOldPicksAndCaps() {
        var usage = listOf(QuickLogPick("food", now - 31 * day))
        usage = recordQuickLogPick(usage, "dose", now)
        assertEquals(listOf(QuickLogPick("dose", now)), usage)
        repeat(250) { usage = recordQuickLogPick(usage, "food", now) }
        assertEquals(200, usage.size)
        assertEquals(usage, decodeQuickLogUsage(encodeQuickLogUsage(usage)))
        assertTrue(decodeQuickLogUsage("garbage;;x@y").isEmpty())
    }

    @Test fun pendingAddKeyNeverLeavesAStaleKeyOnTheReadingPage() {
        assertNull(pendingAddKeyFor("person/mem-1/reading", "measurement"))
        assertNull(pendingAddKeyFor("person/mem-1/reading?metric=weight", "reading:weight"))
        assertEquals("measurement", pendingAddKeyFor("measurements", "measurement"))
        assertEquals("food", pendingAddKeyFor("nutrition/mem-1", "food"))
    }
}
