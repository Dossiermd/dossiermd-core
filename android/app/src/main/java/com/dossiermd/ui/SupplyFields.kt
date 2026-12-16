package com.dossiermd.ui

import androidx.compose.foundation.border
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.semantics.error
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.stateDescription
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.unit.dp
import com.dossiermd.data.SupplyIn
import com.dossiermd.data.SupplyOut

/*
 * The add/edit dialog's "Track supply" section
 * and the request it makes. Every quantity is the server's; this only collects settings.
 * TWIN: web components/SupplyFields.tsx ↔ iOS UI/SupplyFields.swift — the rules, word for word:
 *  - A new item, or one not tracked when the dialog opened, sends `supply` only while the switch is
 *    on, and then with `on_hand` (required to start tracking).
 *  - A tracked item sends `supply: null` when switched off, nothing while the unit and every setting
 *    still hold the VALUE it opened with ("1.0" is "1"; text typed and put back is no change), and
 *    otherwise ALL five settings (the object replaces what is stored).
 *  - `on_hand` opens on the current amount and is sent only when its value changed and it is not
 *    blank — or when the unit changes, which clears an unchanged count and needs a new one (422
 *    `supply_count_required`). An unchanged count that isn't needed is never checked: the server's
 *    amount can exceed what a person may type (a count plus refills).
 *  - The unit follows the item's form (`defaultSupplyUnit`) until the person picks one.
 *  - Scheduled items show the warn-days field, as-needed items warn-left; the hidden threshold is
 *    sent as the editor opened it (stored, else the default), so a stray edit there never counts.
 *  - Each field's error is `supplyFormError` over that field alone, the others valid.
 *  - A draft host hides the section; its editors then neither check nor send supply.
 */

private val SUPPLY_SETTINGS = listOf("per_dose", "pack_size", "warn_days", "warn_left")
private val SUPPLY_FIELD_ORDER = listOf("on_hand") + SUPPLY_SETTINGS
/** A new item's fields: one unit a dose, warn 7 days ahead; blanks take the server's defaults. */
private val NEW_SUPPLY_FIELDS = SupplyFormFields(on_hand = "", per_dose = "1", pack_size = "", warn_days = "7", warn_left = "")
/** Values every check accepts, so one field can be checked on its own. */
private val VALID_SUPPLY_FIELDS = SupplyFormFields(on_hand = "0", per_dose = "1", pack_size = "", warn_days = "0", warn_left = "")
/** The server's default warn-left when none is given: this many doses. */
private const val WARN_LEFT_DOSES = 5

private operator fun SupplyFormFields.get(key: String): String = when (key) {
    "on_hand" -> on_hand
    "per_dose" -> per_dose
    "pack_size" -> pack_size
    "warn_days" -> warn_days
    "warn_left" -> warn_left
    else -> error("Unknown supply field $key")
}

private fun SupplyFormFields.with(key: String, value: String): SupplyFormFields = when (key) {
    "on_hand" -> copy(on_hand = value)
    "per_dose" -> copy(per_dose = value)
    "pack_size" -> copy(pack_size = value)
    "warn_days" -> copy(warn_days = value)
    "warn_left" -> copy(warn_left = value)
    else -> error("Unknown supply field $key")
}

/** The stored supply the editor opened on. */
internal data class SupplyOpened(val unit: String, val fields: SupplyFormFields)

internal data class SupplyDraft(
    /** The "Track how much I have" switch. */
    val track: Boolean,
    /** Null: follow the item's form until the person picks a unit. */
    val unit: String?,
    val fields: SupplyFormFields,
    /** The stored supply the editor opened on (a tracked item), else null. */
    val opened: SupplyOpened?,
)

/** What the request does with supply: leave it out (unchanged / untracked), stop tracking (an
 *  explicit JSON null), or send this object (web: undefined / null / object). */
internal sealed interface SupplyBody {
    data object Omit : SupplyBody
    data object Stop : SupplyBody
    data class Track(val supply: SupplyIn) : SupplyBody
}

private fun decimal(n: Double?): String = n?.let { formatDecimalInput(it) } ?: ""

/** The section as it opens: on a tracked item's stored settings and current amount, else off. */
internal fun supplyDraft(supply: SupplyOut?): SupplyDraft {
    if (supply == null) return SupplyDraft(track = false, unit = null, fields = NEW_SUPPLY_FIELDS, opened = null)
    val fields = SupplyFormFields(
        on_hand = decimal(supply.on_hand),
        per_dose = decimal(supply.per_dose),
        pack_size = decimal(supply.pack_size),
        warn_days = supply.warn_days.toString(),
        warn_left = decimal(supply.warn_left),
    )
    return SupplyDraft(track = true, unit = supply.unit, fields = fields, opened = SupplyOpened(supply.unit, fields))
}

private fun unitOf(d: SupplyDraft, form: String?): String = d.unit ?: defaultSupplyUnit(form)

/** A count is needed to start tracking, or when the unit changes. */
private fun needsCount(d: SupplyDraft, form: String?): Boolean = d.opened == null || unitOf(d, form) != d.opened.unit


/** Two field texts hold the same value: the same number, or (when either is no number) the same text. */
private fun sameValue(a: String, b: String): Boolean {
    val x = parseNumber(a)
    val y = parseNumber(b)
    return if (x != null && y != null) x == y else a.jsTrim() == b.jsTrim()
}

/** The count's value differs from the one the editor opened on (always, for a new item). */
private fun countChanged(d: SupplyDraft): Boolean = d.opened == null || !sameValue(d.fields.on_hand, d.opened.fields.on_hand)

/** The fields as sent: the threshold the pattern hides keeps what the editor opened on. */
private fun sentFields(d: SupplyDraft, asNeeded: Boolean): SupplyFormFields {
    val base = d.opened?.fields ?: NEW_SUPPLY_FIELDS
    return if (asNeeded) d.fields.copy(warn_days = base.warn_days) else d.fields.copy(warn_left = base.warn_left)
}

/** Each field's own problem while tracking is on (none while it is off), keyed by field name. */
internal fun supplyFieldErrors(d: SupplyDraft, form: String?, asNeeded: Boolean): Map<String, String> {
    if (!d.track) return emptyMap()
    val fields = sentFields(d, asNeeded)
    val required = needsCount(d, form)
    val out = linkedMapOf<String, String>()
    for (key in SUPPLY_FIELD_ORDER) {
        // An unchanged count that isn't needed is not sent, so it is not checked either.
        if (key == "on_hand" && !required && !countChanged(d)) continue
        supplyFormError(VALID_SUPPLY_FIELDS.with(key, fields[key]), key == "on_hand" && required)?.let { out[key] = it }
    }
    return out
}

/** Whether the section blocks Save. A hidden section (a draft host's editor) never does —
 *  the caller does not ask then. */
internal fun supplyBlocksSave(d: SupplyDraft, form: String?, asNeeded: Boolean): Boolean =
    supplyFieldErrors(d, form, asNeeded).isNotEmpty()

private fun optional(raw: String): Double? = if (raw.jsTrim().isEmpty()) null else parseNumber(raw)

/** The request's `supply`. */
internal fun supplyBody(d: SupplyDraft, form: String?, asNeeded: Boolean): SupplyBody {
    if (!d.track) return if (d.opened != null) SupplyBody.Stop else SupplyBody.Omit
    val unit = unitOf(d, form)
    val fields = sentFields(d, asNeeded)
    val opened = d.opened
    if (opened != null && unit == opened.unit && !countChanged(d) && SUPPLY_SETTINGS.all { sameValue(fields[it], opened.fields[it]) }) {
        return SupplyBody.Omit
    }
    val count = (needsCount(d, form) || countChanged(d)) && fields.on_hand.jsTrim().isNotEmpty()
    return SupplyBody.Track(
        SupplyIn(
            unit = unit,
            per_dose = parseNumber(fields.per_dose) ?: 0.0,
            pack_size = optional(fields.pack_size),
            warn_days = parseNumber(fields.warn_days)?.toInt() ?: 0,
            warn_left = optional(fields.warn_left),
            on_hand = if (count) parseNumber(fields.on_hand) ?: 0.0 else null,
        ),
    )
}

/** The section after a unit pick: a new unit needs a new count, so an amount still holding the
 *  value the editor opened on (in the old unit) is cleared; a changed amount stays. */
internal fun withSupplyUnit(d: SupplyDraft, next: String): SupplyDraft {
    val clear = d.opened != null && next != d.opened.unit && !countChanged(d)
    return d.copy(unit = next, fields = if (clear) d.fields.copy(on_hand = "") else d.fields)
}

/** The warn-days label's number: what is typed when it is a whole number of days, else the opened value. */
private fun warnDaysShown(d: SupplyDraft): Int {
    val n = parseNumber(d.fields.warn_days)
    if (n != null && n == Math.floor(n) && n >= 0 && n <= 90) return n.toInt()
    return parseNumber((d.opened?.fields ?: NEW_SUPPLY_FIELDS).warn_days)?.toInt() ?: 0
}

/** The collapsible section: switch, count, unit, per dose, refill size, the pattern's threshold.
 *  Open by default only when the item is tracked. */
@Composable
internal fun SupplyFields(
    value: SupplyDraft,
    onChange: (SupplyDraft) -> Unit,
    /** The item's form, which suggests the unit until one is picked. */
    form: String?,
    asNeeded: Boolean,
    enabled: Boolean = true,
) {
    var open by remember { mutableStateOf(value.track) }
    val errors = supplyFieldErrors(value, form, asNeeded)
    fun set(key: String): (String) -> Unit = { raw -> onChange(value.copy(fields = value.fields.with(key, raw))) }
    // A disclosure: TalkBack hears whether it is open (web: Disclosure's aria-expanded).
    TextButton(
        onClick = { open = !open },
        enabled = enabled,
        modifier = Modifier.semantics { stateDescription = if (open) "Expanded" else "Collapsed" },
    ) { Text(SUPPLY_COPY.section_title) }
    if (!open) return
    Column(
        Modifier.fillMaxWidth()
            .border(1.dp, MaterialTheme.colorScheme.outlineVariant, RoundedCornerShape(8.dp))
            .padding(12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        ToggleRow(SUPPLY_COPY.switch_label, value.track, enabled = enabled) { onChange(value.copy(track = it)) }
        if (value.track) {
            DecimalField(
                value = value.fields.on_hand, label = SUPPLY_COPY.field_on_hand, onChange = { raw, _ -> set("on_hand")(raw) },
                enabled = enabled, error = errors["on_hand"], modifier = Modifier.fillMaxWidth(),
            )
            Text(SUPPLY_COPY.field_unit, style = MaterialTheme.typography.labelMedium)
            ChipRow(
                options = SUPPLY_UNITS.map { it to unitLabel(it, 2.0) },
                selected = unitOf(value, form),
                enabled = enabled,
            ) { onChange(withSupplyUnit(value, it)) }
            val perDose: @Composable (Modifier) -> Unit = { m ->
                DecimalField(value = value.fields.per_dose, label = SUPPLY_COPY.field_per_dose, onChange = { raw, _ -> set("per_dose")(raw) },
                    enabled = enabled, error = errors["per_dose"], showHint = false, modifier = m)
            }
            val packSize: @Composable (Modifier) -> Unit = { m ->
                DecimalField(value = value.fields.pack_size, label = SUPPLY_COPY.field_pack_size, onChange = { raw, _ -> set("pack_size")(raw) },
                    enabled = enabled, error = errors["pack_size"], showHint = false, modifier = m)
            }
            // Side by side as on web, stacked once large text would squeeze both labels.
            if (LocalDensity.current.fontScale > 1.3f) {
                perDose(Modifier.fillMaxWidth()); packSize(Modifier.fillMaxWidth())
            } else Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                perDose(Modifier.weight(1f)); packSize(Modifier.weight(1f))
            }
            if (asNeeded) {
                val dose = parseNumber(value.fields.per_dose)
                DecimalField(
                    value = value.fields.warn_left, label = SUPPLY_COPY.field_warn_left, onChange = { raw, _ -> set("warn_left")(raw) },
                    enabled = enabled, error = errors["warn_left"], showHint = false, modifier = Modifier.fillMaxWidth(),
                    // The server's default: five doses' worth.
                    placeholder = dose?.takeIf { it > 0 }?.let { formatQuantity(WARN_LEFT_DOSES * it) },
                )
            } else {
                val label = warnDaysLabel(warnDaysShown(value))
                val problem = errors["warn_days"]
                OutlinedTextField(
                    value = value.fields.warn_days,
                    onValueChange = set("warn_days"),
                    enabled = enabled,
                    label = { Text(label) },
                    singleLine = true,
                    isError = problem != null,
                    supportingText = problem?.let { { Text(it) } },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                    modifier = Modifier.fillMaxWidth().semantics { if (problem != null) error(problem) },
                )
            }
        }
        MutedText(SUPPLY_COPY.settings_hint)
    }
}
