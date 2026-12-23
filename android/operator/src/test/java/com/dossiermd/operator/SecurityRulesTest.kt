package com.dossiermd.operator

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class SecurityRulesTest {
    private val quiet = SecopsHealthOut(enabled = true, tick_at = null, tick_stale = false, open_critical = 0, open_high = 0)

    @Test fun theBannerSaysWhatIsWrongAndNeverReadsSilenceAsHealthy() {
        assertEquals(emptyList<String>() to false, healthLines(quiet, unreachable = false))
        assertEquals(emptyList<String>() to false, healthLines(quiet.copy(enabled = false, open_critical = 1), false))
        assertEquals(listOf("2 critical alerts and 1 high alert open.") to true, healthLines(quiet.copy(open_critical = 2, open_high = 1), false))
        assertEquals(listOf("1 high alert open.") to false, healthLines(quiet.copy(open_high = 1), false))
        assertEquals(
            listOf("Security monitoring has stopped. No tick has run yet.") to true,
            healthLines(quiet.copy(tick_stale = true), false),
        )
        val (lines, urgent) = healthLines(quiet, unreachable = true)
        assertTrue(urgent && lines.single().startsWith("Security status unknown."))
    }

    @Test fun theDeadlineCountsDownAndThenUp() {
        assertEquals("71h 59m left", countdown(71 * 3_600_000L + 59 * 60_000L))
        assertEquals("Overdue by 1h 5m", countdown(-65 * 60_000L))
    }

    @Test fun rolesRankAsInTheWebConsole() {
        assertTrue(roleAtLeast("super_admin", "admin"))
        assertTrue(roleAtLeast("admin", "admin"))
        assertFalse(roleAtLeast("support", "admin"))
        assertFalse(roleAtLeast("something new", "admin"))
    }

    @Test fun onlyAKeyTheConsoleAcceptsCanBeMuted() {
        fun alert(type: String, key: String) = console("""{"id":"a","rule_id":"r","title":"t","severity":"low","category":"ato",
            "state":"open","mode":"live","entity_type":"$type","entity_key":"$key","entity_label":"l","occurrences":1,
            "attack_id":"","first_seen_at":"","last_seen_at":"","notify_state":""}""")
        assertTrue(canMute(alert("account", "11111111-1111-4111-8111-111111111111")))
        assertFalse(canMute(alert("account", "ops@example.com")))
        assertFalse(canMute(alert("something new", "11111111-1111-4111-8111-111111111111")))
    }

    private fun console(alert: String) = com.dossiermd.data.AppGson.fromJson(alert, SecopsAlertOut::class.java)
}
