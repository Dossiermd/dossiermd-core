package com.dossiermd

import com.dossiermd.data.RecordOut
import com.dossiermd.ui.ALREADY_ADDED_LABEL
import com.dossiermd.ui.CONDITION_EXISTS_MESSAGE
import com.dossiermd.ui.activeConditionMatch
import com.dossiermd.ui.conditionExistsCopy
import com.dossiermd.ui.conditionKey
import com.dossiermd.ui.friendlyWriteError
import com.dossiermd.ui.normaliseConditionName
import com.dossiermd.ui.sameCondition
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.ResponseBody.Companion.toResponseBody
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import retrofit2.HttpException
import retrofit2.Response

/**
 * One condition, once, per person. Twin of web `conditionIdentity.test.ts`, backend
 * `tests/test_condition_duplicates.py` and iOS `ConditionIdentityTests.swift` (same vectors).
 */
class ConditionIdentityTest {
    private fun row(id: String = "1", type: String = "condition", ended: String? = null) =
        RecordOut(id = id, member_id = "m1", record_type = type, title = "Asthma", ended_on = ended)

    @Test fun normalises_the_name() {
        assertEquals("type 1 diabetes", normaliseConditionName("  Type  1   DIABETES "))
    }

    @Test fun a_shared_code_decides_else_the_name() {
        val a = conditionKey("Type 1 diabetes", "icd10", "E10")
        assertTrue(sameCondition(a, conditionKey("Diabetes, type 1", "icd10", "e10")))
        assertFalse(sameCondition(a, conditionKey("Type 1 diabetes", "icd10", "E11")))
        assertTrue(sameCondition(a, conditionKey(" type 1  DIABETES", null, null)))
        assertFalse(sameCondition(conditionKey("", null, null), conditionKey("", null, null)))
    }

    @Test fun matches_only_an_active_condition() {
        assertEquals("1", activeConditionMatch(listOf(row()), "asthma", null, null)?.id)
        assertNull(activeConditionMatch(listOf(row(ended = "2020-01-01")), "asthma", null, null))
        assertNull(activeConditionMatch(listOf(row(type = "allergy")), "asthma", null, null))
    }

    @Test fun canonically_equivalent_names_match() {
        // "Cafe" + combining acute vs the precomposed letter: NFC makes them one name.
        assertEquals(normaliseConditionName("Cafe\u0301"), normaliseConditionName("Caf\u00e9"))
    }

    @Test fun an_end_date_in_the_future_is_still_active_and_a_resolved_new_record_duplicates_nothing() {
        val today = "2026-11-04"
        assertEquals("1", activeConditionMatch(listOf(row(ended = "2026-12-01")), "asthma", null, null, null, today)?.id)
        assertNull(activeConditionMatch(listOf(row(ended = "2026-11-04")), "asthma", null, null, null, today))
        assertNull(activeConditionMatch(listOf(row()), "asthma", null, null, "2015-06-01", today))
        assertEquals("1", activeConditionMatch(listOf(row()), "asthma", null, null, "2027-01-01", today)?.id)
    }

    @Test fun picks_the_oldest_copy_by_diagnosis_date() {
        fun dated(id: String, on: String?) = RecordOut(id = id, member_id = "m1", record_type = "condition", title = "Asthma", occurred_on = on)
        val list = listOf(dated("new", "2024-01-01"), dated("undated", null), dated("old", "2010-05-05"))
        assertEquals("old", activeConditionMatch(list, "Asthma", null, null)?.id)
        assertEquals("b", activeConditionMatch(listOf(dated("a", null), dated("b", null)), "Asthma", null, null)?.id)
    }

    @Test fun copy_is_byte_identical_across_clients() {
        assertEquals("Alex already has this condition on their record.", conditionExistsCopy("Alex"))
        assertEquals("Already added", ALREADY_ADDED_LABEL)
        assertEquals("That condition is already on this person's record.", CONDITION_EXISTS_MESSAGE)
    }

    @Test fun a_condition_exists_409_reads_as_a_plain_sentence() {
        val body = """{"detail":{"code":"condition_exists","message":"x","record_id":"r1"}}"""
        val e = HttpException(Response.error<Any>(409, body.toResponseBody("application/json".toMediaType())))
        assertEquals(CONDITION_EXISTS_MESSAGE, friendlyWriteError(e, "Couldn't save."))
        assertNotNull(e)
    }

    /** Unit tests run on Java, which takes `(?U)`. Android's regex engine throws on it: the add-record form closed the app. */
    @Test fun noPatternUsesAFlagAndroidRefuses() {
        val offenders = listOf("src/main", "../operator/src/main", "../wear/src/main").map { java.io.File(it) }
            .onEach { assertTrue("$it", it.isDirectory) }
            .flatMap { root -> root.walk().filter { it.extension == "kt" } }
            .filter { file -> file.readLines().any { "(?U)" in it && !it.trimStart().startsWith("//") } }
        assertEquals(emptyList<java.io.File>(), offenders)
    }

    @Test fun everyKindOfSpaceInANameCollapses() {
        for (space in "\t\n\u0085\u00A0\u1680\u2003\u2028\u202F\u205F\u3000")
            assertEquals("type 1", normaliseConditionName("Type$space${space}1$space"))
    }
}
