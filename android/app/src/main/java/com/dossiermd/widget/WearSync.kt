package com.dossiermd.widget

import android.content.Context
import com.dossiermd.DevLog
import com.google.android.gms.wearable.PutDataMapRequest
import com.google.android.gms.wearable.Wearable
import java.time.ZoneId
import org.json.JSONObject

/**
 * Logcat tag for the phone→watch hop. `adb logcat -s DossierMDWear` on EITHER device — **debug
 * builds only**: every diagnostic here goes through [DevLog], which emits nothing in release
 * (see `DevLog`'s KDoc for why the channel, not the arguments, is the boundary).
 */
const val WEAR_LOG_TAG = "DossierMDWear"

/**
 * What the phone puts on a wrist.
 *
 * **This file used to be a redaction boundary and no longer is.** It previously carried scores,
 * counts and a clock time only, on the reasoning that an always-on watch face is visible to
 * everyone in the room. That was changed by an explicit product decision (2026-07-30) to render
 * the full complication set the design specifies: the next item crosses **with its title**, the
 * latest reading **with its metric label**. Anyone reading a DossierMD complication over the
 * user's shoulder can now see what it is, not just that it is a number, and there is no switch to
 * turn that off — that trade was made knowingly and should be re-litigated as a product question,
 * not quietly re-tightened here.
 *
 * What still holds:
 *
 *  - **A duressed phone wipes the wrist.** `clearWidgets` pushes [emptyWearPayload] urgently, so
 *    every complication falls back to no-data. That is the one guarantee this payload must keep.
 *  - **No free text beyond the fields below.** The readiness *headline* is still withheld — it is
 *    a sentence, and sentences grow into leaks in a way a labelled figure does not.
 *  - **The watch is a renderer, never a client.** It has no token, no API and no key material;
 *    everything it shows arrived from an already-authenticated phone.
 *  - **Nothing crosses undated.** Each figure carries the instant it stops being true, and the
 *    watch empties the slot there — see [buildWearPayload].
 *
 * The watch mirrors this schema in `wear/…/WearSnapshot.kt` (`parseWearSnapshot`). The two are a
 * cross-module twin — the modules share no code, so change both in the same unit of work.
 */

/** Data Layer path the glance payload lives at. Twin: `wear/…/WearSnapshot.kt`. */
const val WEAR_GLANCE_PATH = "/dossiermd/glance"

/** DataMap key holding the JSON payload. Twin: `wear/…/WearSnapshot.kt`. */
const val WEAR_PAYLOAD_KEY = "payload"

/** Bumped when the schema changes shape; the watch ignores payloads it can't read. v2 added the
 *  labelled fields (`nextTitle`, `metricLabel`, `water`) — a v1 watch simply doesn't see them. v3
 *  added `until`, each figure's deadline: a v2 watch never expires a figure on its own, but it is
 *  never sent a stale one either, because [buildWearPayload] drops those before they cross. */
const val WEAR_PAYLOAD_VERSION = 3

/**
 * Build the payload. Pure (org.json only) so it is unit-tested —
 * `app/src/test/.../WearPayloadTest.kt` pins exactly which fields cross.
 *
 * **Every figure crosses dated, or not at all** (v3). Each one carries
 * the instant it stops being true, in an `until` map keyed by figure — [wearDeadlines] decides those
 * instants from the snapshot's stamps — and a figure already past its deadline, or with none, is
 * left out. Both halves are needed. Leaving it out covers a re-push of an old snapshot (a settings
 * toggle, a widget tap captured offline). The deadline covers the commoner case, a phone that has
 * lost the network and pushes nothing at all: the watch then empties the slot on its own clock.
 *
 * @param nextReminderTime clock time `"HH:MM"` of the next thing due today, or null.
 * @param nextTitle what that thing IS ("Dr. Rowe · Cardiology") — the LONG_TEXT complication.
 * @param latestReading the most recent reading's value+unit ("6.1 mmol/L").
 * @param metricLabel which metric that reading belongs to ("Glucose").
 * @param nowMs the clock the deadlines are checked against.
 * @param zone the reader's `displayZone()` — used only for a snapshot that does not record the zone
 *   its days were built in (`WidgetSnapshot.zone`, which [wearDeadlines] prefers).
 */
fun buildWearPayload(
    snapshot: WidgetSnapshot,
    nextReminderTime: String?,
    latestReading: String?,
    nextTitle: String? = null,
    metricLabel: String? = null,
    nowMs: Long,
    zone: ZoneId,
): String {
    val deadlines = wearDeadlines(snapshot, zone)
    fun fresh(deadline: Long?) = deadline != null && nowMs < deadline
    // Keys twin `WearSnapshot.kt`'s parse of `until` — change both together.
    val until = JSONObject()
    val o = JSONObject().put("v", WEAR_PAYLOAD_VERSION)
    snapshot.readiness?.takeIf { fresh(deadlines.readiness) }?.let {
        // score + band only — `headline` is a sentence, and sentences grow into leaks.
        o.put("readiness", JSONObject().put("score", it.score).put("band", it.band))
        until.put("readiness", deadlines.readiness)
    }
    snapshot.doses?.takeIf { fresh(deadlines.doses) }?.let {
        o.put("doses", JSONObject().put("taken", it.taken).put("target", it.target))
        until.put("doses", deadlines.doses)
    }
    // Hydration drives a GOAL_PROGRESS complication. Sent as raw ml plus the phone-rendered
    // display string, so the watch never has to know about the ml↔fl-oz setting.
    snapshot.water?.takeIf { fresh(deadlines.water) }?.let {
        o.put(
            "water",
            JSONObject()
                .put("loggedMl", it.loggedMl)
                .put("targetMl", it.targetMl)
                .put("display", it.display),
        )
        until.put("water", deadlines.water)
    }
    if (snapshot.safeLabelVersion >= SAFE_REGIMEN_LABEL_VERSION && fresh(deadlines.nextItem)) {
        nextReminderTime?.takeIf { it.isNotBlank() }?.let { o.put("nextReminderTime", it) }
        nextTitle?.takeIf { it.isNotBlank() }?.let { o.put("nextTitle", it) }
        if (o.has("nextReminderTime") || o.has("nextTitle")) until.put("next", deadlines.nextItem)
    }
    o.put(
        "counts",
        JSONObject()
            .put("events", snapshot.eventsTotal)
            .put("reminders", snapshot.remindersTotal)
            .put("measurements", snapshot.measurementsTotal),
    )
    if (fresh(deadlines.latestReading)) {
        latestReading?.takeIf { it.isNotBlank() }?.let { o.put("latestReading", it) }
        metricLabel?.takeIf { it.isNotBlank() }?.let { o.put("metricLabel", it) }
        if (o.has("latestReading") || o.has("metricLabel")) {
            until.put("latestReading", deadlines.latestReading)
        }
    }
    if (until.length() > 0) o.put("until", until)
    return o.toString()
}

/** The "nothing to show" payload — pushed to overwrite the watch's copy on a duress wipe. */
fun emptyWearPayload(): String = JSONObject().put("v", WEAR_PAYLOAD_VERSION).toString()

/**
 * Put the payload on the Data Layer. Fire-and-forget: Play services owns delivery from here, and
 * a phone with no watch (or no Play services at all) must not break the widget refresh.
 *
 * Urgent because the payload is a few hundred bytes and is pushed at most once per widget refresh
 * — and because the one push that must never be batched is the duress wipe.
 */
fun pushWearPayload(context: Context, json: String) {
    runCatching {
        val req = PutDataMapRequest.create(WEAR_GLANCE_PATH)
            .apply {
                dataMap.putString(WEAR_PAYLOAD_KEY, json)
                // The Data Layer de-duplicates byte-identical data items: an unchanged payload
                // is accepted but fires NO onDataChanged on the watch. A monotonic stamp makes
                // every push distinct so a refresh always reaches the wrist. (Not a clock value
                // the watch reads — purely a cache-buster.)
                dataMap.putLong("seq", System.currentTimeMillis())
            }
            .asPutDataRequest()
            .setUrgent()
        // Fire-and-forget for delivery, but OBSERVE the result: without this a missing watch,
        // an unpaired node or a stale Play services fails completely silently, which makes the
        // whole hop undiagnosable from a logcat.
        Wearable.getDataClient(context.applicationContext).putDataItem(req)
            .addOnSuccessListener { DevLog.i(WEAR_LOG_TAG) { "pushed ${json.length}B to $WEAR_GLANCE_PATH" } }
            .addOnFailureListener { e -> DevLog.w(WEAR_LOG_TAG, e) { "push failed" } }
    }.onFailure { DevLog.w(WEAR_LOG_TAG, it) { "push threw before dispatch" } }
}
