package com.dossiermd.ui

import com.dossiermd.data.SupplementOut
import com.dossiermd.data.SupplyOut

// Medication supply copy twin.
// Twins: web web/src/lib/supply.ts ↔ iOS UI/Supply.swift — same names in camelCase, and ALL THREE
// suites read the one fixture tests/fixtures/medication_supply_v1.json for every string and vector
// (SupplyTest.kt here). The server computes every quantity, status and date (app/services/supply.py);
// clients only FORMAT. Pure: no Compose, no network, no live clock, no device locale.
//
// Rules the twins must mirror exactly:
//  - formatQuantity: round half-up the DOUBLE x*100.0 to an integer n with java.lang.Math.round
//    (floor(v + 0.5), JS Math.round) — NOT kotlin.math.round (half-even) and NOT BigDecimal; then
//    write n as integer part, ".", two digits, trim trailing zeros, then a bare ".". Never
//    Double.toString or a formatter, never a locale: the separator is always ".".
//    (1.005 -> "1" because the double 1.005*100 is 100.4999…; 2.675 -> "2.68"; 99999.995 -> "100000".)
//  - runningLow: the id tie-break is an ORDINAL comparison (UTF-16 code units, String.compareTo:
//    "B" sorts before "a"), never a locale collation.
//  - Trimming (defaultSupplyUnit, supplyAlertTitle) uses ECMAScript whitespace (DECIMAL_WHITESPACE),
//    as web String.trim() does, and lowercasing is locale-independent.

/** The slice of [SupplyOut] the card line reads (web `SupplyLineInput`). */
internal data class SupplyLineInput(
    val status: String,
    val on_hand: Double?,
    val unit: String,
    val as_needed: Boolean,
    val days_left: Int?,
    val beyond_horizon: Boolean,
)

/** [this] as the card line reads it. The server always sends `beyond_horizon`; a payload without one
 *  reads false (the DTO's default). */
internal fun SupplyOut.lineInput(): SupplyLineInput =
    SupplyLineInput(status, on_hand, unit, as_needed, days_left, beyond_horizon)

/** The supply editor's fields as typed (strings, so a half-typed number can be refused). */
internal data class SupplyFormFields(
    val on_hand: String,
    val per_dose: String,
    val pack_size: String,
    val warn_days: String,
    val warn_left: String,
)

/** Unit ids in picker order. */
internal val SUPPLY_UNITS: List<String> = listOf(
    "tablet", "capsule", "softgel", "gummy", "ml", "drop", "puff", "patch", "injection", "sachet", "scoop", "dose",
)

/** Singular / plural label per unit ("ml" is invariant). */
private val UNIT_LABELS: Map<String, Pair<String, String>> = mapOf(
    "tablet" to ("tablet" to "tablets"),
    "capsule" to ("capsule" to "capsules"),
    "softgel" to ("softgel" to "softgels"),
    "gummy" to ("gummy" to "gummies"),
    "ml" to ("ml" to "ml"),
    "drop" to ("drop" to "drops"),
    "puff" to ("puff" to "puffs"),
    "patch" to ("patch" to "patches"),
    "injection" to ("injection" to "injections"),
    "sachet" to ("sachet" to "sachets"),
    "scoop" to ("scoop" to "scoops"),
    "dose" to ("dose" to "doses"),
)

/**
 * Every user-visible string, verbatim from the fixture's `copy`; `{n}` / `{date}` are filled by the
 * caller. The property names ARE the fixture keys (SupplyTest compares this table to it field for
 * field through Gson), so keep them snake_case and add a key here when the fixture gains one.
 */
@Suppress("PropertyName")
internal class SupplyCopy {
    val section_title = "Track supply"
    val switch_label = "Track how much I have"
    val settings_hint = "Doses you log for this item count against your supply."
    val field_on_hand = "How many do you have now?"
    val field_unit = "Unit"
    val field_per_dose = "Each dose uses"
    val field_pack_size = "A refill adds"
    val field_warn_days = "Warn me {n} days before it runs out"
    val field_warn_left = "Warn me when this many or fewer are left"
    val action_refill = "Refilled"
    val action_count = "Count…"
    val action_history = "Supply history"
    val refill_title = "Record a refill"
    val refill_field = "Amount added"
    val refill_button = "Add to supply"
    val count_title = "Update your count"
    val count_field = "How many do you have now?"
    val count_button = "Save count"
    val history_title = "Supply history"
    val history_note = "A count resets your supply, so entries before it can't change it."
    val history_empty = "No supply changes yet."
    val running_low_heading = "Running low"
    val archive_prefix = "At export ({date}): "
    val err_on_hand_required = "Enter how many you have now."
    val err_quantity = "Enter a number from 0 to 100000."
    val err_refill = "Enter an amount more than 0 and up to 100000."
    val err_per_dose = "Each dose must use more than 0 and up to 1000."
    val err_pack_size = "A refill must add more than 0 and up to 100000."
    val err_warn_days = "Use a whole number of days from 0 to 90."
    val err_warn_left = "Enter a number from 0 to 100000."
    val os_title_low = "Supply running low"
    val os_title_out = "Supply ran out"
    val os_body = "Open DossierMD to see it."
}

internal val SUPPLY_COPY = SupplyCopy()

// Card-line pieces that are not in the fixture's `copy` table.
private const val LINE_SEP = " · "
private const val LINE_LOW = "Running low"
private const val LINE_OUT = "Out of supply · refill or update the count"
private const val LINE_NEEDS_COUNT = "Supply unknown · count what you have"
private const val LINE_BEYOND_HORIZON = "enough for over a year"
private const val LINE_ENOUGH = "enough to finish the course"
private const val LINE_PAUSED = "paused"
private const val WARN_ON_RUN_OUT = "Warn me when it runs out"

private val FORM_UNITS: Map<String, String> = mapOf(
    "tablet" to "tablet", "pill" to "tablet", "caplet" to "tablet",
    "capsule" to "capsule",
    "softgel" to "softgel",
    "gummy" to "gummy",
    "liquid" to "ml", "syrup" to "ml", "solution" to "ml", "suspension" to "ml",
    "drops" to "drop",
    "inhaler" to "puff", "spray" to "puff",
    "patch" to "patch",
    "injection" to "injection", "pen" to "injection",
    "powder" to "scoop",
    "sachet" to "sachet",
)

/** ECMAScript `String.prototype.trim` (web) — not Kotlin's Unicode `trim()`. */
internal fun String.jsTrim(): String = trim { it in DECIMAL_WHITESPACE }

/** The unit a new item's form suggests (case-insensitive on the trimmed form); anything else is `dose`. */
internal fun defaultSupplyUnit(form: String?): String =
    FORM_UNITS[(form ?: "").jsTrim().lowercase(java.util.Locale.ROOT)] ?: "dose"

/** At most 2 decimals, half-up on the double `x * 100.0`, trailing zeros dropped, always ".". */
internal fun formatQuantity(x: Double): String {
    val n = Math.round(x * 100.0)
    if (n < 0) return "-" + hundredths(-n)
    return hundredths(n)
}

private fun hundredths(n: Long): String {
    val whole = n / 100
    val cents = (n % 100).toInt()
    if (cents == 0) return whole.toString()
    val digits = (if (cents < 10) "0$cents" else cents.toString()).trimEnd('0')
    return "$whole.$digits"
}

/** Singular only when `qty == 1`; an unknown unit reads "dose(s)". */
internal fun unitLabel(unit: String, qty: Double): String {
    val labels = UNIT_LABELS[unit] ?: UNIT_LABELS.getValue("dose")
    return if (qty == 1.0) labels.first else labels.second
}

private fun amount(qty: Double, unit: String) = "${formatQuantity(qty)} ${unitLabel(unit, qty)}"

/**
 * The supply card's one line. [enoughUntil] is the caller's already-formatted date (account
 * formatters); only an `ok` supply that is not as-needed and not beyond the horizon uses it, and
 * `out` is never dated whatever the server sent.
 */
internal fun supplyLine(s: SupplyLineInput, enoughUntil: String?): String {
    val onHand = s.on_hand
    if (s.status == "needs_count" || onHand == null) return LINE_NEEDS_COUNT
    if (s.status == "out") return LINE_OUT
    val left = "${amount(onHand, s.unit)} left"
    val days = s.days_left
    if (s.status == "low") {
        if (s.as_needed || days == null) return "$LINE_LOW$LINE_SEP$left"
        if (days <= 0) return "$LINE_LOW${LINE_SEP}runs out today"
        return "$LINE_LOW${LINE_SEP}about $days ${if (days == 1) "day" else "days"} left"
    }
    if (s.status == "enough") return "$left$LINE_SEP$LINE_ENOUGH"
    if (s.status == "paused") return "$left$LINE_SEP$LINE_PAUSED"
    if (s.beyond_horizon) return "$left$LINE_SEP$LINE_BEYOND_HORIZON"
    if (!s.as_needed && !enoughUntil.isNullOrEmpty()) return "$left${LINE_SEP}enough until $enoughUntil"
    return left
}

/** [supplyLine] over the server's [SupplyOut]. */
internal fun supplyLine(s: SupplyOut, enoughUntil: String?): String = supplyLine(s.lineInput(), enoughUntil)

/** The refill / count dialog's description: the item and what is counted, "Metformin · tablets". */
internal fun stockDialogDescription(name: String, unit: String): String = "$name$LINE_SEP${unitLabel(unit, 2.0)}"

/** A Home "Running low" row: "{name} · {card line}". Only low and out items are listed, and their
 *  lines never carry a date. */
internal fun runningLowRowLabel(name: String, s: SupplyLineInput): String = "$name$LINE_SEP${supplyLine(s, null)}"

/** "Last refilled {date}", else "Counted {date}", else null. Dates arrive preformatted. */
internal fun supplyHistoryCaption(lastRefill: String?, counted: String?): String? = when {
    !lastRefill.isNullOrEmpty() -> "Last refilled $lastRefill"
    !counted.isNullOrEmpty() -> "Counted $counted"
    else -> null
}

/** One supply-history row, in the row's OWN unit. An unknown future kind reads its amount. */
internal fun stockEventLine(kind: String, quantity: Double, unit: String): String {
    val q = amount(quantity, unit)
    return when (kind) {
        "refill" -> "Refilled +$q"
        "count" -> "Counted $q"
        "dose_size" -> "Each dose uses $q"
        "rebase" -> "Carried over$LINE_SEP$q on hand"
        else -> q
    }
}

/** The accessible name of a history row's remove button (`kind` is "refill" or "count"). */
internal fun removeStockEventLabel(kind: String, quantity: Double, unit: String, date: String): String =
    "Remove $kind of ${amount(quantity, unit)} on $date"

/** The in-app alert row title. Never dated: an alert is a standing state, not an event. */
internal fun supplyAlertTitle(kind: String, name: String?): String {
    val who = (name ?: "").jsTrim().ifEmpty { "A medication" }
    return "$who ${if (kind == "supply_low") "is running low" else "has run out"}"
}

/** The OS-notification title: names no item and no date, so nothing about the regimen sits on a lock screen. */
internal fun supplyOsTitle(kind: String): String =
    if (kind == "supply_low") SUPPLY_COPY.os_title_low else SUPPLY_COPY.os_title_out

/** The warn-days field label: 0 reads "Warn me when it runs out". */
internal fun warnDaysLabel(n: Int): String {
    if (n == 0) return WARN_ON_RUN_OUT
    val days = if (n == 1) "1 day" else "$n days"
    return SUPPLY_COPY.field_warn_days.replace("{n} days", days)
}

private const val MAX_QUANTITY = 100000.0
private const val MAX_PER_DOSE = 1000.0
private const val MAX_WARN_DAYS = 90.0

private fun blank(raw: String) = raw.jsTrim().isEmpty()

/** A number in [0, max], or null when it is not one. */
private fun inRange(raw: String, max: Double): Double? = parseNumber(raw)?.takeIf { it >= 0 && it <= max }

/** A number in (0, max], or null. */
private fun positiveUpTo(raw: String, max: Double): Double? = parseNumber(raw)?.takeIf { it > 0 && it <= max }

/**
 * The first problem in the supply editor, in field order (on hand, per dose, pack size, warn days,
 * warn left), else null. [requireOnHand] is true when the save sends a count (tracking starts or the
 * unit changes). A blank pack size or warn-left is allowed: the server defaults them.
 */
internal fun supplyFormError(f: SupplyFormFields, requireOnHand: Boolean): String? {
    if (blank(f.on_hand)) {
        if (requireOnHand) return SUPPLY_COPY.err_on_hand_required
    } else if (inRange(f.on_hand, MAX_QUANTITY) == null) {
        return SUPPLY_COPY.err_quantity
    }
    if (positiveUpTo(f.per_dose, MAX_PER_DOSE) == null) return SUPPLY_COPY.err_per_dose
    if (!blank(f.pack_size) && positiveUpTo(f.pack_size, MAX_QUANTITY) == null) return SUPPLY_COPY.err_pack_size
    val days = if (blank(f.warn_days)) null else inRange(f.warn_days, MAX_WARN_DAYS)
    if (days == null || days != Math.floor(days)) return SUPPLY_COPY.err_warn_days
    if (!blank(f.warn_left) && inRange(f.warn_left, MAX_QUANTITY) == null) return SUPPLY_COPY.err_warn_left
    return null
}

/** The refill / count dialog's amount check. A count may be 0; a refill must add something. */
internal fun stockQuantityError(kind: String, raw: String): String? =
    if (kind == "refill") {
        if (positiveUpTo(raw, MAX_QUANTITY) == null) SUPPLY_COPY.err_refill else null
    } else {
        if (inRange(raw, MAX_QUANTITY) == null) SUPPLY_COPY.err_quantity else null
    }

/** null last, as web's `+Infinity` (two nulls tie). Generic, so days compare as integers (no float cast). */
private fun <T : Comparable<T>> nullsLast(a: T?, b: T?): Int = when {
    a == null && b == null -> 0
    a == null -> 1
    b == null -> -1
    else -> a.compareTo(b)
}

/**
 * The "Running low" list: status low or out only; out first, then fewest days left (unknown last),
 * then least on hand (unknown last), then id (ordinal). Returns a new list.
 */
internal fun runningLow(items: List<SupplementOut>): List<SupplementOut> =
    items.filter { it.supply?.status == "low" || it.supply?.status == "out" }
        .sortedWith { a, b ->
            val sa = a.supply!!
            val sb = b.supply!!
            val out = (if (sb.status == "out") 1 else 0) - (if (sa.status == "out") 1 else 0)
            if (out != 0) return@sortedWith out
            val d = nullsLast(sa.days_left, sb.days_left)
            if (d != 0) return@sortedWith d
            val h = nullsLast(sa.on_hand, sb.on_hand)
            if (h != 0) return@sortedWith h
            a.id.compareTo(b.id)
        }

/** The Home "Running low" rows: [runningLow] order, each labelled [runningLowRowLabel] (web `runningLowRows`). */
internal fun runningLowRows(items: List<SupplementOut>): List<Pair<SupplementOut, String>> =
    runningLow(items).map { it to runningLowRowLabel(it.name, it.supply!!.lineInput()) }
