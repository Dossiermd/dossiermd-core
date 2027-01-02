package com.dossiermd.ui

import android.graphics.BitmapFactory
import androidx.compose.foundation.Image
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.key
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import com.dossiermd.ui.theme.Tone
import com.dossiermd.ui.theme.toneTint
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.PendingUploads
import com.dossiermd.data.offline.OfflinePolicy
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext

/**
 * Shared person avatar — the photo (fetched through the authenticated, decrypted
 * photo endpoint) or a reserved, deterministic generated avatar (the person's
 * initials on a seeded flat theme tint) as a fallback. One component, used in the
 * people list, tree, and person header (per the "one concept, one component" rule).
 *
 * The generated avatar uses the EXACT same algorithm as the web app
 * (`web/src/lib/avatar.ts`), seeded on the (normalised) display NAME, so a person
 * keeps its deterministic color family across clients. Android paints the design tint;
 * the older web/iOS gradient presentation is tracked as an issue. A real uploaded photo wins.
 */
@Composable
fun MemberAvatar(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    name: String,
    hasPhoto: Boolean,
    size: Dp = 40.dp,
    onReadFailure: (Throwable) -> Unit = {},
    // The member's `photo_scan_status`. While "pending" the server would answer 409 for the photo,
    // so it is never asked: the uploader's own local copy shows, anyone else the generated avatar.
    photoScanStatus: String? = null,
) {
    // Once the server reports the photo settled, the uploader's local copy has done its job.
    LaunchedEffect(memberId, photoScanStatus) {
        if (photoScanStatus != null && photoScanStatus != "pending") PendingUploads.evict(memberId)
    }
    if (!hasPhoto) {
        GeneratedCircle(name, size)
        return
    }
    if (photoScanStatus == "pending") {
        // Keyed on the cached bytes' identity too: a second replacement while the first is still
        // pending keeps the status "pending" and must show the NEW local image.
        val bytes = PendingUploads.get(memberId)?.first
        val local = remember(memberId, bytes) {
            bytes?.let { decodeSampledAvatar(it)?.asImageBitmap() }
        }
        if (local != null) {
            Image(
                bitmap = local,
                contentDescription = name,
                contentScale = ContentScale.Crop,
                modifier = Modifier.size(size).clip(CircleShape),
            )
        } else {
            GeneratedCircle(name, size)
        }
        return
    }
    if (!isFileServable(photoScanStatus)) { GeneratedCircle(name, size); return }
    // Serve from a process-lifetime cache so a photo isn't re-downloaded + re-decoded on every
    // navigation; on a cache miss, decode DOWNSAMPLED to ~avatar resolution (not the full 12 MP
    // source). The cache is evicted on photo change via [invalidateMemberAvatar]. `initialValue`
    // is the cached bitmap (if any); the block re-runs on first composition but short-circuits.
    //
    // Keyed on the recovery sweep like every `load()`: keyed on the member alone, a failed avatar
    // was the one read on screen that did not come back when the app did. A photo that could not
    // REACH DossierMD is not asked for again until that sweep or the retry window ([avatarFailures])
    // — it used to be re-requested every time its row re-entered composition, each one a request
    // held open on a network that is not answering. Only that class: a sweep is what repairs it,
    // whereas a JSON 401/403 is the server answering, and the owner's own "Try again" must re-read it.
    //
    // A composition group per member, not only an effect key: `produceState` keeps its value across
    // key changes, so a slot handed another member (the shell's person chip on a route with no
    // member argument) kept A's bitmap, the cache-hit check below returned early, and A's photo was
    // painted under B's name. Each member now starts from its own cache entry.
    val recoveryVersion = OfflineState.recoveryVersion
    val bitmap by key(memberId) {
        produceState<ImageBitmap?>(initialValue = avatarCache.get(memberId), recoveryVersion) {
            if (value != null) return@produceState // cache hit — nothing to fetch
            if (failedRecently(memberId, recoveryVersion)) return@produceState
            // Bounded like every screen read. The photo endpoint is `@Streaming`, so its bytes arrive
            // AFTER the suspend call returned, where that call's cancellation no longer reaches: the
            // read is interruptible so the deadline still ends a body a proxy trickles a byte at a
            // time (each byte resets OkHttp's per-read timer). The body is closed on IO, never on Main.
            val fetched = boundedRead {
                withContext(Dispatchers.IO) {
                    repo.api.memberPhoto(familyId, memberId).use { body ->
                        runInterruptible { decodeSampledAvatar(body.bytes())?.asImageBitmap() }
                    }
                }
            }
            fetched.onSuccess { loaded -> value = loaded?.also { avatarCache.put(memberId, it) } }
            fetched.onFailure { error ->
                if (OfflinePolicy.isUnreachable(error)) {
                    avatarFailures.put(memberId, AvatarFailure(recoveryVersion, OfflineState.nowMs()))
                }
                onReadFailure(error)
            }
        }
    }
    val bmp = bitmap
    if (bmp != null) {
        Image(
            bitmap = bmp,
            contentDescription = name,
            contentScale = ContentScale.Crop,
            modifier = Modifier.size(size).clip(CircleShape),
        )
    } else {
        GeneratedCircle(name, size)
    }
}

/** A reserved deterministic avatar: the person's initials on a seeded flat theme tint.
 *  Public for name-only contexts with no member id (e.g. a care provider row) — the
 *  Android twin of the web `GeneratedAvatar`. */
@Composable
fun GeneratedCircle(name: String, size: Dp, provider: Boolean = false) {
    val tone = remember(name) { generatedAvatarTone(name) }
    Box(
        modifier = Modifier.size(size).clip(CircleShape).background(toneTint(tone)),
        contentAlignment = Alignment.Center,
    ) {
        Text(
            // A provider's title never becomes initials; the tone above keeps the full name.
            initials(name, provider),
            color = MaterialTheme.colorScheme.onSurface,
            fontWeight = FontWeight.SemiBold,
            // Initials are part of the fixed-size avatar graphic, like its photo replacement.
            // Keep them inside the circle; the adjacent person's name follows system text size.
            fontSize = with(LocalDensity.current) { (size * 0.4f).toSp() },
            lineHeight = with(LocalDensity.current) { (size * 0.55f).toSp() },
            maxLines = 1,
        )
    }
}

// ~2× the largest avatar (56dp header) at high density — a member photo can be 12 MP, which
// wastes memory + decode time when it renders in a ≤56dp circle. Decoding to this target keeps
// every avatar crisp while staying tiny (a 256² ARGB bitmap is ~256 KB).
private const val AVATAR_TARGET_PX = 256

// Process-lifetime avatar cache (keyed by memberId) — bounded by count so it can't grow without
// limit. Invalidated on a photo change via [invalidateMemberAvatar].
private val avatarCache = object : android.util.LruCache<String, ImageBitmap>(64) {}

// The negative side (memberId → when, and under which [OfflineState.recoveryVersion], a photo failed
// to reach DossierMD): not re-requested until [failedRecently] lapses, whichever composition asks.
// Same bound.
private class AvatarFailure(val recoveryVersion: Long, val atMs: Long)

private val avatarFailures = object : android.util.LruCache<String, AvatarFailure>(64) {}

/**
 * Whether [memberId]'s photo failed under this [recoveryVersion] less than
 * [OfflinePolicy.RECOVERY_RETRY_MAX_MS] ago — the slowest the recovery loop itself retries.
 *
 * Bounded in time as well as by the sweep because the photo is not a vaulted read: a failure on it
 * alone (a 502 while a server restarts, a read that ran out its deadline on a slow link) never takes
 * the app offline, so no sweep follows, and a version-only entry showed the photo as "no photo" for
 * the rest of the process. A wall clock stepped backwards asks again rather than suppressing.
 */
private fun failedRecently(memberId: String, recoveryVersion: Long): Boolean {
    val failure = avatarFailures.get(memberId) ?: return false
    return failure.recoveryVersion == recoveryVersion &&
        (OfflineState.nowMs() - failure.atMs) in 0 until OfflinePolicy.RECOVERY_RETRY_MAX_MS
}

/** Drop a member's cached avatar so the next render re-fetches/re-decodes — call after uploading
 *  or replacing that person's photo (has_photo stays true, so the key alone can't detect it). */
fun invalidateMemberAvatar(memberId: String) {
    avatarCache.remove(memberId)
    avatarFailures.remove(memberId)
}

/** Decode the photo bytes downsampled (inSampleSize) to roughly [AVATAR_TARGET_PX], reading the
 *  source bounds first so a large photo never fully decodes into memory. */
private fun decodeSampledAvatar(bytes: ByteArray): android.graphics.Bitmap? {
    if (!hasRasterSignature(bytes)) return null
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    val smaller = minOf(bounds.outWidth, bounds.outHeight)
    var sample = 1
    if (smaller > 0) {
        while (smaller / (sample * 2) >= AVATAR_TARGET_PX) sample *= 2
    }
    val opts = BitmapFactory.Options().apply { inSampleSize = sample }
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
}

// Leading provider titles dropped from INITIALS only; the colour seed keeps the full name.
// Twins: web lib/avatar.ts PROVIDER_TITLES ↔ iOS UI/MemberAvatar.swift providerTitles.
private val PROVIDER_TITLES = setOf("dr", "dr.", "prof", "prof.")
/** What JavaScript's `\s` matches. */
internal val WEB_SPACE =
    Regex("[\\u0009-\\u000D\\u0020\\u00A0\\u1680\\u2000-\\u200A\\u2028\\u2029\\u202F\\u205F\\u3000\\uFEFF]+")

/** Up to two initials. Default: the generic person rule ("?" for a blank name). `provider`
 *  first drops leading whole Dr/Dr./Prof/Prof. tokens (any case, repeated); "?" when nothing
 *  is left. Twins: web lib/avatar.ts `initials(name, {provider})` ↔ iOS
 *  UI/MemberAvatar.swift `initials(_:provider:)` — same vectors in all three suites. */
fun initials(name: String, provider: Boolean = false): String {
    if (!provider) {
        return name.trim().split(" ").filter { it.isNotBlank() }.take(2)
            .joinToString("") { it.first().uppercaseChar().toString() }
            .ifBlank { "?" }
    }
    // JavaScript's `\s` set (NBSP included), as web /\s+/ and iOS providerSpaces split on.
    return name.split(WEB_SPACE).filter { it.isNotEmpty() }
        .dropWhile { it.lowercase() in PROVIDER_TITLES }
        .take(2)
        .joinToString("") { String(Character.toChars(it.codePointAt(0))).uppercase() }
        .ifEmpty { "?" }
}


/** The avatar hue for a name (0..359) — the single seed both the avatar gradient
 *  and per-member accent colours derive from, so a person's calendar dot matches
 *  their avatar. Same hash as `generatedAvatar` / `web/src/lib/avatar.ts`. */
// A small MUTED editorial palette (teal/sage/clay/ochre/plum/steel) — the reskin's accent
// hues at low saturation, selected by the name hash. Keep byte-for-byte identical to
// web/src/lib/avatar.ts (AVATAR_HUES + the `h % size` selection).
private val AVATAR_HUES = intArrayOf(174, 152, 16, 38, 288, 210)

fun avatarHue(name: String): Int {
    var h = 0
    for (c in name.trim().lowercase()) h = (h * 31 + c.code) and 0x7fffffff
    return AVATAR_HUES[h % AVATAR_HUES.size]
}

/** A stable, saturated accent colour for a member, seeded on the same hue as their
 *  avatar — used for calendar event dots so whose-event-is-whose reads at a glance. */
fun memberAccentColor(name: String): Color = Color.hsl(avatarHue(name).toFloat(), 0.62f, 0.50f)

/** Android design presentation: keep the cross-client hash/hue choice, paint a flat theme tint.
 * Uploaded photos and calendar memberAccentColor are unaffected. */
internal fun generatedAvatarTone(name: String): Tone = when (avatarHue(name)) {
    174 -> Tone.TEAL
    152 -> Tone.SAGE
    16 -> Tone.CLAY
    38 -> Tone.OCHRE
    288 -> Tone.PLUM
    else -> Tone.STEEL
}
