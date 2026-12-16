package com.dossiermd.ui

import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Test

// TWIN vectors: web lib/twoFactorRecovery.test.ts ↔ iOS TwoFactorRecoveryTests.swift.
class TwoFactorRecoveryTest {
    private val cases = javaClass.getResourceAsStream("/auth_messages_v1.json")!!.reader().use {
        JsonParser.parseReader(it).asJsonObject["twoFactorRecoveryCases"].asJsonObject
    }

    private fun phase(name: String) = RecoveryPhase.valueOf(name.uppercase())

    @Test fun finishNeedsTheShownGenerationAndTheCheckbox() {
        for (element in cases["canFinish"].asJsonArray) {
            val row = element.asJsonObject
            val generation = row["generation"].takeUnless { it.isJsonNull }?.asString
            val step = recoveryStepFrom(listOf("a"), generation)
                .copy(saved = row["saved"].asBoolean, phase = phase(row["phase"].asString))
            val expected = row["canFinish"].asBoolean
            assertEquals(row.toString(), expected, canFinish(step))
            val body = acknowledgeBody(step)
            if (expected) {
                assertEquals(generation, body!!.recovery_generation)
                assertEquals(true, body.saved)
            } else assertNull(body)
        }
    }

    @Test fun acknowledgementAnswersKeepOrDiscardTheCodes() {
        for (element in cases["afterAcknowledge"].asJsonArray) {
            val row = element.asJsonObject
            val next = afterAcknowledge(recoveryStepFrom(listOf("a", "b"), "g2").copy(saved = true), row["status"].asInt)
            assertEquals(row.toString(), phase(row["phase"].asString), next.phase)
            assertEquals(row.toString(), row["keepsCodes"].asBoolean, next.codes.isNotEmpty())
            assertEquals("g2", next.generation)
        }
    }

    @Test fun stepIsRedactedAndStartsUnchecked() {
        val step = recoveryStepFrom(listOf("secret-code"), null)
        assertEquals("RecoveryStep([redacted])", step.toString())
        assertEquals(false, step.saved)
        assertNull(step.generation)
    }
}
