package com.dossiermd.ui

import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplyOut
import com.google.gson.Gson
import com.google.gson.JsonElement
import com.google.gson.JsonObject
import com.google.gson.JsonParser
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * The medication supply copy twin: `ui/Supply.kt`
 * ↔ web `web/src/lib/supply.ts` ↔ iOS `UI/Supply.swift`. All three suites read the ONE fixture
 * `tests/fixtures/medication_supply_v1.json` (already a JVM test resource directory — see
 * `app/build.gradle.kts`), and every one of its tables is checked here: [checks] maps each table to
 * its check, and [everyFixtureTableHasACheck] fails the build when the fixture gains a table no
 * check reads (web's consumed-table guard, made order-independent for JUnit).
 */
class SupplyTest {
    private val fixture: JsonObject =
        requireNotNull(javaClass.getResourceAsStream("/medication_supply_v1.json")).bufferedReader()
            .use { JsonParser.parseReader(it).asJsonObject }

    private fun JsonElement?.str(): String? = this?.takeUnless { it.isJsonNull }?.asString
    private fun JsonElement?.int(): Int? = this?.takeUnless { it.isJsonNull }?.asInt
    private fun JsonElement?.dbl(): Double? = this?.takeUnless { it.isJsonNull }?.asDouble

    private fun line(o: JsonObject) = SupplyLineInput(
        status = o["status"].str().orEmpty(),
        on_hand = o["on_hand"].dbl(),
        unit = o["unit"].str().orEmpty(),
        as_needed = o["as_needed"].asBoolean,
        days_left = o["days_left"].int(),
        beyond_horizon = o["beyond_horizon"].asBoolean,
    )

    private fun fields(o: JsonObject) = SupplyFormFields(
        on_hand = o["on_hand"].asString,
        per_dose = o["per_dose"].asString,
        pack_size = o["pack_size"].asString,
        warn_days = o["warn_days"].asString,
        warn_left = o["warn_left"].asString,
    )

    private fun JsonElement.rows(): List<JsonObject> = asJsonArray.map { it.asJsonObject }

    private val checks: Map<String, (JsonElement) -> Unit> = mapOf(
        "unit_order" to { t -> assertEquals(t.asJsonArray.map { it.asString }, SUPPLY_UNITS) },
        "units" to { t ->
            for ((unit, labels) in t.asJsonObject.entrySet()) {
                assertEquals(unit, labels.asJsonArray[0].asString, unitLabel(unit, 1.0))
                assertEquals(unit, labels.asJsonArray[1].asString, unitLabel(unit, 2.0))
            }
        },
        "default_unit_for_form" to { t ->
            for (pair in t.asJsonArray) {
                val form = pair.asJsonArray[0].str()
                assertEquals("form $form", pair.asJsonArray[1].asString, defaultSupplyUnit(form))
            }
        },
        "format_quantity" to { t ->
            for (pair in t.asJsonArray) {
                val x = pair.asJsonArray[0].asDouble
                assertEquals("formatQuantity($x)", pair.asJsonArray[1].asString, formatQuantity(x))
            }
        },
        "unit_label" to { t ->
            for (v in t.asJsonArray) {
                val (unit, qty, expected) = v.asJsonArray.toList()
                assertEquals("$unit $qty", expected.asString, unitLabel(unit.asString, qty.asDouble))
            }
        },
        "copy" to { t ->
            // Field for field: SUPPLY_COPY's property names ARE the fixture's keys.
            assertEquals(t.asJsonObject, Gson().toJsonTree(SUPPLY_COPY))
        },
        "supply_line" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].asString, supplyLine(line(v["supply"].asJsonObject), v["enough_until"].str()))
        },
        "history_caption" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].str(), supplyHistoryCaption(v["last_refill"].str(), v["counted"].str()))
        },
        "event_line" to { t ->
            for (v in t.rows()) {
                assertEquals(v["expected"].asString, stockEventLine(v["kind"].asString, v["quantity"].asDouble, v["unit"].asString))
            }
        },
        "stock_dialog_description" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].asString, stockDialogDescription(v["name"].asString, v["unit"].asString))
        },
        "running_low_row" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].asString, runningLowRowLabel(v["name"].asString, line(v["supply"].asJsonObject)))
        },
        "remove_event_label" to { t ->
            for (v in t.rows()) {
                assertEquals(v["expected"].asString,
                    removeStockEventLabel(v["kind"].asString, v["quantity"].asDouble, v["unit"].asString, v["date"].asString))
            }
        },
        "alert_title" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].asString, supplyAlertTitle(v["kind"].asString, v["name"].str()))
        },
        "warn_days_label" to { t ->
            for (v in t.rows()) assertEquals(v["expected"].asString, warnDaysLabel(v["n"].asInt))
        },
        "form_error" to { t ->
            for (v in t.rows()) {
                assertEquals(v.toString(), v["expected"].str(), supplyFormError(fields(v["fields"].asJsonObject), v["require_on_hand"].asBoolean))
            }
        },
        "stock_quantity_error" to { t ->
            for (v in t.rows()) assertEquals(v.toString(), v["expected"].str(), stockQuantityError(v["kind"].asString, v["raw"].asString))
        },
        "running_low_order" to { t ->
            for (v in t.rows()) {
                val items = v["items"].rows().map { i ->
                    val status = i["status"].str()
                    regimen(i["id"].asString, status?.let { SupplyOut(status = it, days_left = i["days_left"].int(), on_hand = i["on_hand"].dbl()) })
                }
                assertEquals(v["expected"].asJsonArray.map { it.asString }, runningLow(items).map { it.id })
            }
        },
    )

    private fun regimen(id: String, supply: SupplyOut?) = SupplementOut(id = id, member_id = "m1", name = id, supply = supply)

    private fun check(table: String) {
        val value = requireNotNull(fixture[table]) { "fixture has no $table" }
        // An emptied table must not pass vacuously.
        val size = when {
            value.isJsonArray -> value.asJsonArray.size()
            value.isJsonObject -> value.asJsonObject.size()
            else -> 0
        }
        assertTrue("fixture table $table is empty", size > 0)
        checks.getValue(table)(value)
    }

    @Test fun unitOrder() = check("unit_order")
    @Test fun units() = check("units")
    @Test fun defaultUnitForForm() = check("default_unit_for_form")
    @Test fun formatQuantityRoundsTheDoubleHalfUpAndNeverUsesExponentsOrALocale() = check("format_quantity")
    @Test fun unitLabelIsSingularOnlyForExactlyOne() = check("unit_label")
    @Test fun copyEqualsTheFixtureKeyForKey() = check("copy")
    @Test fun supplyLine() = check("supply_line")
    @Test fun historyCaption() = check("history_caption")
    @Test fun eventLine() = check("event_line")
    @Test fun stockDialogDescription() = check("stock_dialog_description")
    @Test fun runningLowRow() = check("running_low_row")
    @Test fun removeEventLabel() = check("remove_event_label")
    @Test fun alertTitle() = check("alert_title")
    @Test fun warnDaysLabel() = check("warn_days_label")
    @Test fun formError() = check("form_error")
    @Test fun stockQuantityError() = check("stock_quantity_error")
    @Test fun runningLowOrder() = check("running_low_order")

    /** Web's consumed-table guard, order-independent: every table but version/about has a check
     *  above, and every check reads a table the fixture has. */
    @Test fun everyFixtureTableHasACheck() {
        assertEquals(fixture.keySet() - setOf("version", "about"), checks.keys)
    }

    @Test fun anInheritedPropertyNameIsAnUnknownUnit() {
        for (unit in listOf("constructor", "toString", "__proto__", "")) assertEquals(unit, "doses", unitLabel(unit, 2.0))
    }

    @Test fun anOutSupplyNeverCarriesADateEvenWhenTheServerSentOne() {
        val out = SupplyLineInput(status = "out", on_hand = 0.0, unit = "tablet", as_needed = false, days_left = 3, beyond_horizon = false)
        assertEquals("Out of supply · refill or update the count", supplyLine(out, "Mon 17 Nov"))
    }

    @Test fun aLowSupplyWithNoDaysLeftReadsTheAmountLeft() {
        val low = SupplyLineInput(status = "low", on_hand = 3.0, unit = "tablet", as_needed = false, days_left = null, beyond_horizon = false)
        assertEquals("Running low · 3 tablets left", supplyLine(low, null))
    }

    @Test fun theOutOverloadReadsASupplyOutAsTheServerSentIt() {
        val s = SupplyOut(status = "ok", on_hand = 23.0, unit = "tablet", as_needed = false, days_left = 11)
        assertEquals("23 tablets left · enough until Fri 21 Nov", supplyLine(s, "Fri 21 Nov"))
    }

    @Test fun runningLowBreaksAFullTieByIdOrdinallyAndKeepsItsInput() {
        val items = listOf(
            regimen("b", SupplyOut(status = "low", days_left = 2, on_hand = 4.0)),
            regimen("a", SupplyOut(status = "low", days_left = 2, on_hand = 4.0)),
            regimen("B", SupplyOut(status = "low", days_left = 2, on_hand = 4.0)),
        )
        val before = items.toList()
        // Ordinal (UTF-16 code units): "B" sorts before "a" — never a locale collation.
        assertEquals(listOf("B", "a", "b"), runningLow(items).map { it.id })
        assertEquals(before, items)
    }

    @Test fun formatQuantityStaysAPlainDecimal() {
        assertEquals("100000", formatQuantity(100000.0))
        assertEquals("0.01", formatQuantity(0.005))
        assertEquals("1234567.5", formatQuantity(1234567.5))
        assertEquals("0", formatQuantity(-0.001))
    }
}
