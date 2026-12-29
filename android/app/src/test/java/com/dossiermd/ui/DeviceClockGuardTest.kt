package com.dossiermd.ui

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Guard against one bug class coming back: a CIVIL day or wall-clock time derived from the
 * DEVICE clock in a screen or a widget.
 *
 * `User.timezone` drives every rendered date through `displayZone()`, but `today()` used to be
 * `LocalDate.now()` — the device's zone — alongside ~30 more bare `now()` calls. Two screens could
 * disagree about what day it is, and several sites wrote the result into a medical record as a
 * calendar day (`night_of`, `collected_on`, `logged_on`, `started_at`). The account-zone helpers in
 * `ui/DateFormat.kt` (`today`, `todayDate`, `nowClock`, `isoAtLocal`) are the only sanctioned way
 * to ask, and this test makes a new bare call fail rather than merely being wrong.
 *
 * `Instant.now()` is EXCLUDED by design: an instant has no zone and needs none. What is forbidden
 * is deriving a civil day or a wall-clock time without saying in which zone.
 *
 * `ZoneId.systemDefault()` is scanned too: grouping instants into days, weekdays or months uses
 * `displayZone()`, as web and iOS do. The few files that need the device's own zone are in
 * [deviceZoneAllowed].
 *
 * Scope is `ui/` and `widget/` — the surfaces that render to, and capture from, a person.
 * `data/` and `health/` are deliberately out of scope: they mirror a platform's own day boundaries
 * (Health Connect's aggregation API interprets a `LocalDateTime` filter in the DEVICE zone, so
 * re-zoning those would make the QUERY wrong). Those sites are tracked as an issue.
 */
class DeviceClockGuardTest {

    /** Bare device-clock derivations of a civil day or wall-clock time. */
    private val forbidden = listOf(
        "LocalDate.now()",
        "LocalTime.now()",
        "LocalDateTime.now()",
        "ZonedDateTime.now()",
        "OffsetDateTime.now()",
    )

    /**
     * The one sanctioned exception, with its reason.
     *
     * `EpisodesScreen.nowIso()` is an INSTANT (`OffsetDateTime.now().withNano(0).toString()`) used
     * as an event timestamp, not a calendar day, so device-local is correct there.
     */
    private val allowed = mapOf(
        "EpisodesScreen.kt" to "nowIso() is an INSTANT, not a civil day — device-local is correct",
    )

    /** Files that ask for the DEVICE zone on purpose, with the reason. */
    private val deviceZoneAllowed = mapOf(
        "DateFormat.kt" to "the fallback when the account has no zone",
        "HubScreen.kt" to "the same fallback, for a hub",
        "SettingsScreen.kt" to "shows the device zone beside the account-zone picker",
        "SignUpScreen.kt" to "the first zone of a new account",
    )

    @Test
    fun noScreenOrWidgetGroupsByTheDeviceZone() {
        val offenders = productSources()
            .filter { file -> codeOnly(file.readText()).lines().any { "ZoneId.systemDefault()" in it.substringBefore("//") } }
            .map { it.name }.toSet()
        assertEquals("Use displayZone(), or list the file with its reason", deviceZoneAllowed.keys, offenders)
    }

    @Test
    fun noScreenOrWidgetDerivesACivilDayFromTheDeviceClock() {
        val offenders = mutableListOf<String>()
        for (file in productSources()) {
            if (allowed.containsKey(file.name)) continue
            codeOnly(file.readText()).lines().forEachIndexed { i, raw ->
                val line = raw.substringBefore("//")
                // `LocalDate.now(zone)` is fine — only the zero-arg form is a bare device read,
                // and the tokens above all carry their closing paren, so that is already exact.
                val hit = forbidden.firstOrNull { line.contains(it) } ?: return@forEachIndexed
                offenders += "${file.name}:${i + 1}  $hit  ->  ${line.trim()}"
            }
        }
        assertTrue(
            buildString {
                append("A civil day or wall-clock time is being derived from the DEVICE clock.\n")
                append("Use the account-zone helpers in ui/DateFormat.kt instead:\n")
                append("  today() / todayDate()  - the account's current date\n")
                append("  nowClock()             - \"HH:MM\" in the account's zone\n")
                append("  isoAtLocal(date, time) - an instant from a typed local date + time\n")
                append("  displayZone()          - the zone itself, for a formatter or atZone()\n")
                append("If a site is genuinely device-local (an INSTANT, a timer, a cache key),\n")
                append("add it to `allowed` WITH its reason.\n\n")
                offenders.forEach { appendLine("  $it") }
            },
            offenders.isEmpty(),
        )
    }

    /**
     * Blank out block comments, preserving newlines so reported line numbers stay true.
     *
     * Prose has to be able to name the defect it is warning about — `DateFormat.kt`'s own KDoc
     * quotes `LocalDate.now()` to explain why it is wrong, and that is exactly the comment a
     * reader needs. A guard that fails on it is a guard someone deletes. (Line comments are
     * handled per line by the caller.)
     */
    private fun codeOnly(text: String): String =
        Regex("/\\*.*?\\*/", RegexOption.DOT_MATCHES_ALL)
            .replace(text) { m -> m.value.replace(Regex("[^\n]"), " ") }

    /** The allowlist must not rot into a list of files nobody has re-read. */
    @Test
    fun everyAllowlistedFileStillExists() {
        val names = productSources().map { it.name }.toSet()
        allowed.keys.forEach {
            assertTrue("$it is allowlisted but no longer exists — drop the entry", it in names)
        }
    }

    /**
     * Every product source under `ui/` and `widget/`. Bounded and loud rather than assuming the
     * working directory, copying `QuickAddTargetRedesignTest.uiSources()`.
     */
    private fun productSources(): List<File> {
        var dir: File? = File(".").absoluteFile
        repeat(8) {
            val here = dir
            val main = here?.let { File(it, "src/main/java/com/dossiermd") }
            if (main != null && File(main, "ui").isDirectory) {
                return listOf("ui", "widget")
                    .map { File(main, it) }
                    .filter { it.isDirectory }
                    .flatMap { it.walkTopDown().filter { f -> f.isFile && f.extension == "kt" } }
            }
            dir = here?.parentFile
        }
        error(
            "Could not locate src/main/java/com/dossiermd by walking up from " +
                File(".").absolutePath + " - the device-clock guard cannot run",
        )
    }
}
