package com.dossiermd.ui

import com.dossiermd.data.SupplyIn
import com.dossiermd.data.SupplyOut
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The add/edit dialog's Track supply request rules (ui/SupplyFields.kt), on web's own vectors
 * (`web/src/components/SupplyFields.test.tsx` "the supply draft's request") — TWIN: iOS
 * `SupplyFieldsTests.swift`. An untouched section sends nothing; a switch-off sends null; any
 * changed VALUE sends all five settings; a count only when needed or changed.
 */
class SupplyFieldsTest {
    private val stored = SupplyOut(
        unit = "tablet", per_dose = 1.0, pack_size = 30.0, warn_days = 7, warn_left = 5.0, on_hand = 23.0, status = "ok",
        as_needed = false, runs_out_on = "2026-11-27", enough_until = "2026-11-26", days_left = 12,
        beyond_horizon = false, counted_at = "2026-11-01T09:00:00Z", last_refill_at = null, as_of = "2026-11-15",
    )
    private val settings = SupplyIn(unit = "tablet", per_dose = 1.0, pack_size = 30.0, warn_days = 7, warn_left = 5.0)

    private fun SupplyDraft.typed(f: SupplyFormFields.() -> SupplyFormFields) = copy(fields = fields.f())

    @Test fun aNewItemSendsNothingUntilTrackingIsOnThenEverySettingAndTheCount() {
        val draft = supplyDraft(null)
        assertEquals(SupplyBody.Omit, supplyBody(draft, "Tablet", false))
        val on = draft.copy(track = true).typed { copy(on_hand = "30") }
        // The unit follows the form until one is picked; blank pack size / warn-left go as null.
        assertEquals(SupplyBody.Track(SupplyIn(unit = "tablet", per_dose = 1.0, pack_size = null, warn_days = 7, warn_left = null, on_hand = 30.0)),
            supplyBody(on, "Tablet", false))
        assertEquals("dose", (supplyBody(on, null, false) as SupplyBody.Track).supply.unit)
    }

    @Test fun anUntouchedTrackedItemSendsNoSupplyAtAll() {
        assertEquals(SupplyBody.Omit, supplyBody(supplyDraft(stored), "tablet", false))
    }

    @Test fun switchingTrackingOffSendsNullAndAnUntrackedItemSwitchedOffSendsNothing() {
        assertEquals(SupplyBody.Stop, supplyBody(supplyDraft(stored).copy(track = false), "tablet", false))
        assertEquals(SupplyBody.Omit, supplyBody(supplyDraft(null), "tablet", false))
    }

    @Test fun aSettingsChangeSendsAllFiveSettingsAndNoCountUnlessTheCountsValueChanged() {
        val changed = supplyDraft(stored).typed { copy(per_dose = "2") }
        assertEquals(SupplyBody.Track(settings.copy(per_dose = 2.0)), supplyBody(changed, "tablet", false))
        val counted = changed.typed { copy(on_hand = "24") }
        assertEquals(SupplyBody.Track(settings.copy(per_dose = 2.0, on_hand = 24.0)), supplyBody(counted, "tablet", false))
    }

    @Test fun comparesByValueSoACountPutBackOrOneWrittenAsOnePointZeroSendsNothing() {
        val same = supplyDraft(stored).typed { copy(on_hand = "23.0", per_dose = "1,0", pack_size = " 30 ", warn_left = "5.00") }
        assertEquals(SupplyBody.Omit, supplyBody(same, "tablet", false))
        assertEquals(SupplyBody.Omit, supplyBody(same, "tablet", true))
        // A real settings change still sends the settings, but an unchanged count stays out.
        assertEquals(SupplyBody.Track(settings.copy(warn_days = 10)), supplyBody(same.typed { copy(warn_days = "10") }, "tablet", false))
    }

    @Test fun neverChecksAnUnchangedCountThatIsNotNeeded() {
        val big = supplyDraft(stored.copy(on_hand = 100030.0))
        assertEquals("100030", big.fields.on_hand)
        assertEquals(emptyMap<String, String>(), supplyFieldErrors(big, "tablet", false))
        assertEquals(SupplyBody.Track(settings.copy(per_dose = 2.0)), supplyBody(big.typed { copy(per_dose = "2") }, "tablet", false))
        // Once the person changes it, it is theirs to fix.
        assertEquals(mapOf("on_hand" to SUPPLY_COPY.err_quantity), supplyFieldErrors(big.typed { copy(on_hand = "100031") }, "tablet", false))
    }

    @Test fun theThresholdThePatternHidesKeepsTheValueTheEditorOpenedOn() {
        val typed = supplyDraft(stored).typed { copy(per_dose = "2", warn_left = "abc") }
        // Scheduled: warn-left is hidden, so a stray edit there is neither sent nor an error.
        assertEquals(SupplyBody.Track(settings.copy(per_dose = 2.0)), supplyBody(typed, "tablet", false))
        assertEquals(emptyMap<String, String>(), supplyFieldErrors(typed, "tablet", false))
        assertEquals(mapOf("warn_left" to SUPPLY_COPY.err_warn_left), supplyFieldErrors(typed, "tablet", true))
    }

    @Test fun startingTrackingOrChangingTheUnitNeedsACount() {
        val start = supplyDraft(null).copy(track = true)
        assertEquals(mapOf("on_hand" to SUPPLY_COPY.err_on_hand_required), supplyFieldErrors(start, "tablet", false))
        val draft = supplyDraft(stored)
        // A tracked item keeps its count unless the unit changes.
        assertEquals(emptyMap<String, String>(), supplyFieldErrors(draft.typed { copy(on_hand = "") }, "tablet", false))
        assertEquals(mapOf("on_hand" to SUPPLY_COPY.err_on_hand_required),
            supplyFieldErrors(draft.copy(unit = "ml").typed { copy(on_hand = "") }, "tablet", false))
    }

    @Test fun reportsEachFieldsOwnProblem() {
        val bad = supplyDraft(stored).typed { copy(per_dose = "0", warn_days = "91") }
        assertEquals(mapOf("per_dose" to SUPPLY_COPY.err_per_dose, "warn_days" to SUPPLY_COPY.err_warn_days),
            supplyFieldErrors(bad, "tablet", false))
        assertEquals(true, supplyBlocksSave(bad, "tablet", false))
    }

    @Test fun aUnitPickClearsAnUnchangedCountButKeepsAChangedOne() {
        val draft = supplyDraft(stored)
        val picked = withSupplyUnit(draft, "ml")
        assertEquals("ml", picked.unit)
        assertEquals("", picked.fields.on_hand)
        // The new unit needs a new count, so the section blocks Save until one is typed.
        assertEquals(mapOf("on_hand" to SUPPLY_COPY.err_on_hand_required), supplyFieldErrors(picked, "tablet", false))
        val withCount = withSupplyUnit(draft.typed { copy(on_hand = "40") }, "ml")
        assertEquals("40", withCount.fields.on_hand)
        assertEquals(SupplyBody.Track(settings.copy(unit = "ml", on_hand = 40.0)), supplyBody(withCount, "tablet", false))
        // Picking the stored unit again keeps the count as typed.
        assertEquals("23", withSupplyUnit(draft, "tablet").fields.on_hand)
    }
}
