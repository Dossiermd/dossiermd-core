package com.dossiermd.ui

import android.content.Context
import androidx.datastore.core.handlers.ReplaceFileCorruptionHandler
import androidx.datastore.preferences.core.MutablePreferences
import androidx.datastore.preferences.core.edit
import androidx.datastore.preferences.core.emptyPreferences
import androidx.datastore.preferences.core.stringPreferencesKey
import androidx.datastore.preferences.preferencesDataStore
import com.dossiermd.data.AppGson
import com.dossiermd.data.RoutePoint
import com.dossiermd.data.TrackKey
import com.dossiermd.data.offline.VaultCodec
import com.dossiermd.notify.RouteRecorder
import com.google.gson.reflect.TypeToken
import java.security.GeneralSecurityException
import java.security.ProviderException
import java.util.Base64
import javax.crypto.SecretKey
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.withContext

/**
 * Device-local workout-logger persistence (the [com.dossiermd.data.TokenStore] DataStore
 * pattern, but UI-side): the in-progress **workout draft** (so a live session survives
 * rotation / process death and can be resumed — twin of web localStorage `dm.workout.draft`)
 * and the **exercise-picker favourites** (twin of web `dm.exercise.favs`). Both are
 * app-private device state, never synced; the draft is cleared on successful save, on an
 * explicit discard, and — with the recorded track — whenever the session ends (see [LocalPhi]).
 */
private val Context.workoutStore by preferencesDataStore(
    "mm_workout",
    // A damaged file can't be read again: start empty, or it would block every new recording.
    corruptionHandler = ReplaceFileCorruptionHandler { emptyPreferences() },
)

/** Every edit but [LocalPhi.clearAll]'s runs on IO. DataStore runs an edit in its caller's context,
 *  so one queued from Main while a sign-out holds the session monitor and waits behind it, with Main
 *  waiting for that monitor, would deadlock (see `TokenStore.editPrefs`). */
private suspend fun Context.editWorkoutStore(change: (MutablePreferences) -> Unit) {
    withContext(Dispatchers.IO) { workoutStore.edit { change(it) } }
}

// Key NAMES as constants so the PHI registry below can be asserted by a plain JVM unit test
// (the store itself needs a Context, which those tests don't have).
private const val DRAFT_KEY_NAME = "workout_draft"
private const val TRACK_KEY_NAME = "pending_track"

private val DRAFT_KEY = stringPreferencesKey(DRAFT_KEY_NAME)
private val TRACK_KEY = stringPreferencesKey(TRACK_KEY_NAME)
private val FAVS_KEY = stringPreferencesKey("exercise_favs")

/**
 * Every device-local store entry holding DECRYPTED user content — as opposed to display
 * preferences. Cleared as one whenever a session ends ([com.dossiermd.data.TokenStore.clear]),
 * so signing out on a shared phone leaves no medical data behind. Twin of the web registry
 * `LOCAL_PHI_KEYS` / `LOCAL_PHI_PREFIXES` in `web/src/lib/api.ts`.
 *
 * ADD A KEY HERE whenever a feature persists user content on the device — that is the whole
 * point of one list instead of a `remove` per feature. `exercise_favs` is deliberately absent:
 * a starred exercise name is a picker preference, and the web twin `dm.exercise.favs` is out of
 * the registry for the same reason.
 */
object LocalPhi {
    // TWIN: iOS Data/LocalPHI.swift. Never hold this monitor across body reads.
    private val publicationLock = Any()
    @Volatile var generation: Long = 0L
        private set
    fun withGeneration(expected: Long, publish: () -> Unit): Boolean = synchronized(publicationLock) {
        if (generation != expected) false else { publish(); true }
    }

    /** The registry, by key name — what a unit test can see without a Context. */
    val KEY_NAMES = listOf(DRAFT_KEY_NAME, TRACK_KEY_NAME)

    /**
     * Cache subdirectories holding DECRYPTED bytes, by name.
     *
     * `docs/` and `exports/` are the two roots `res/xml/file_paths.xml` exposes to the
     * FileProvider — opened documents, camera captures, meal photos, archive/backup ZIPs and the
     * audit JSON; `previews/` holds the document preview temp files and [SCANS_DIR] the document
     * scans. Before this list they survived sign-out, session rejection AND the duress decoy. That is the
     * on-device half of the rule `SECURITY.md` states for HTTP caches: a copy of decrypted content
     * outliving its session is the exact failure the encryption model exists to prevent. The
     * `exports/` case is the sharpest — it holds the whole portable archive of a family record.
     *
     * Anything the FileProvider can serve MUST be named here.
     */
    val CACHE_DIR_NAMES = listOf("docs", "exports", "previews", SCANS_DIR)

    /** The document scanner library (ML Kit) names this directory itself and never empties it. */
    const val SCANS_DIR = "mlkit_docscan_ui_client"

    /** The document-preview directory. Named so the one caller cannot spell it differently. */
    const val PREVIEWS_DIR = "previews"

    /** A registered cache subdirectory, created if absent. The ONE way to reach one, so a new
     *  writer cannot land somewhere [clearAll] does not sweep. */
    fun cacheDir(context: Context, name: String): java.io.File {
        require(name in CACHE_DIR_NAMES) { "$name is not a registered PHI cache directory" }
        return java.io.File(context.cacheDir, name).apply { mkdirs() }
    }

    /** How long a file opened in another app stays: that app may still be reading it (an email draft
     *  with the attachment), so a lock can't delete every file. */
    const val OPENED_FILE_MS = 60 * 60 * 1000L

    /** Before any file this process wrote: [cacheDir] is the only way to write one, except for a scan, and
     *  the start clean-up runs before a form can scan. */
    val startedAt = System.currentTimeMillis()

    /** An archive opened for an import. */
    const val IMPORT_PREFIX = "import-"

    /** A photo taken for an upload. */
    const val PHOTO_PREFIX = "photo_"

    /** No other app reads imports, photos and scans, so those that a killed app left behind go at the next
     *  start, whatever their age. A second window starts the view model again while a form of this process
     *  still needs its own. */
    fun clearLeftBehind(context: Context, before: Long = startedAt) {
        fun clear(dir: String, prefix: String) = cacheDir(context, dir)
            .listFiles { file -> file.name.startsWith(prefix) && file.lastModified() < before }?.forEach { it.delete() }
        clear("exports", IMPORT_PREFIX)
        clear("docs", PHOTO_PREFIX)
        clear(SCANS_DIR, "")
    }

    /** Delete the cached decrypted files older than [OPENED_FILE_MS], at an app lock, when the app
     *  starts and every few hours while it isn't used ([com.dossiermd.notify.OldFilesWorker]). A date
     *  over an hour ahead counts as old too: the clock was changed.
     *  iOS deletes its opened originals at once, because its share sheet closes with the lock.
     *
     *  A screen left in the background may still need its own files (a photo waiting for Upload, an open
     *  preview), so the background job passes [startedAt]: those written since then stay. */
    fun clearOldFiles(context: Context, keepOwnSince: Long = Long.MAX_VALUE) {
        for (name in CACHE_DIR_NAMES) {
            java.io.File(context.cacheDir, name).listFiles()?.forEach { file ->
                // One step with the lock: a new download can be renamed over an old file.
                synchronized(publicationLock) {
                    val modified = file.lastModified()
                    if (kotlin.math.abs(System.currentTimeMillis() - modified) > OPENED_FILE_MS &&
                        (modified < keepOwnSince || isSafeFileName(file.name))
                    ) {
                        file.deleteRecursively()
                    }
                }
            }
        }
    }

    /** Drop every entry in [KEY_NAMES]. Never throws: a session must end even if the store is
     *  unreadable (a failed clear is reported by nothing and must not block the sign-out).
     *
     *  **Stops the recorder first**. `pending_track` is written by
     *  [com.dossiermd.notify.GpsRecorderService], so clearing the key while the service is still
     *  running deletes a file that is refilled a second later — and the foreground notification
     *  ("Recording your route") stays in the shade above the login screen, still collecting fixes.
     *  Stopping the writer before the wipe is what makes this one call a complete teardown, which
     *  is the whole reason there is one list instead of a `remove` per feature. */
    suspend fun clearAll(context: Context) {
        synchronized(publicationLock) { generation++ }
        runCatching { HubShortcutFavorites.clear() }
        runCatching { HubLauncherShortcuts.clear(context) }
        SharingReceipts.clear()
        // In-memory only (never persisted), but it holds decrypted, human-readable titles
        // describing health data (VoiceAssistant.kt's "Captured this session" reassurance) — the
        // same class of content this whole registry exists to sweep. Cleared here, for free, on
        // all three existing callers (`clear()`, `rejectRefresh()`, the duress branch).
        runCatching { VoiceCaptureLog.clear() }
        // In-memory copies of files the user just uploaded, held until they are virus-checked.
        runCatching { com.dossiermd.data.PendingUploads.clear() }
        // The emergency-approval seqs this login has seen: not secret, but per user.
        runCatching { com.dossiermd.data.EmergencyApprovalSeqs.clear(context) }
        // "I agreed on this phone that the family may read my journal's words", per user.
        runCatching { JournalShareAgreement.clear(context) }
        // A minted AI-assistant token shown once on its screen (ui/AiAssistantsScreen.kt). The screen
        // also drops it on the session boundary; this is the backstop. TWIN: iOS onSessionEnding.
        runCatching { McpTokenState.clearAll() }
        runCatching { com.dossiermd.notify.GpsRecorderService.stop(context) }
        // `stop()` only unbinds the location listener. [com.dossiermd.notify.RouteRecorder] is a
        // PROCESS-global point list and `recording` stayed true, so a sign-out mid-run left both
        // behind — and `ExerciseScreen` draws the recorder card on exactly that flag, its Finish
        // button posting `RouteRecorder.points` against whichever member is selected NOW. The next
        // person to sign in on this phone was offered the previous person's route, home to home,
        // to save under their own name.
        runCatching { com.dossiermd.notify.RouteRecorder.discard() }
        runCatching {
            context.workoutStore.edit { prefs ->
                prefs.remove(DRAFT_KEY)
                prefs.remove(TRACK_KEY)
            }
        }
        TrackKey.delete()
        // CONTENTS only, per directory. Per-directory `runCatching` so an unreadable `docs/` cannot
        // skip `exports/` — which is the one holding the whole portable archive. The directories
        // themselves stay: `DocumentPreviewFile` uses `createTempFile`, which throws if its
        // directory has vanished, and a FileProvider path bound to a missing cache dir has already
        // cost this app one shipped-dead feature.
        //
        // NO `withContext(Dispatchers.IO)` here, deliberately. This runs inside
        // `TokenStore.clearValue()`, i.e. inside `synchronized(sessionMutationLock) { runBlocking
        // { … } }`, and is reached from OkHttp's AuthInterceptor thread on the session-rejection
        // path — wanting an IO thread while that monitor is held is the deadlock
        // `TokenStore.announceRejection` documents. These are a handful of unlink(2) calls on the
        // caller's thread; the one caller that IS on the main thread (the duress branch in
        // `MainViewModel`) hops for itself.
        synchronized(publicationLock) {
        for (name in CACHE_DIR_NAMES) {
            runCatching {
                java.io.File(context.cacheDir, name).listFiles()?.forEach { it.deleteRecursively() }
            }
        }
        }
    }
}

private val gson = AppGson

/** One set's editor state, serialised exactly as typed (display-unit strings, not kg). */
data class WorkoutDraftSet(
    val setType: String = "working",
    val completed: Boolean = false,
    val weight: String = "",
    val reps: String = "",
    val distanceKm: String = "",
    val duration: String = "",
    val rpe: String = "",
    val rir: String = "",
)

data class WorkoutDraftExercise(
    val catalogItemId: String? = null,
    val name: String,
    val measurementType: String = "weight_reps",
    val restSeconds: String = "",
    val supersetGroup: Int? = null,
    val sets: List<WorkoutDraftSet> = emptyList(),
)

/** The whole in-progress editor, incl. startedAt + member. */
data class WorkoutDraftData(
    val familyId: String,
    val memberId: String,
    val day: String,
    val live: Boolean = false,
    val startedAtMs: Long = 0L,
    val finishedAtMs: Long? = null,
    val title: String = "",
    val activity: String = "strength_training",
    val notes: String = "",
    val studio: String = "",
    val instructor: String = "",
    val durationInput: String = "",
    val exercises: List<WorkoutDraftExercise> = emptyList(),
    val submissionKey: String? = null,
    val submissionBody: String? = null,
    val ownerUserId: String? = null,
)

object WorkoutDraftStore {
    fun toJson(draft: WorkoutDraftData): String = gson.toJson(draft)

    fun fromJson(json: String?): WorkoutDraftData? =
        json?.let { runCatching { gson.fromJson(it, WorkoutDraftData::class.java) }.getOrNull() }

    /** Two versions of one workout: the editor gives each workout its own [WorkoutDraftData.submissionKey]. */
    fun sameWorkout(a: String, b: String): Boolean =
        a == b || fromJson(a)?.submissionKey.let { it != null && it == fromJson(b)?.submissionKey }

    suspend fun save(context: Context, json: String) {
        context.editWorkoutStore { it[DRAFT_KEY] = json }
    }

    suspend fun load(context: Context): WorkoutDraftData? =
        fromJson(context.workoutStore.data.first()[DRAFT_KEY])

    suspend fun clear(context: Context) {
        context.editWorkoutStore { it.remove(DRAFT_KEY) }
    }

    /** A delayed acknowledgement may clear only its own capture, never a newer draft. */
    suspend fun clearCapture(context: Context, submissionKey: String) {
        context.editWorkoutStore {
            if (fromJson(it[DRAFT_KEY])?.submissionKey == submissionKey) it.remove(DRAFT_KEY)
        }
    }
}

/** A GPS track not saved as a workout yet (a failed save never discards a recording).
 *  Persisted every [CHECKPOINT_INTERVAL_MS] while recording, then on Finish BEFORE the upload
 *  attempt, and cleared only on a 2xx or an explicit user discard, so rotation / process death
 *  can't destroy a recorded route. */
data class PendingTrackData(
    val points: List<RoutePoint> = emptyList(),
    val startMs: Long = 0L,
    val endedAt: String = "",
    val activity: String = "running",
    /** The person it was recorded for, and the only one it may be saved to. */
    val memberId: String = "",
    /** Written while still recording: seen after a restart, the app closed before Finish. */
    val interrupted: Boolean = false,
)

/** How far the copy on disk may fall behind a running recording. */
const val CHECKPOINT_INTERVAL_MS = 30_000L

/** The one stored track, sealed under [TrackKey]: a route usually starts and ends at home. */
object PendingTrackStore {
    private val AAD = "gps-track:v1".toByteArray()

    fun toJson(t: PendingTrackData): String = gson.toJson(t)

    fun fromJson(json: String): PendingTrackData = gson.fromJson(json, PendingTrackData::class.java)

    /** Two versions of one recording: a checkpoint and what followed it. */
    fun sameRoute(a: String, b: String): Boolean = a == b || fromJson(a).startMs == fromJson(b).startMs

    /** The sealing key. Tests replace it: Robolectric has no Android Keystore. */
    @Volatile internal var key: () -> SecretKey = TrackKey::get

    /** Keep a finished track. It replaces whatever is stored, so a key that will not seal has nothing
     *  left to protect: it is replaced too, rather than making the recording impossible to finish. */
    suspend fun save(context: Context, t: PendingTrackData) {
        val generation = LocalPhi.generation
        try {
            write(context, t, generation) { true }
        } catch (e: Exception) {
            // The Keystore reports a broken key as either kind.
            if (e !is GeneralSecurityException && e !is ProviderException) throw e
            // A sign-out deletes the key too: never seal the route again under a new one after it.
            if (LocalPhi.generation != generation) throw e
            TrackKey.delete()
            write(context, t, generation) { true }
        }
    }

    /** Keep the running recording. Skipped once Finish, Discard or a sign-out has begun, checked
     *  inside the edit (edits run one at a time), so a late one never replaces the finished track
     *  or brings back a deleted one. Call on the main thread, which owns the recorder; a hold, which
     *  ends the session anyway, calls it from its own. */
    suspend fun checkpoint(context: Context) {
        if (!RouteRecorder.recording) return
        val points = RouteRecorder.points.toList()
        val last = points.lastOrNull() ?: return
        val startMs = RouteRecorder.startedAtMs
        val track = PendingTrackData(
            points = points,
            startMs = startMs,
            endedAt = java.time.Instant.ofEpochMilli(last.t?.let { (it * 1000).toLong() } ?: startMs).toString(),
            activity = RouteRecorder.activity,
            memberId = RouteRecorder.memberId,
            interrupted = true,
        )
        write(context, track, LocalPhi.generation) {
            RouteRecorder.recording && !RouteRecorder.closing && RouteRecorder.startedAtMs == startMs
        }
    }

    private suspend fun write(context: Context, t: PendingTrackData, generation: Long, stillWanted: () -> Boolean) {
        withContext(Dispatchers.IO) {
            val blob = VaultCodec.sealWith(VaultCodec.KEYSTORE_VERSION, key(), toJson(t).toByteArray(), AAD)
            val sealed = Base64.getEncoder().encodeToString(blob)
            context.editWorkoutStore {
                if (LocalPhi.generation == generation && stillWanted()) it[TRACK_KEY] = sealed
            }
        }
    }

    /** Null when no track is stored. Throws when one is stored but cannot be opened. */
    suspend fun load(context: Context): PendingTrackData? {
        val sealed = context.workoutStore.data.first()[TRACK_KEY] ?: return null
        return withContext(Dispatchers.IO) {
            val json = checkNotNull(
                VaultCodec.openStrict(VaultCodec.KEYSTORE_VERSION, key(), Base64.getDecoder().decode(sealed), AAD),
            ) { "the stored track is malformed" }
            fromJson(String(json))
        }.takeIf { it.points.isNotEmpty() }
    }

    suspend fun clear(context: Context) {
        context.editWorkoutStore { it.remove(TRACK_KEY) }
        TrackKey.delete()
    }
}

/** A favourited exercise — enough to add it to a workout without a catalog round-trip. */
data class FavouriteExercise(
    val name: String,
    val measurementType: String = "weight_reps",
    val catalogItemId: String? = null,
)

object ExerciseFavourites {
    private val listType = object : TypeToken<List<FavouriteExercise>>() {}.type

    suspend fun load(context: Context): List<FavouriteExercise> =
        runCatching {
            gson.fromJson<List<FavouriteExercise>>(context.workoutStore.data.first()[FAVS_KEY], listType)
        // Read-safe: this device's own starred list; unreadable means nothing is starred.
        }.getOrNull().orEmpty()

    /** Star/unstar by name (case-insensitive) — returns the new list. */
    suspend fun toggle(context: Context, fav: FavouriteExercise): List<FavouriteExercise> {
        val current = load(context)
        val next =
            if (current.any { it.name.equals(fav.name, ignoreCase = true) }) {
                current.filterNot { it.name.equals(fav.name, ignoreCase = true) }
            } else {
                current + fav
            }
        context.editWorkoutStore { it[FAVS_KEY] = gson.toJson(next) }
        return next
    }
}
