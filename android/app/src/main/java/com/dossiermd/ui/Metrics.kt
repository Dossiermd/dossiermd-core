package com.dossiermd.ui

import android.content.Context
import com.dossiermd.data.AppGson
import com.dossiermd.data.MetricRangeOut
import com.dossiermd.data.ResolvedRangeOut

/**
 * Canonical metric + source metadata, shared by every screen that logs or shows a
 * reading (Vitals, person measurements, the reminder logging form). One source of
 * truth so the web and Android stay in lockstep and pages never drift.
 */

// metric -> default unit; manual-entry options (subset with first-class types).
val METRIC_OPTIONS = listOf(
    "weight" to "kg",
    "height" to "cm",
    "blood_pressure" to "mmHg",
    "heart_rate" to "bpm",
    "blood_glucose" to "mmol/L",
    "temperature" to "°C",
    "oxygen_saturation" to "%",
    "respiratory_rate" to "/min",
    "steps" to "steps",
    // Wearable-derived, but manually loggable (a chest-strap app reading, a lab VO2 test) —
    // and being here is what gives defaultUnit() a unit for them, matching web's metricUnit.
    "hrv" to "ms",
    "hrv_sdnn" to "ms",
    "resting_heart_rate" to "bpm",
    "vo2max" to "mL/kg/min",
    "calories_burned" to "kcal",
    "active_calories" to "kcal",
    "cigarettes" to "/day",
    "alcohol_units" to "units",
    "screen_time" to "min",
    "waist" to "cm",
    "hip" to "cm",
    "peak_flow" to "L/min",
    "inr" to "",
)

/** The default (canonical) unit for a metric. Temperature defaults to the user's preferred
 *  °C/°F (mirrors the web `defaultUnit`). */
fun defaultUnit(metric: String): String =
    if (metric == "temperature") tempUnitLabel()
    else MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit ?: ""

// metric -> display label (mirrors the web METRICS labels in lib/schedule.ts).
val METRIC_LABELS = linkedMapOf(
    "weight" to "Weight",
    "height" to "Height",
    "bmi" to "BMI",
    "blood_pressure" to "Blood pressure",
    "heart_rate" to "Heart rate",
    "blood_glucose" to "Blood glucose",
    "temperature" to "Temperature",
    "oxygen_saturation" to "Oxygen saturation",
    "respiratory_rate" to "Respiratory rate",
    "waist" to "Waist",
    "hip" to "Hip",
    "head_circumference" to "Head circumference",
    "peak_flow" to "Peak flow",
    "inr" to "INR",
    "steps" to "Steps",
    // Wearable-derived. HRV is split by method (RMSSD vs SDNN) because the two are
    // numerically different — see the MetricType comment in app/models/measurement.py.
    "hrv" to "HRV (RMSSD)",
    "hrv_sdnn" to "HRV (SDNN)",
    "resting_heart_rate" to "Resting heart rate",
    "vo2max" to "VO₂ max",
    "calories_burned" to "Calories burned",
    "active_calories" to "Active calories",
    "cigarettes" to "Cigarettes",
    "alcohol_units" to "Alcohol",
    "screen_time" to "Screen time",
)

/**
 * Custom-metric names that are now first-class metric types. Connectors and importers wrote
 * these as `other:<name>` before the promotion, so a person's history spans both spellings
 * until an earlier migration relabels the rows. Normalising the SERIES KEY folds them into one
 * chart immediately, so correctness never depends on the migration having run.
 *
 * Twin: web `lib/schedule.ts PROMOTED_CUSTOM_METRICS` ↔ iOS `Metrics.swift`.
 */
val PROMOTED_CUSTOM_METRICS = mapOf(
    "hrv" to "hrv",
    "hrv_rmssd" to "hrv",
    "hrv_sdnn" to "hrv_sdnn",
    "resting_heart_rate" to "resting_heart_rate",
    "vo2max" to "vo2max",
    "vo2_max" to "vo2max",
    "calories_burned" to "calories_burned",
    "active_calories" to "active_calories",
)

/** The first-class metric a legacy `other:<name>` series now belongs to, or null if it stays
 *  custom. Twin: web `promotedMetricFor`. */
fun promotedMetricFor(customMetric: String?): String? =
    customMetric?.trim()?.lowercase()?.let { PROMOTED_CUSTOM_METRICS[it] }

/** Friendly label for a metric type. */
fun metricLabel(metric: String): String =
    METRIC_LABELS[metric] ?: metric.replace('_', ' ').replaceFirstChar { it.uppercase() }

/**
 * Tokens in a custom metric name that must keep their canonical casing when the name is
 * humanised ("hrv" → "HRV", "spo2" → "SpO2"). Keyed by the UPPERCASED token. Deliberately
 * short and obvious — anything unlisted is simply lower-cased.
 * Twin: web `lib/schedule.ts METRIC_ACRONYMS` ↔ iOS `Metrics.swift METRIC_ACRONYMS`.
 */
val METRIC_ACRONYMS = mapOf(
    "HRV" to "HRV",
    "SDNN" to "SDNN",
    "RMSSD" to "RMSSD",
    "BBT" to "BBT",
    "SPO2" to "SpO2",
    "BMI" to "BMI",
    "BMR" to "BMR",
    "BP" to "BP",
    "VO2" to "VO2",
    "VO2MAX" to "VO2 max",
    "LDL" to "LDL",
    "HDL" to "HDL",
)

private val CUSTOM_NAME_SPLIT_RE = Regex("[\\s_-]+")

/**
 * Human label for a *custom* ("other") metric name. Connectors, importers and the demo
 * seeder write machine keys into `custom_metric` ("resting_heart_rate", "hrv", "hydration")
 * and every surface used to render them verbatim.
 *
 * A name that LOOKS machine-generated — it contains an underscore/hyphen, or it is a single
 * all-lowercase token — is humanised: separators → spaces, whitespace collapsed, sentence
 * case, with the acronyms above kept in their canonical casing. Anything else (a name the
 * user typed: "Morning mood", "BBT", "Orthostatic ΔHR") is returned unchanged, so we never
 * destroy casing someone chose deliberately.
 * Twin: web `lib/schedule.ts customMetricLabel` ↔ iOS `Metrics.swift customMetricLabel`.
 */
fun customMetricLabel(name: String): String {
    val raw = name.trim()
    if (raw.isEmpty()) return name
    val machineish = raw.contains('_') || raw.contains('-') ||
        (!raw.any { it.isWhitespace() } && raw == raw.lowercase())
    if (!machineish) return raw
    val words = raw.split(CUSTOM_NAME_SPLIT_RE).filter { it.isNotEmpty() }
    if (words.isEmpty()) return raw
    val out = words.map { METRIC_ACRONYMS[it.uppercase()] ?: it.lowercase() }.toMutableList()
    out[0] = out[0].replaceFirstChar { it.uppercase() }
    return out.joinToString(" ")
}

/** Human label for a series key (handles the `other:<name>` form). Twin: web `seriesLabel`. */
fun seriesLabel(key: String): String =
    if (key.startsWith("other:")) customMetricLabel(key.removePrefix("other:")) else metricLabel(key)

/** A series chart's Y-axis title: "Weight (kg)", or the bare label for a unitless custom metric —
 *  which used to get NO axis title at all (the chart fell back to the unit). An empty unit is no
 *  unit, so it never renders "Mood ()". Twin: iOS `UI/Metrics.swift` seriesAxisTitle (web builds
 *  the same string inline in MeasurementsPage/MeasurementsCard). */
fun seriesAxisTitle(key: String, unit: String?): String =
    if (unit.isNullOrEmpty()) seriesLabel(key) else "${seriesLabel(key)} ($unit)"

/**
 * A *typical* adult reference band for a metric, for the chart's shaded "normal" band.
 * General guidance (not personalised), unit-aware where it matters. Returns null when
 * there's no broadly-applicable range. Mirror of the web `metricNormalRange`
 * (web/src/lib/schedule.ts) — keep both in sync.
 */
// TWIN: general reference conversions ↔ app/services/measurement_policy.py; web schedule.ts; Android/iOS Metrics.
fun metricNormalRange(metric: String, unit: String?): Pair<Double, Double>? {
    val band = mapOf("blood_pressure" to (90.0 to 120.0), "heart_rate" to (60.0 to 100.0), "oxygen_saturation" to (95.0 to 100.0), "respiratory_rate" to (12.0 to 20.0), "bmi" to (18.5 to 24.9), "blood_glucose" to (3.9 to 7.8), "temperature" to (36.1 to 37.2), "inr" to (2.0 to 3.0), "resting_heart_rate" to (50.0 to 90.0))[metric] ?: return null
    val canonical = MEASUREMENT_REGISTRY_V1[metric]?.canonical_unit ?: return null
    return (metricValueOrNull(metric, band.first, canonical, unit) ?: return null) to (metricValueOrNull(metric, band.second, canonical, unit) ?: return null)
}

/**
 * The typical band for a paired metric's SECOND value (blood-pressure diastolic).
 *
 * [metricNormalRange] returns the SYSTOLIC band for blood pressure — its own comment says so.
 * Shading that single band across a plot that draws BOTH series put every normal diastolic
 * (~80) below the "typical range". Null for every metric
 * that isn't paired.
 *
 * TWIN: web `metricNormalRange2` (web/src/lib/schedule.ts), iOS `UI/Metrics.swift`.
 */
fun metricNormalRange2(metric: String, unit: String?): Pair<Double, Double>? {
    if (metric != "blood_pressure") return null
    return (metricValueOrNull(metric,60.0,"mmHg",unit) ?: return null) to (metricValueOrNull(metric,80.0,"mmHg",unit) ?: return null)
}

// Custom ("other") metric names whose value is a tally where MORE is better / less is better.
private val HIGHER_BETTER_NAME_RE =
    Regex("\\b(step|distance|calorie|kcal|energy|active|move|floor|flight|sleep|water|hydration|fluid|exercise)", RegexOption.IGNORE_CASE)
private val LOWER_BETTER_NAME_RE = Regex("\\b(resting|sedentary|stress)", RegexOption.IGNORE_CASE)

/** Which way is "good" for a metric — so a trend pill colours by SEMANTICS, not just direction
 *  (more steps/calories is good; a lower resting HR is good). Context-dependent / band-judged
 *  metrics are "neutral" (blue). Twin: web `schedule.ts` `metricGoodDirection` — keep identical. */
fun metricGoodDirection(metric: String, customMetric: String?): String = when (metric) {
    // hrv/vo2max: higher is better recovery/fitness. Calorie tallies follow steps.
    "steps", "oxygen_saturation", "peak_flow", "hrv", "hrv_sdnn", "vo2max",
    "calories_burned", "active_calories" -> "higher"
    // A falling resting HR is the classic fitness adaptation.
    "resting_heart_rate",
    "heart_rate", "blood_pressure", "waist", "hip", "cigarettes", "alcohol_units" -> "lower"
    "other" -> when {
        customMetric != null && HIGHER_BETTER_NAME_RE.containsMatchIn(customMetric) -> "higher"
        customMetric != null && LOWER_BETTER_NAME_RE.containsMatchIn(customMetric) -> "lower"
        else -> "neutral"
    }
    else -> "neutral"
}

/** Tone for a trend pill: good direction → "good"; opposite → "bad"; steady/neutral → "neutral".
 *  Twin: web `schedule.ts` `trendTone`. */
fun trendTone(dir: String, trend: String): String {
    if (trend == "steady" || dir == "neutral") return "neutral"
    return if ((trend == "up") == (dir == "higher")) "good" else "bad"
}

// Count/cumulative metrics — steps, plus custom metrics whose name is a daily tally
// (calories burned, active energy/minutes, distance, flights/floors). Shown as per-day
// totals (bars), not a line with a "normal range". Twin: web lib/schedule.ts
// isCumulativeMetric ↔ iOS UI/Metrics.swift isCumulativeMetric — keep the pattern identical.
//
// "energy" alone is NOT a tally: a self-rated energy level (the check-in card's 0–10 scale,
// logged beside mood and stress) is a continuous score, and summing it charted "energy 7" for a
// day rated 3 and 4. Only a qualified name is kilocalories: active/total/basal/resting energy, or
// energy burned/expended.
private val CUMULATIVE_NAME_RE = Regex(
    "\\b(calorie|kcal|(?:active|total|basal|resting)[\\s_-]*energy|energy[\\s_-]*(?:burn|expend)|" +
        "active\\s*min|move|distance|flight|floor|step|water|hydration|fluid)\\w*",
    RegexOption.IGNORE_CASE,
)

fun isCumulativeMetric(metric: String, customMetric: String?): Boolean = when {
    metric == "steps" || metric == "calories_burned" || metric == "active_calories" -> true
    metric == "other" && customMetric != null -> CUMULATIVE_NAME_RE.containsMatchIn(customMetric)
    else -> false
}

/**
 * The numbers a chart may shade — only AVAILABLE edges of a delivered policy, never an
 * unavailable or absent one. TWIN: web `schedule.ts drawableBand` ↔ iOS `UI/Metrics.swift`.
 */
data class DrawableBand(
    val low: Double? = null,
    val high: Double? = null,
    val target: Double? = null,
    val value2Low: Double? = null,
    val value2High: Double? = null,
)

fun drawableBand(range: ResolvedRangeOut?): DrawableBand {
    if (range == null) return DrawableBand()
    fun pick(v: Double?, state: String) = if (state == "available") v else null
    return DrawableBand(
        pick(range.low, range.states.low), pick(range.high, range.states.high), pick(range.target, range.states.target),
        pick(range.value2_low, range.states.value2_low), pick(range.value2_high, range.states.value2_high),
    )
}

/** The person's override for a series (metric + custom name), if one is set. */
fun findRangeOverride(
    overrides: List<MetricRangeOut>?,
    metric: String,
    customMetric: String?,
): MetricRangeOut? =
    overrides?.firstOrNull {
        it.metric_type == metric &&
            (metric != "other" || (it.custom_metric ?: "") == (customMetric ?: ""))
    }

/**
 * A DISPLAY-ONLY projection of the server-resolved range delivered with a complete
 * summary (`resolved_range`) into [displayUnit]. Keeps states, sources, label and
 * inclusivity; never reads overrides, metric defaults or condition records; null when there is
 * no delivered range or a supplied edge cannot be shown. Resolution happens only on the server.
 *
 * TWIN: web `schedule.ts effectiveRange` ↔ iOS `UI/Metrics.swift effectiveRange`.
 */
fun effectiveRange(range: ResolvedRangeOut?, metric: String, displayUnit: String?): ResolvedRangeOut? {
    if (range == null) return null
    val to = displayUnit ?: range.unit
    if (metric == "other" || to == null || to == range.unit) return range
    var failed = false
    fun edge(v: Double?): Double? = v?.let { metricValueOrNull(metric, it, range.unit, to) ?: run { failed = true; null } }
    val out = range.copy(unit = to, low = edge(range.low), high = edge(range.high), target = edge(range.target),
        value2_low = edge(range.value2_low), value2_high = edge(range.value2_high))
    return if (failed) null else out
}

/**
 * The ONE classifier over SERVER-RESOLVED canonical bands, states and inclusivity behind
 * every BP tile/table/recent/person/data/report/widget status and every capture comparison. High
 * wins a split; an absent BP partner never means Normal; an unavailable or inverted edge gives no
 * verdict. A missing policy gives null (unavailable), never a general fallback. Values must
 * already be in `band.unit`.
 *
 * TWIN: web `lib/schedule.ts bpBandStatus` ↔ iOS `UI/Metrics.swift bpBandStatus`; Python
 * authority app/services/measurement_policy.py classify_range.
 */
fun bpBandStatus(sys: Double, dia: Double?, band: ResolvedRangeOut?): String? =
    band?.let { classifyRange(sys, dia, it, paired = true) }

/**
 * A blood pressure entered with the diastolic at or above the systolic — almost always the two
 * fields swapped. A SOFT confirmation, never a rejection. Twin: web/iOS `looksSwapped`.
 */
fun looksSwapped(sys: Double, dia: Double): Boolean = sys > 0 && dia >= sys

/** Largest plausible per-day change per metric (fraction of previous value + absolute floor).
 *  Twin: web/iOS `MAX_JUMP`. */
private val MAX_JUMP = mapOf(
    "weight" to Pair(0.02, 3.0),
    "height" to Pair(0.01, 5.0),
    "head_circumference" to Pair(0.02, 3.0),
)

/**
 * Is the move from [prev] to [next] (canonical unit, [days] apart) larger than that metric's
 * plausible change? Drives a SOFT confirmation, never a rejection. Metrics with no
 * table entry never flag. Twin: web/iOS `bigJump`.
 */
fun bigJump(metric: String, prev: Double, next: Double, days: Int): Boolean {
    val rule = MAX_JUMP[metric] ?: return false
    val allowed = maxOf(rule.second, kotlin.math.abs(prev) * rule.first * maxOf(days, 1))
    return kotlin.math.abs(next - prev) > allowed
}

private data class AltUnits(val canonical: String, val units: List<String>)

private val ALT_UNITS = mapOf(
    "weight" to AltUnits("kg", listOf("kg", "lb", "st")),
    "height" to AltUnits("cm", listOf("cm", "in", "ft", "m")),
    "waist" to AltUnits("cm", listOf("cm", "in")),
    "hip" to AltUnits("cm", listOf("cm", "in")),
    "head_circumference" to AltUnits("cm", listOf("cm", "in")),
)

/**
 * "Did you mean <value> <other unit>?" — when the number typed would be a big jump from the
 * previous reading in the current unit, but reading it in an alternate unit lands right by the
 * previous value (the 181-lb-typed-as-kg case). Twin: web/iOS `altUnitHint`.
 */
fun altUnitHint(metric: String, value: Double, unit: String?, prevCanonical: Double): Pair<Double, String>? {
    val alt = ALT_UNITS[metric] ?: return null
    if (!value.isFinite() || !prevCanonical.isFinite()) return null
    val cur = unit ?: alt.canonical
    val asEntered = metricValueOrNull(metric,value,cur,alt.canonical) ?: return null
    if (!bigJump(metric, prevCanonical, asEntered, 0)) return null
    for (u in alt.units) {
        if (u == cur) continue
        val asAlt = metricValueOrNull(metric,value,u,alt.canonical) ?: continue
        if (!bigJump(metric, prevCanonical, asAlt, 0)) return Pair(value, u)
    }
    return null
}

/** Whether [metric] has a big-jump rule at all — gates the log dialog's previous-reading fetch, so
 *  BP, glucose and the rest cost no request. Twin: web `hasJumpRule` (lib/measurementBounds.ts) ↔
 *  iOS `UI/Metrics.swift hasJumpRule`. */
fun hasJumpRule(metric: String): Boolean = MAX_JUMP.containsKey(metric)

/**
 * The log dialog's soft confirm against the series' OWN previous reading, or null.
 * A unit slip ("Did you mean 181 lb?") is offered whatever the elapsed time — a number that lands
 * by the previous reading in another unit is a slip however old that reading is; otherwise the
 * plain confirm fires only when the move exceeds what [bigJump] allows over the days between them.
 * Values compare in the metric's canonical unit (kg / cm). Twin: web `bigJumpNote`
 * (lib/measurementBounds.ts) ↔ iOS `UI/Metrics.swift bigJumpNote` — keep the copy byte-identical.
 */
fun bigJumpNote(
    metric: String,
    value: Double,
    unit: String?,
    prevValue: Double,
    prevUnit: String?,
    prevAtMs: Long,
    atMs: Long,
): String? {
    if (!hasJumpRule(metric)) return null
    val alt = ALT_UNITS[metric] ?: return null
    if (!value.isFinite() || !prevValue.isFinite()) return null
    val prevC = metricValueOrNull(metric,prevValue,prevUnit,alt.canonical) ?: return null
    val nextC = metricValueOrNull(metric,value,unit,alt.canonical) ?: return null
    altUnitHint(metric, value, unit, prevC)?.let { (v, u) ->
        return "That's a big change from your last reading. Did you mean ${trim(v)} $u?"
    }
    val days = (kotlin.math.abs(atMs - prevAtMs) / 86_400_000L).toInt()
    return if (bigJump(metric, prevC, nextC, days)) {
        "That's a big change from your last reading. Save it if it's right."
    } else {
        null
    }
}

/** Optional range drafts may be blank; invalid text must never clear a stored bound.
 * Twin: web lib/measurementBounds.ts ↔ iOS UI/Metrics.swift rangeFieldError/rangeBandError. */
fun rangeFieldError(value: String): String? =
    if (value.trim { it in DECIMAL_WHITESPACE }.isNotEmpty() && parseNumber(value) == null) DECIMAL_HINT else null

/** Reject invalid drafts before inverted bands; equal ends are allowed. Keep twin copy identical. */
fun rangeBandError(paired: Boolean, low: String, high: String, v2Low: String, v2High: String, target: String = ""): String? {
    val fields = if (paired) listOf(low, high, target, v2Low, v2High) else listOf(low, high, target)
    if (fields.any { rangeFieldError(it) != null }) return DECIMAL_HINT
    fun inverted(a: String, b: String): Boolean {
        val lo = parseNumber(a) ?: return false
        val hi = parseNumber(b) ?: return false
        return lo > hi
    }
    return when {
        inverted(low, high) ->
            if (paired) "Systolic low must be less than systolic high."
            else "The low value must be less than the high value."
        paired && inverted(v2Low, v2High) -> "Diastolic low must be less than diastolic high."
        else -> null
    }
}

/** Whether a metric series is pinned into the sparklines. Twin: web `isMetricFavorite`. */
fun isMetricFavorite(overrides: List<MetricRangeOut>?, metric: String, customMetric: String?): Boolean =
    findRangeOverride(overrides, metric, customMetric)?.favorite == true

// Checked measurement conversion: unsupported pairs never become numeric identities.
// Registry/evaluator ↔ Python measurement_units.py ↔ web units.ts ↔ Android/iOS Metrics.
// Fixtures: tests/fixtures/measurement_registry_v1.json, clinical_correctness.json.
// MEASUREMENT_REGISTRY_V1_JSON_BEGIN
val MEASUREMENT_REGISTRY_V1_JSON = """
{
  "registry_version": 1,
  "metrics": {
    "weight": {
      "canonical_unit": "kg",
      "dimension": "mass",
      "allowed_units": [
        "kg",
        "lb",
        "st",
        "g"
      ],
      "aliases": {
        "kg": "kg",
        "kgs": "kg",
        "kilo": "kg",
        "kilos": "kg",
        "kilogram": "kg",
        "kilograms": "kg",
        "kilogramme": "kg",
        "kilogrammes": "kg",
        "lb": "lb",
        "lbs": "lb",
        "pound": "lb",
        "pounds": "lb",
        "st": "st",
        "stone": "st",
        "stones": "st",
        "g": "g",
        "gram": "g",
        "grams": "g"
      },
      "scale_offset": {
        "kg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "lb": {
          "scale": 0.45359237,
          "offset": 0.0
        },
        "st": {
          "scale": 6.35029318,
          "offset": 0.0
        },
        "g": {
          "scale": 0.001,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.2,
        "hard_max": 650.0,
        "soft_min": 2.0,
        "soft_max": 300.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "height": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 280.0,
        "soft_min": 40.0,
        "soft_max": 230.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "waist": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hip": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 300.0,
        "soft_min": 40.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "head_circumference": {
      "canonical_unit": "cm",
      "dimension": "length",
      "allowed_units": [
        "cm",
        "m",
        "mm",
        "in",
        "ft"
      ],
      "aliases": {
        "cm": "cm",
        "centimeter": "cm",
        "centimeters": "cm",
        "centimetre": "cm",
        "centimetres": "cm",
        "m": "m",
        "meter": "m",
        "meters": "m",
        "metre": "m",
        "metres": "m",
        "in": "in",
        "inch": "in",
        "inches": "in",
        "\"": "in",
        "ft": "ft",
        "foot": "ft",
        "feet": "ft",
        "'": "ft",
        "mm": "mm",
        "millimetre": "mm",
        "millimeter": "mm"
      },
      "scale_offset": {
        "cm": {
          "scale": 1.0,
          "offset": 0.0
        },
        "m": {
          "scale": 100,
          "offset": 0.0
        },
        "mm": {
          "scale": 0.1,
          "offset": 0.0
        },
        "in": {
          "scale": 2.54,
          "offset": 0.0
        },
        "ft": {
          "scale": 30.48,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 80.0,
        "soft_min": 30.0,
        "soft_max": 65.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "bmi": {
      "canonical_unit": "kg/m²",
      "dimension": "bmi",
      "allowed_units": [
        "kg/m²"
      ],
      "aliases": {
        "kg/m²": "kg/m²",
        "kg/m2": "kg/m²",
        "kg/m^2": "kg/m²"
      },
      "scale_offset": {
        "kg/m²": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 200.0,
        "soft_min": 12.0,
        "soft_max": 70.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_pressure": {
      "canonical_unit": "mmHg",
      "dimension": "pressure",
      "allowed_units": [
        "mmHg",
        "kPa"
      ],
      "aliases": {
        "mmhg": "mmHg",
        "mm hg": "mmHg",
        "kpa": "kPa"
      },
      "scale_offset": {
        "mmHg": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kPa": {
          "scale": 7.50062,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 320.0,
        "soft_min": 80.0,
        "soft_max": 200.0,
        "value2_hard_min": 10.0,
        "value2_hard_max": 220.0
      }
    },
    "heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 300.0,
        "soft_min": 35.0,
        "soft_max": 200.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "resting_heart_rate": {
      "canonical_unit": "bpm",
      "dimension": "heart_rate",
      "allowed_units": [
        "bpm"
      ],
      "aliases": {
        "bpm": "bpm",
        "beats/min": "bpm",
        "beats per minute": "bpm"
      },
      "scale_offset": {
        "bpm": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 10.0,
        "hard_max": 250.0,
        "soft_min": 35.0,
        "soft_max": 120.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "blood_glucose": {
      "canonical_unit": "mmol/L",
      "dimension": "glucose",
      "allowed_units": [
        "mmol/L",
        "mg/dL"
      ],
      "aliases": {
        "mmol/l": "mmol/L",
        "mmoll": "mmol/L",
        "mmol per l": "mmol/L",
        "mmol/litre": "mmol/L",
        "mg/dl": "mg/dL",
        "mgdl": "mg/dL",
        "mg/dl.": "mg/dL",
        "mg per dl": "mg/dL"
      },
      "scale_offset": {
        "mmol/L": {
          "scale": 1.0,
          "offset": 0.0
        },
        "mg/dL": {
          "scale": 0.0554994394556615,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 60.0,
        "soft_min": 3.0,
        "soft_max": 20.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "temperature": {
      "canonical_unit": "°C",
      "dimension": "temperature",
      "allowed_units": [
        "°C",
        "°F"
      ],
      "aliases": {
        "°c": "°C",
        "c": "°C",
        "celsius": "°C",
        "centigrade": "°C",
        "degc": "°C",
        "deg c": "°C",
        "°celsius": "°C",
        "°f": "°F",
        "f": "°F",
        "fahrenheit": "°F",
        "degf": "°F",
        "deg f": "°F"
      },
      "scale_offset": {
        "°C": {
          "scale": 1.0,
          "offset": 0.0
        },
        "°F": {
          "scale": 0.5555555555555556,
          "offset": -17.77777777777778
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 46.0,
        "soft_min": 35.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "oxygen_saturation": {
      "canonical_unit": "%",
      "dimension": "percentage",
      "allowed_units": [
        "%"
      ],
      "aliases": {
        "%": "%",
        "percent": "%",
        "pct": "%"
      },
      "scale_offset": {
        "%": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 30.0,
        "hard_max": 100.0,
        "soft_min": 90.0,
        "soft_max": 100.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "respiratory_rate": {
      "canonical_unit": "/min",
      "dimension": "respiratory_rate",
      "allowed_units": [
        "/min"
      ],
      "aliases": {
        "/min": "/min"
      },
      "scale_offset": {
        "/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 2.0,
        "hard_max": 90.0,
        "soft_min": 8.0,
        "soft_max": 40.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "peak_flow": {
      "canonical_unit": "L/min",
      "dimension": "peak_flow",
      "allowed_units": [
        "L/min"
      ],
      "aliases": {
        "l/min": "L/min"
      },
      "scale_offset": {
        "L/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 20.0,
        "hard_max": 1200.0,
        "soft_min": 100.0,
        "soft_max": 800.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "inr": {
      "canonical_unit": "",
      "dimension": "ratio",
      "allowed_units": [
        ""
      ],
      "aliases": {
        "": ""
      },
      "scale_offset": {
        "": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.3,
        "hard_max": 30.0,
        "soft_min": 0.8,
        "soft_max": 8.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "steps": {
      "canonical_unit": "steps",
      "dimension": "steps",
      "allowed_units": [
        "steps"
      ],
      "aliases": {
        "steps": "steps"
      },
      "scale_offset": {
        "steps": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 300000.0,
        "soft_min": 0.0,
        "soft_max": 60000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv": {
      "canonical_unit": "ms",
      "dimension": "rmssd",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "hrv_sdnn": {
      "canonical_unit": "ms",
      "dimension": "sdnn",
      "allowed_units": [
        "ms"
      ],
      "aliases": {
        "ms": "ms",
        "millisecond": "ms",
        "milliseconds": "ms"
      },
      "scale_offset": {
        "ms": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.5,
        "hard_max": 600.0,
        "soft_min": 5.0,
        "soft_max": 250.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "vo2max": {
      "canonical_unit": "mL/kg/min",
      "dimension": "vo2max",
      "allowed_units": [
        "mL/kg/min"
      ],
      "aliases": {
        "ml/kg/min": "mL/kg/min"
      },
      "scale_offset": {
        "mL/kg/min": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 5.0,
        "hard_max": 100.0,
        "soft_min": 15.0,
        "soft_max": 85.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "calories_burned": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 8000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "active_calories": {
      "canonical_unit": "kcal",
      "dimension": "energy",
      "allowed_units": [
        "kcal",
        "kJ"
      ],
      "aliases": {
        "kcal": "kcal",
        "cal": "kcal",
        "calories": "kcal",
        "kj": "kJ"
      },
      "scale_offset": {
        "kcal": {
          "scale": 1.0,
          "offset": 0.0
        },
        "kJ": {
          "scale": 0.2390057361376673,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 30000.0,
        "soft_min": 0.0,
        "soft_max": 6000.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "cigarettes": {
      "canonical_unit": "/day",
      "dimension": "cigarettes",
      "allowed_units": [
        "/day"
      ],
      "aliases": {
        "/day": "/day"
      },
      "scale_offset": {
        "/day": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 60.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "alcohol_units": {
      "canonical_unit": "units",
      "dimension": "alcohol_units",
      "allowed_units": [
        "units"
      ],
      "aliases": {
        "units": "units"
      },
      "scale_offset": {
        "units": {
          "scale": 1.0,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 200.0,
        "soft_min": 0.0,
        "soft_max": 30.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    },
    "screen_time": {
      "canonical_unit": "min",
      "dimension": "duration",
      "allowed_units": [
        "min",
        "h"
      ],
      "aliases": {
        "min": "min",
        "mins": "min",
        "minute": "min",
        "minutes": "min",
        "h": "h",
        "hr": "h",
        "hour": "h",
        "hours": "h"
      },
      "scale_offset": {
        "min": {
          "scale": 1.0,
          "offset": 0.0
        },
        "h": {
          "scale": 60,
          "offset": 0.0
        }
      },
      "bounds": {
        "hard_min": 0.0,
        "hard_max": 1440.0,
        "soft_min": 0.0,
        "soft_max": 960.0,
        "value2_hard_min": null,
        "value2_hard_max": null
      }
    }
  }
}
""".trimIndent()
// MEASUREMENT_REGISTRY_V1_JSON_END
private data class MeasurementRegistryDescriptor(val registry_version: Int, val metrics: Map<String, com.dossiermd.data.MetricUnitDefinitionOut>)
private val MEASUREMENT_REGISTRY_DESCRIPTOR by lazy {
    AppGson.fromJson(MEASUREMENT_REGISTRY_V1_JSON, MeasurementRegistryDescriptor::class.java)
}
val MEASUREMENT_REGISTRY_VERSION: Int get() = MEASUREMENT_REGISTRY_DESCRIPTOR.registry_version
val MEASUREMENT_REGISTRY_V1: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> get() = MEASUREMENT_REGISTRY_DESCRIPTOR.metrics
sealed class ConversionResult {
    data class Ok(val value: Double) : ConversionResult()
    data class Unsupported(val reason: String) : ConversionResult()
}
private fun measurementUnitKey(raw: String): String = raw.trim().lowercase(java.util.Locale.ROOT).replace(Regex("\\s+"), " ").replace(Regex("\\s*/\\s*"), "/")
fun metricDefinition(metric: String, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1) = registry[metric]
/** True for a scale whose zero is arbitrary: temperature, and a custom series kept in °C or °F. A CV or a
 * percentage change divides by the value, so the same readings would give another answer in the other unit.
 * TWIN: web lib/units.ts ↔ iOS UI/Metrics.swift `isIntervalScale`. */
fun isIntervalScale(metric: String, unit: String?): Boolean =
    if (metric == "other") !unit.isNullOrBlank() && normaliseMeasurementUnit("temperature", unit) != null
    else metricDefinition(metric)?.dimension == "temperature"
fun normaliseMeasurementUnit(metric: String, raw: String?, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): String? {
    val d = metricDefinition(metric, registry) ?: return if (metric == "other") raw?.trim() ?: "" else null
    return if (raw.isNullOrBlank()) d.canonical_unit else d.aliases[measurementUnitKey(raw)]
}
fun convertMetricValueChecked(metric: String, value: Double, from: String?, to: String?, kind: String = "value", count: Double? = null, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): ConversionResult {
    val d = metricDefinition(metric, registry)
    val src = normaliseMeasurementUnit(metric, from, registry) ?: return ConversionResult.Unsupported("unit")
    val dst = normaliseMeasurementUnit(metric, to, registry) ?: return ConversionResult.Unsupported("unit")
    if (d == null && (metric != "other" || src != dst)) return ConversionResult.Unsupported("unit")
    val a = if (d == null) com.dossiermd.data.AffineUnitOut(1.0,0.0) else d.scale_offset[src] ?: return ConversionResult.Unsupported("unit")
    val c = if (d == null) com.dossiermd.data.AffineUnitOut(1.0,0.0) else d.scale_offset[dst] ?: return ConversionResult.Unsupported("unit")
    if (!a.scale.isFinite() || a.scale <= 0 || !a.offset.isFinite() || !c.scale.isFinite() || c.scale <= 0 || !c.offset.isFinite()) return ConversionResult.Unsupported("unit")
    if (!value.isFinite()) return ConversionResult.Unsupported("non_finite")
    if (kind == "total" && (count == null || !count.isFinite() || count < 0 || count != kotlin.math.floor(count))) return ConversionResult.Unsupported("count")
    val scale = a.scale / c.scale
    val offset = (a.offset - c.offset) / c.scale
    val converted = if (kind == "spread") kotlin.math.abs(scale) * value else scale * value + offset * (if (kind == "total") count!! else 1.0)
    return if (converted.isFinite()) ConversionResult.Ok(converted) else ConversionResult.Unsupported("non_finite")
}
fun metricValueOrNull(metric: String, value: Double, from: String?, to: String?, kind: String = "value", count: Double? = null, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): Double? =
    (convertMetricValueChecked(metric, value, from, to, kind, count, registry) as? ConversionResult.Ok)?.value

data class MeasurementRegistrySelection(val registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut>, val source: String, val unsupportedVersion: Boolean)
fun selectMeasurementRegistry(fetched: com.dossiermd.data.MeasurementReferenceOut?): MeasurementRegistrySelection {
    val compatible = fetched?.registry_version == MEASUREMENT_REGISTRY_VERSION && fetched.metrics == MEASUREMENT_REGISTRY_V1
    return MeasurementRegistrySelection(MEASUREMENT_REGISTRY_V1, if (compatible) "server" else "bundled", fetched != null && !compatible)
}
fun entryBoundNumber(value: Double): String = String.format(java.util.Locale.ROOT, "%.8f", value).trimEnd('0').trimEnd('.')
fun inputLimits(metric: String, unit: String?, field: String = "value"): Pair<Double?, Double?> {
    val d = MEASUREMENT_REGISTRY_V1[metric] ?: return null to null
    val b = d.bounds ?: return null to null
    val low = if (field == "value2") b.value2_hard_min else b.hard_min
    val high = if (field == "value2") b.value2_hard_max else b.hard_max
    return low?.let { metricValueOrNull(metric, it, d.canonical_unit, unit) } to high?.let { metricValueOrNull(metric, it, d.canonical_unit, unit) }
}
fun measurementEntryRefusal(metric: String, value: Double, value2: Double?, unit: String?): com.dossiermd.data.MeasurementRefusalOut? {
    val d = MEASUREMENT_REGISTRY_V1[metric]
    if (d != null && normaliseMeasurementUnit(metric, unit) == null) return com.dossiermd.data.MeasurementRefusalOut("measurement_unit_unsupported", metric, "unit", unit, d.allowed_units)
    for ((field, v) in listOf("value" to value, "value2" to value2)) {
        if (v == null) continue
        val (low, high) = inputLimits(metric, unit, field)
        if (!v.isFinite() || (low != null && v < low) || (high != null && v > high)) return com.dossiermd.data.MeasurementRefusalOut("measurement_value_out_of_bounds", metric, field, unit, d?.allowed_units ?: emptyList(), low, high)
    }
    return null
}
fun measurementRefusalMessage(detail: com.dossiermd.data.MeasurementRefusalOut): String {
    val label = prettyMetric(detail.metric_type, null)
    if (detail.code == "measurement_unit_unsupported") return "Choose a supported unit for $label: ${detail.allowed_units.joinToString(", ")}. Your entry is still here."
    val u = detail.entered_unit?.trim()?.takeIf { it.isNotEmpty() } ?: MEASUREMENT_REGISTRY_V1[detail.metric_type]?.canonical_unit.orEmpty()
    if (detail.min == null || detail.max == null) return "Enter a finite value for $label."
    return "Enter $label between ${entryBoundNumber(detail.min)} and ${entryBoundNumber(detail.max)}${if (u.isEmpty()) "" else " $u"}."
}
fun unusualNote(metric: String, value: Double, unit: String?, enteredText: String? = null): String? {
    val d = MEASUREMENT_REGISTRY_V1[metric] ?: return null
    val b = d.bounds ?: return null
    if (measurementEntryRefusal(metric, value, null, unit) != null) return null
    val low = metricValueOrNull(metric, b.soft_min, d.canonical_unit, unit) ?: return null
    val high = metricValueOrNull(metric, b.soft_max, d.canonical_unit, unit) ?: return null
    if (value >= low && value <= high) return null
    val u = unit?.trim()?.takeIf { it.isNotEmpty() } ?: d.canonical_unit
    val suffix = if (u.isEmpty()) "" else " $u"
    return "${enteredText ?: entryBoundNumber(value)}$suffix is outside the usual entry range of ${entryBoundNumber(low)}–${entryBoundNumber(high)}$suffix. Check the value and unit before saving."
}

/** Twins: web measurementBounds.ts ↔ iOS UI/Metrics.swift. parseNumber owns decimal parsing. */
data class MeasurementEntryError(val field: String, val message: String)
fun measurementDraftError(metric: String, value: String, value2: String?, unit: String): MeasurementEntryError? {
    val v = parseNumber(value) ?: return MeasurementEntryError("value", DECIMAL_HINT)
    val v2 = value2?.takeIf { it.isNotBlank() }?.let { parseNumber(it) ?: return MeasurementEntryError("value2", DECIMAL_HINT) }
    return measurementEntryRefusal(metric, v, v2, unit)?.let { MeasurementEntryError(it.field, measurementRefusalMessage(it)) }
}
fun measurementRefusalFromBody(body: String): com.dossiermd.data.MeasurementRefusalOut? = runCatching {
    val d = com.google.gson.JsonParser.parseString(body).asJsonObject.getAsJsonObject("detail") ?: return@runCatching null
    val code = d.get("code")?.asString
    if (code !in listOf("measurement_unit_unsupported", "measurement_value_out_of_bounds")) return@runCatching null
    if (!d.has("metric_type") || !d.has("field") || !d.get("allowed_units").isJsonArray) return@runCatching null
    AppGson.fromJson(d, com.dossiermd.data.MeasurementRefusalOut::class.java)
}.getOrNull()

/** Round to ≤2 decimals (tidy converted display values). */
fun tidyNumber(v: Double): Double = Math.round(v * 100) / 100.0

// Body composition — BMI + its body-shape alternatives, derived from latest readings.
// Twin: web `web/src/lib/schedule.ts` computeBmi/computeWhtr/computeWhr/computeBri —
// keep the formulas byte-identical. Inputs are pre-normalised to cm/kg by the caller
// (via metricValueOrNull). Category bands live beside `bmiCategory` in `Analytics.kt`.

/** Body mass index from weight (kg) and height (cm), 1 dp. */
fun computeBmi(weightKg: Double, heightCm: Double): Double? {
    if (weightKg <= 0 || heightCm <= 0) return null
    val m = heightCm / 100.0
    return Math.round(weightKg / (m * m) * 10) / 10.0
}

/** Waist-to-height ratio (dimensionless). Healthy < 0.5. */
fun computeWhtr(waistCm: Double, heightCm: Double): Double? {
    if (waistCm <= 0 || heightCm <= 0) return null
    return Math.round(waistCm / heightCm * 100) / 100.0
}

/** Waist-to-hip ratio (dimensionless). Risk thresholds are sex-specific. */
fun computeWhr(waistCm: Double, hipCm: Double): Double? {
    if (waistCm <= 0 || hipCm <= 0) return null
    return Math.round(waistCm / hipCm * 100) / 100.0
}

/** Body Roundness Index — a visceral-adiposity estimate from waist & height.
 *  BRI = 364.2 − 365.5 × √(1 − [(WC / 2π) / (0.5 × H)]²), WC & H in the same unit. */
fun computeBri(waistCm: Double, heightCm: Double): Double? {
    if (waistCm <= 0 || heightCm <= 0) return null
    val ratio = waistCm / (2 * Math.PI) / (0.5 * heightCm)
    val inner = 1 - ratio * ratio
    if (inner <= 0) return null
    return Math.round((364.2 - 365.5 * Math.sqrt(inner)) * 10) / 10.0
}

/**
 * Selectable units per metric — the first is the default. Weight and height can
 * each use their own system (e.g. 101 kg + 6 ft). Metrics not listed keep a single
 * free-text unit. Mirrors the web `UNIT_OPTIONS`.
 */

// The imperial default unit per metric — only where metric vs imperial differ. Twin: web
// lib/schedule.ts IMPERIAL_DEFAULT_UNIT. (Temperature is driven by the °C/°F setting, not here.)
private val IMPERIAL_DEFAULT_UNIT = mapOf(
    "weight" to "lb",
    "height" to "in",
    "waist" to "in",
    "hip" to "in",
    "head_circumference" to "in",
    // Blood glucose is deliberately NOT here: its unit follows the account COUNTRY, not the
    // metric/imperial toggle. See glucoseDefaultUnit.
)

// Countries that report blood glucose in mg/dL; everyone else uses mmol/L. Twin: web MGDL_COUNTRIES.
private val MGDL_COUNTRIES = setOf("US", "DE", "FR", "IT", "ES", "JP", "IL", "AT", "BE", "PT")

/** The blood-glucose unit for an account country — mg/dL in the US and a few others, mmol/L
 *  everywhere else (and when unknown). Twin: web/iOS `glucoseDefaultUnit`. */
fun glucoseDefaultUnit(country: String?): String =
    if (country != null && MGDL_COUNTRIES.contains(country.trim().uppercase())) "mg/dL" else "mmol/L"

/** The unit to pre-fill when logging `metric`, honouring the device's metric/imperial default.
 *  Twin: web lib/schedule.ts metricDefaultUnit. */
fun metricDefaultUnit(metric: String, system: String): String {
    if (system == "imperial" && metric != "temperature") {
        IMPERIAL_DEFAULT_UNIT[metric]?.let { return it }
    }
    return defaultUnit(metric)
}

/** Allowed unit suggestions for a metric, preferred-system unit first (custom text still
 *  allowed on top — see the add-measurement unit field). Twin: web metricUnitOptions. */
fun metricUnitOptions(metric: String, system: String = "metric", registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): List<String> {
    val opts = registry[metric]?.allowed_units ?: return emptyList()
    val pref = if (system == "imperial") IMPERIAL_DEFAULT_UNIT[metric] else null
    return if (pref != null) listOf(pref) + opts.filter { it != pref } else opts
}

/** Coarse observation-source labels (mirrors the web SOURCE_LABEL). */
private val SOURCE_LABEL = mapOf(
    "manual" to "Manual",
    "home_test" to "Home test",
    "device" to "Device",
    "lab_import" to "Lab",
    "health_app" to "Health app",
    // Logged through an AI assistant connector (app/mcp_patient). TWIN: web labs.ts SOURCE_LABEL ↔ iOS UI/Metrics.swift.
    "assistant" to "Assistant",
)

/**
 * The observation sources a person entered themselves.
 *
 * `android/CLAUDE.md` (UI conventions) withholds the swipe from "imported records and anything device-sourced":
 * nothing there is the user's to remove, and a reading a CGM will re-post in five minutes is not
 * meaningfully deletable anyway. `voice` counts as user-entered — the assistant is a way of
 * typing, not a device.
 *
 * This gates the GESTURE only. The explicit Delete button on a row is unchanged, because a
 * device reading can still be genuinely wrong and the user needs some way to say so; what it
 * must not be is one flick away.
 */
private val USER_ENTERED_SOURCES = setOf("manual", "home_test", "voice")

/** Whether a reading is the user's own to remove with a swipe. See [USER_ENTERED_SOURCES].
 *  A blank or null source is unknown, and an unknown source is not provably the user's. */
fun isUserEntered(source: String?): Boolean = source in USER_ENTERED_SOURCES

/** Friendly provenance for a reading: the specific registered source if we have
 *  one, else the coarse observation-source label ("Manual", "Health app", …).
 *  Missing provenance is unknown; it has no label. */
fun sourceLabel(source: String?, sourceLabel: String?, sourceApp: String? = null): String {
    if (source.isNullOrBlank()) return ""
    // Integration · sub-provider (the originating app under Health Connect etc.), so a reading
    // reads e.g. "Health Connect · Fitbit". TWIN: web measurementSourceLabel / iOS sourceLabel.
    val base = sourceLabel
        ?: SOURCE_LABEL[source]
        ?: source.replace('_', ' ').replaceFirstChar { it.uppercase() }
    return if (sourceApp != null) "$base · $sourceApp" else base
}

// The user's last-used unit per metric becomes their default — so someone who logs
// weight in lb or height in ft only picks it once. Stored locally (display-only).
private fun unitPrefs(context: Context) =
    context.getSharedPreferences("mm_unit_prefs", Context.MODE_PRIVATE)

// The default unit falls back to the account's synced metric/imperial preference
// (UnitSystemPrefs, set from `me.unit_system` on load — twin of the web `Me.unit_system`); the
// per-metric last-used unit below stays device-local (a local convenience).
fun rememberedUnit(context: Context, metric: String): String =
    rememberedUnit(context, metric, null)

/** As [rememberedUnit], but blood glucose falls back to the account COUNTRY's convention
 *  (mg/dL vs mmol/L) rather than the metric/imperial toggle. A stored per-metric
 *  pref still wins. Twin: web AddMeasurementDialog `rememberedUnit(m, system, country)`. */
fun rememberedUnit(context: Context, metric: String, country: String?): String {
    // Every custom series shares this one metric: the last one's unit says nothing about the next.
    if (metric == "other") return ""
    unitPrefs(context).getString(metric,null)?.let { stored -> normaliseMeasurementUnit(metric,stored)?.let { return it } }
    return if (metric == "blood_glucose") glucoseDefaultUnit(country)
    else metricDefaultUnit(metric, UnitSystemPrefs.system)
}

fun rememberUnit(context: Context, metric: String, unit: String) {
    unitPrefs(context).edit().putString(metric, unit).apply()
}

/** Fetched measurement boundary. TWIN: web units.ts ↔ iOS UI/Metrics.swift.
 * Originals stay available to details/edit/capture; arithmetic only receives a copied lane. */
private fun computationReading(m: com.dossiermd.data.MeasurementOut, value: Double, value2: Double?, unit: String?) =
    // source is required by OpenAPI, but Gson bypasses Kotlin's defaults/checks on old/partial
    // payloads. Reconstruct explicitly: copy() rechecks every non-null field and can crash.
    // Empty provenance is unknown, never assumed manual (and never swipe-deletable).
    com.dossiermd.data.MeasurementOut(
        id=m.id.orEmpty(), member_id=m.member_id.orEmpty(), metric_type=m.metric_type.orEmpty(),
        measured_at=m.measured_at.orEmpty(), value=value, value2=value2, unit=unit,
        notes=m.notes, source=m.source.orEmpty(), source_id=m.source_id, source_label=m.source_label,
        source_app=m.source_app, custom_metric=m.custom_metric, original_unit=m.original_unit,
        canonical_value=m.canonical_value, canonical_value2=m.canonical_value2, canonical_unit=m.canonical_unit,
        canonical_status=m.canonical_status, canonical_version=m.canonical_version,
    )

fun measurementForComputation(m: com.dossiermd.data.MeasurementOut, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): com.dossiermd.data.MeasurementOut? {
    if (m.canonical_version != MEASUREMENT_REGISTRY_VERSION) return null
    if (m.metric_type == "other") {
        if (m.canonical_status != "custom" || !m.value.isFinite() || m.value2?.isFinite() == false) return null
        return computationReading(m, m.value, m.value2, m.unit.orEmpty())
    }
    val d = metricDefinition(m.metric_type.orEmpty(), registry) ?: return null
    val value = m.canonical_value?.takeIf { it.isFinite() } ?: return null
    if (m.canonical_status != "ready" || m.canonical_unit != d.canonical_unit ||
        m.canonical_value2?.isFinite() == false || ((m.value2 != null || m.metric_type == "blood_pressure") && m.canonical_value2 == null)) return null
    return computationReading(m, value, m.canonical_value2, d.canonical_unit)
}
fun measurementForDisplay(m: com.dossiermd.data.MeasurementOut, unit: String?, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): com.dossiermd.data.MeasurementOut? {
    val checked = measurementForComputation(m, registry) ?: return null
    val value = metricValueOrNull(checked.metric_type, checked.value, checked.unit, unit, registry=registry) ?: return null
    val value2 = checked.value2?.let { metricValueOrNull(checked.metric_type,it,checked.unit,unit,registry=registry) ?: return null }
    return checked.copy(value=value, value2=value2, unit=normaliseMeasurementUnit(checked.metric_type,unit,registry))
}
fun measurementReviewLabel(status: String?): String? = if (status == "ready" || status == "custom") null else "Unit needs review — excluded from calculations"

/** The ONE unit an account reads a known metric in wherever a checked value is SHOWN: °C/°F
 * setting for temperature, account COUNTRY for blood glucose, metric/imperial system for the
 * rest (null system = metric). Null for a custom series (its own unit is its scale) or an
 * unknown metric. TWIN: web lib/schedule.ts ↔ iOS UI/Metrics.swift `measurementDisplayUnit`;
 * vectors tests/fixtures/measurement_display_unit_v1.json. */
fun measurementDisplayUnit(metric: String, system: String?, country: String?, temperatureUnit: String?): String? {
    if (metric == "other" || metricDefinition(metric) == null) return null
    if (metric == "temperature") return if (temperatureUnit == "f") "°F" else "°C"
    if (metric == "blood_glucose") return glucoseDefaultUnit(country)
    return metricDefaultUnit(metric, if (system == "imperial") "imperial" else "metric")
}

/** [measurementDisplayUnit] for a signed-in account, read from its own /me (never a process
 * global, so one session's preference cannot leak into another's screen). */
fun accountDisplayUnit(metric: String, me: com.dossiermd.data.Me?): String? =
    measurementDisplayUnit(metric, me?.unit_system, me?.country, me?.temperature_unit)

/** The unit an account's glucose card reads in. TWIN: iOS UI/Metrics.swift `accountGlucoseUnit`. */
fun accountGlucoseUnit(me: com.dossiermd.data.Me?): String = accountDisplayUnit("blood_glucose", me) ?: GLUCOSE_DISPLAY_UNIT

/** A fetched observation as the account sees it: a known metric in its display unit, a custom
 * series on its own scale. Null when it is excluded from calculations. */
fun measurementForAccount(m: com.dossiermd.data.MeasurementOut, me: com.dossiermd.data.Me?): com.dossiermd.data.MeasurementOut? {
    val unit = accountDisplayUnit(m.metric_type.orEmpty(), me)
    return if (unit == null) measurementForComputation(m) else measurementForDisplay(m, unit)
}

/** A canonical bucket shown in [unit]: extremes and means affine, spreads scale-only, the total
 * `scale * total + offset * count`. A custom or mixed-unit bucket is returned as it is; null when
 * a present figure cannot be converted. TWIN: web lib/units.ts ↔ iOS UI/Metrics.swift. */
fun measurementDailyForDisplay(d: com.dossiermd.data.MeasurementDailyOut, unit: String, registry: Map<String, com.dossiermd.data.MetricUnitDefinitionOut> = MEASUREMENT_REGISTRY_V1): com.dossiermd.data.MeasurementDailyOut? {
    if (d.metric_type == "other" || d.mixed_units) return d
    val to = normaliseMeasurementUnit(d.metric_type, unit, registry) ?: return null
    var failed = false
    fun conv(v: Double?, kind: String = "value"): Double? = v?.let {
        metricValueOrNull(d.metric_type, it, d.unit, to, kind, if (kind == "total") d.count.toDouble() else null, registry) ?: run { failed = true; null }
    }
    val out = d.copy(
        unit = if (d.count > 0) to else d.unit,
        mean = conv(d.mean), min = conv(d.min), max = conv(d.max), first = conv(d.first), last = conv(d.last),
        total = conv(d.total, "total"), sd = conv(d.sd, "spread"), sd_sample = conv(d.sd_sample, "spread"),
        value2_mean = conv(d.value2_mean), value2_min = conv(d.value2_min), value2_max = conv(d.value2_max),
        value2_first = conv(d.value2_first), value2_last = conv(d.value2_last), value2_sd = conv(d.value2_sd, "spread"),
    )
    return if (failed) null else out
}
/** Custom scales remain separate even when they share a metric name. */
fun measurementComputationKey(m: com.dossiermd.data.MeasurementOut): String =
    seriesKeyOf(m) + if (m.metric_type == "other") "\u001f${m.unit.orEmpty()}" else ""
fun measurementExclusionNote(rows: List<com.dossiermd.data.MeasurementOut>): String? =
    measurementExclusionNote(rows.count { measurementForComputation(it) == null })
internal fun measurementExclusionNote(excluded: Int): String? =
    if (excluded == 0) null else "$excluded excluded from calculations — Unit needs review."

/** A bucket's last is only the last ELIGIBLE observation. TWIN: iOS Metrics.swift;
 * web sparklines check the newest original, and viewer series summaries use this same exclusion rule. */
fun measurementBucketLatestAvailable(bucket: com.dossiermd.data.MeasurementDailyOut): Boolean =
    bucket.excluded_unconvertible == 0 && bucket.unavailable_reason == null

fun latestMeasurementForComputation(rows: List<com.dossiermd.data.MeasurementOut>): com.dossiermd.data.MeasurementOut? =
    rows.maxByOrNull { measuredMillis(it.measured_at) }?.let { measurementForComputation(it) }

/** Report rows are drawing samples, not complete analytics. Same adapter, same copied lane. */
fun reportMeasurementForDisplay(m: com.dossiermd.data.ReportMeasurementItem): com.dossiermd.data.ReportMeasurementItem? {
    val original=com.dossiermd.data.MeasurementOut(id="report",member_id="report",metric_type=m.metric_type,custom_metric=m.custom_metric,
        measured_at=m.measured_at,value=m.value ?: return null,value2=m.value2,unit=m.unit,
        canonical_value=m.canonical_value,canonical_value2=m.canonical_value2,canonical_unit=m.canonical_unit,canonical_status=m.canonical_status,canonical_version=m.canonical_version)
    val checked=measurementForComputation(original) ?: return null
    return m.copy(value=checked.value,value2=checked.value2,unit=checked.unit)
}

const val REPORT_MEASUREMENT_SUMMARY_UNAVAILABLE = "Measurement summary unavailable — report samples are for drawing only."

/** Discover every custom scale, including buckets outside the raw index's bounded window. A
 * mixed-scale bucket (an older server's one unitless row for a two-unit day) is no "Unitless"
 * scale. TWIN: iOS Metrics.swift / web useMeasurementSeries scale selector. */
fun measurementCustomUnits(rows: List<com.dossiermd.data.MeasurementOut>, buckets: List<com.dossiermd.data.MeasurementDailyOut>, key: String): List<String> =
    (rows.filter { seriesKeyOf(it) == key }.map { it.unit.orEmpty() } + buckets.filter { seriesKeyOfBucket(it) == key && !it.mixed_units }.map { it.unit.orEmpty() }).distinct().sorted()
