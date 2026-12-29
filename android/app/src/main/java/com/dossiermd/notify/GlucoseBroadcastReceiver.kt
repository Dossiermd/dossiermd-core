package com.dossiermd.notify

import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.os.Build
import com.dossiermd.DossierMDApp
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.GLUCODATA_ACTION
import com.dossiermd.data.broadcastSourceApp
import com.dossiermd.data.broadcastTarget
import com.dossiermd.data.parseGlucodataBroadcast
import com.dossiermd.widget.applyGlucoseReading
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch

/**
 * Receives glucose pushed by GlucoDataHandler / Juggluco over the `glucodata.Minute` broadcast —
 * the ~1-minute CGM path that WorkManager's 15-minute periodic minimum cannot reach.
 *
 * **This receiver is EXPORTED, which makes it an unauthenticated inbound write path into a medical
 * record.** It has to be: the broadcast is sent by a third-party app, and a non-exported receiver
 * cannot be reached from another process. Four things guard it, and none of them live in this
 * class — the policy is pure, lives in `data/GlucoseBroadcast.kt` and is unit-tested case by case
 * (`GlucoseBroadcastTest`), while `notify/GlucoseBroadcastReceiverTest` drives this class itself
 * under Robolectric:
 *
 *  1. **Off by default.** `cgmBroadcastEnabled` is absent until the user opts in (Integrations →
 *     "Fast glucose from another app"), and `broadcastTarget` refuses everything while it is.
 *  2. **A known target.** We must already know which family and person to file against; a blank
 *     target drops the reading rather than guessing. A misattributed glucose reading in the wrong
 *     person's chart is worse than a lost one.
 *  3. **A validated payload.** `parseGlucodataBroadcast` rejects implausible values, clamps future
 *     timestamps, refuses replays of old ones, and never throws on malformed extras.
 *  4. **A real session.** No token (logged out, or the app lock armed) ⇒ nothing happens.
 *
 * Note that since Android 8 a manifest-declared receiver gets **no implicit broadcasts**, so this
 * fires only when the sender targets us by package — i.e. the user must add `com.dossiermd` to
 * GlucoDataHandler's / Juggluco's receiver list. The Integrations copy says so; without that step
 * the feature is inert.
 *
 * Work happens on `goAsync()` + a coroutine, the same shape as [SupplementActionReceiver]. Nothing
 * on this path touches the network or loads a session: it fires about once a minute, and the system
 * ends a broadcast after seconds, which a slow link does not fit into. So the reading is buffered,
 * and [GlucoseFlushWorker] sends the buffer.
 */
class GlucoseBroadcastReceiver : BroadcastReceiver() {
    override fun onReceive(context: Context, intent: Intent) {
        if (intent.action != GLUCODATA_ACTION) return
        val app = context.applicationContext as? DossierMDApp ?: return
        val repo = app.repository

        // Copying the extras UNPARCELS them, which throws BadParcelableException when a sender
        // includes a Parcelable class this app doesn't have. That is remotely triggerable by any
        // installed app with no opt-in, no permission and no session — i.e. a crash-loop of the
        // whole app — so it must be caught, and caught HERE, before the opt-in gate rather than
        // inside it. (The Intent is also not ours to hold past onReceive, hence the copy; and
        // taking a plain Map means the pure parser never sees an Android Bundle.)
        val extras: Map<String, Any?> = runCatching {
            intent.extras?.let { b -> b.keySet().associateWith { @Suppress("DEPRECATION") b.get(it) } }
        }.getOrNull() ?: return

        // The platform's own answer for who sent this (API 34+). Provenance only — never trusted.
        val sentFrom = if (Build.VERSION.SDK_INT >= 34) {
            runCatching { sentFromPackage }.getOrNull()
        } else {
            null
        }

        val pending = goAsync()
        CoroutineScope(Dispatchers.IO).launch {
            try {
                repo.tokens.duringLogin { receive(context, repo, extras, sentFrom) }
            } finally {
                pending.finish()
            }
        }
    }

    /** One pushed reading, under the login it arrived in: a sign-out meanwhile must not leave it
     *  in the buffer the next person's feed uploads. */
    private suspend fun receive(
        context: Context,
        repo: DossierMDRepository,
        extras: Map<String, Any?>,
        sentFrom: String?,
    ) {
        val tokens = repo.tokens
        val stored = runCatching { tokens.cgmBroadcastTarget() }.getOrNull()
        broadcastTarget(
            enabled = runCatching { tokens.cgmBroadcastEnabled() }.getOrDefault(false),
            hasSession = runCatching { repo.hasSession() }.getOrDefault(false),
            familyId = stored?.first,
            memberId = stored?.second,
        ) ?: return

        val now = System.currentTimeMillis()
        val reading = parseGlucodataBroadcast(extras, now)
            ?.copy(sourceApp = broadcastSourceApp(extras, sentFrom)) ?: return

        // Glanceable surfaces first and locally — this is what moves the watch in seconds
        // instead of at the next flush. Skipped for a re-broadcast of a value we have
        // already shown: senders repeat the same reading (~5× on a Libre 2), and each
        // patch is a DataStore write, a re-render of every placed widget and a Wear push
        // that deliberately can't be deduped downstream (pushWearPayload adds a `seq`).
        val lastGlance = runCatching { tokens.cgmGlanceAt() }.getOrNull()
        val at = reading.measuredAt.toEpochMilli()
        if (lastGlance == null || at > lastGlance) {
            runCatching {
                applyGlucoseReading(context, repo, reading.valueMgdl, reading.measuredAt)
                tokens.setCgmGlanceAt(at)
            }
        }

        // Append + flush decision in ONE DataStore transform (see appendCgmBroadcastReading).
        val state = runCatching { tokens.appendCgmBroadcastReading(reading, now) }
            .getOrNull() ?: return
        if (state.flush) Reminders.sendGlucoseNow(context)
    }
}
