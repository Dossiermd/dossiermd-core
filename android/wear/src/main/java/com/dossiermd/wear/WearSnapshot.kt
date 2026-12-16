package com.dossiermd.wear

import android.content.Context
import org.json.JSONObject

/**
 * The watch's copy of the glance payload: schema, parse, and the on-watch store.
 *
 * TWIN of `app/…/widget/WearSync.kt` (`buildWearPayload`) — the two modules share no code, so a
 * schema change has to be made in both, in the same unit of work.
 *
 * As of payload v2 this carries LABELLED health data — the next item's title and the latest
 * reading's metric name — by explicit product decision. The watch does no redaction of its own and
 * never has: it renders exactly what the phone sent. If the disclosure rules need tightening,
 * tighten them in `buildWearPayload`, which is the only place that decides.
 */

/** Data Layer path. Twin: `WEAR_GLANCE_PATH` in `app/…/widget/WearSync.kt`. */
const val WEAR_GLANCE_PATH = "/dossiermd/glance"

/** DataMap key. Twin: `WEAR_PAYLOAD_KEY` in `app/…/widget/WearSync.kt`. */
const val WEAR_PAYLOAD_KEY = "payload"

/**
 * @param latestReading value + unit, e.g. "6.1 mmol/L".
 * @param metricLabel which metric that reading is ("Glucose") — pairs with [latestReading] to make
 *   a SHORT_TEXT complication self-explanatory.
 * @param nextTitle what the next item at [nextReminderTime] actually is — the LONG_TEXT slot.
 * @param waterDisplay today's hydration, already rendered in the family's own units by the phone,
 *   so the watch never has to know about the ml↔fl-oz setting.
 * @param readinessUntil like [dosesUntil], [nextUntil], [latestReadingUntil] and [waterUntil]: the
 *   instant that figure stops being true (epoch ms), exactly as the phone sent it in `until`, or null
 *   when it arrived undated. Parsing only records these; [freshAt] is what applies them.
 */
data class WearSnapshot(
    val readinessScore: Int? = null,
    val readinessBand: String? = null,
    val dosesTaken: Int? = null,
    val dosesTarget: Int? = null,
    val nextReminderTime: String? = null,
    val nextTitle: String? = null,
    val latestReading: String? = null,
    val metricLabel: String? = null,
    val waterLoggedMl: Int? = null,
    val waterTargetMl: Int? = null,
    val waterDisplay: String? = null,
    val events: Int = 0,
    val reminders: Int = 0,
    val measurements: Int = 0,
    val readinessUntil: Long? = null,
    val dosesUntil: Long? = null,
    val nextUntil: Long? = null,
    val latestReadingUntil: Long? = null,
    val waterUntil: Long? = null,
)

/**
 * Never throws. A malformed or absent payload reads as "nothing to show" — a complication that
 * crashes leaves a permanent error on the user's watch face, and a stale number would be worse
 * than an empty one.
 */
fun parseWearSnapshot(json: String?): WearSnapshot {
    if (json.isNullOrBlank()) return WearSnapshot()
    return runCatching {
        val o = JSONObject(json)
        val readiness = o.optJSONObject("readiness")
        val doses = o.optJSONObject("doses")
        val counts = o.optJSONObject("counts")
        val water = o.optJSONObject("water")
        // Keys twin `buildWearPayload`'s `until` map in `app/…/widget/WearSync.kt`.
        val until = o.optJSONObject("until")
        fun deadline(key: String): Long? = until?.takeIf { it.has(key) }?.optLong(key)
        WearSnapshot(
            readinessScore = readiness?.optInt("score"),
            readinessBand = readiness?.optString("band")?.ifBlank { null },
            dosesTaken = doses?.optInt("taken"),
            dosesTarget = doses?.optInt("target"),
            nextReminderTime = o.optString("nextReminderTime").ifBlank { null },
            nextTitle = o.optString("nextTitle").ifBlank { null },
            latestReading = o.optString("latestReading").ifBlank { null },
            metricLabel = o.optString("metricLabel").ifBlank { null },
            waterLoggedMl = water?.optInt("loggedMl"),
            waterTargetMl = water?.optInt("targetMl"),
            waterDisplay = water?.optString("display")?.ifBlank { null },
            events = counts?.optInt("events") ?: 0,
            reminders = counts?.optInt("reminders") ?: 0,
            measurements = counts?.optInt("measurements") ?: 0,
            readinessUntil = deadline("readiness"),
            dosesUntil = deadline("doses"),
            nextUntil = deadline("next"),
            latestReadingUntil = deadline("latestReading"),
            waterUntil = deadline("water"),
        )
    }.getOrDefault(WearSnapshot())
}

/**
 * This snapshot as it may be shown at [nowMs]: every figure past its deadline, or that arrived with
 * none, is removed — so its complication renders no-data.
 *
 * The phone decides each deadline (`wearDeadlines` in `app/…/widget/WidgetData.kt` — only it knows
 * which metric a reading is and which day the figures were built for); this is the half only the
 * watch can do. A phone that has lost the network stops pushing, so without it the last payload
 * stayed on the wrist indefinitely: an hours-old glucose shown as current, yesterday's dose tally
 * still saying "today" the next morning. An undated figure — from a phone built before deadlines
 * existed — counts as stale, because its age is unknown and a wrong number on a wrist is worse than
 * an empty slot.
 *
 * The counts are not dated: no surface presents them as a current figure.
 */
fun WearSnapshot.freshAt(nowMs: Long): WearSnapshot {
    fun fresh(until: Long?) = until != null && nowMs < until
    val readiness = fresh(readinessUntil)
    val doses = fresh(dosesUntil)
    val next = fresh(nextUntil)
    val reading = fresh(latestReadingUntil)
    val water = fresh(waterUntil)
    return copy(
        readinessScore = readinessScore.takeIf { readiness },
        readinessBand = readinessBand.takeIf { readiness },
        readinessUntil = readinessUntil.takeIf { readiness },
        dosesTaken = dosesTaken.takeIf { doses },
        dosesTarget = dosesTarget.takeIf { doses },
        dosesUntil = dosesUntil.takeIf { doses },
        nextReminderTime = nextReminderTime.takeIf { next },
        nextTitle = nextTitle.takeIf { next },
        nextUntil = nextUntil.takeIf { next },
        latestReading = latestReading.takeIf { reading },
        metricLabel = metricLabel.takeIf { reading },
        latestReadingUntil = latestReadingUntil.takeIf { reading },
        waterLoggedMl = waterLoggedMl.takeIf { water },
        waterTargetMl = waterTargetMl.takeIf { water },
        waterDisplay = waterDisplay.takeIf { water },
        waterUntil = waterUntil.takeIf { water },
    )
}

private const val PREFS = "wear_glance"

/** What the complications and the tile render. Cheap enough to re-read on every request. */
fun readWearSnapshot(context: Context): WearSnapshot =
    parseWearSnapshot(
        runCatching {
            context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(WEAR_PAYLOAD_KEY, null)
        }.getOrNull(),
    )

/**
 * Persist the payload (or clear it with null). Written with `commit()`, not `apply()`: the caller
 * asks the complications to re-read immediately afterwards, and they must not race the write.
 */
fun writeWearPayload(context: Context, json: String?) {
    runCatching {
        val editor = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
        if (json == null) editor.remove(WEAR_PAYLOAD_KEY) else editor.putString(WEAR_PAYLOAD_KEY, json)
        editor.commit()
    }
}
