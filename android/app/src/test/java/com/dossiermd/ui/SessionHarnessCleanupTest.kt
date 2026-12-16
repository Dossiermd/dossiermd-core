package com.dossiermd.ui

import org.junit.Assert.*
import org.junit.After
import org.junit.Test
import org.junit.runner.Description
import org.junit.runners.model.Statement

class SessionHarnessCleanupTest {
    @After fun restoreProcessGlobals() { ActivePerson.clear() }

    @Test fun harnessClearsSelectionAndScopeAfterSuccessfulAndFailedTests() {
        for (fail in listOf(false, true)) {
            val base = object : Statement() {
                override fun evaluate() {
                    ActivePerson.bindScope(PersonSelectionScope("fixture-user", "fixture-family"))
                    ActivePerson.memberId = "fixture-person"
                    if (fail) throw AssertionError("fixture failure")
                }
            }
            val result = runCatching {
                SessionHarnessCleanupRule().apply(base, Description.EMPTY).evaluate()
            }
            assertEquals(fail, result.isFailure)
            assertNull(ActivePerson.memberId)
            assertNull(ActivePerson.scope)
        }
    }
}
