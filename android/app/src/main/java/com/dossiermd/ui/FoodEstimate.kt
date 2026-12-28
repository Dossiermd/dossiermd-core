package com.dossiermd.ui

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.net.Uri
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.Image
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.MutableState
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.ImageBitmap
import androidx.compose.ui.graphics.asImageBitmap
import androidx.compose.ui.layout.ContentScale
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import androidx.core.content.ContextCompat
import com.dossiermd.data.AppGson
import com.dossiermd.data.DossierMDRepository
import com.dossiermd.data.EstimatedItemOut
import com.dossiermd.data.FoodEntryBatch
import com.dossiermd.data.FoodEntryItem
import com.dossiermd.data.FoodEstimateRequest
import com.dossiermd.data.FoodEstimateStatusOut
import com.dossiermd.data.Nutrients
import com.dossiermd.ui.design.AlertDialog
import com.dossiermd.ui.design.Button
import com.dossiermd.ui.design.OutlinedButton
import com.dossiermd.ui.design.TextButton
import com.dossiermd.ui.design.OutlinedTextField
import com.dossiermd.ui.theme.Tone
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.NonCancellable
import okio.ByteString.Companion.toByteString
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlin.math.roundToInt

// Twins: web AddFoodDialog EstimateTab ↔ iOS FoodEstimateDialog.swift.
internal fun photoEstimateAvailable(policyAllowed: Boolean, status: FoodEstimateStatusOut?): Boolean =
    policyAllowed && status?.photo == true

/**
 * Log a meal by describing it or photographing the plate: the server PROPOSES rows, the user
 * edits them, and only the confirm writes anything. The confirm step is a compliance control —
 * what persists is user-entered data the model pre-filled — so there is deliberately no
 * one-tap "save all" here.
 *
 * The camera is gated twice (the `food_estimate_photo` flag AND the deployment probe's
 * `photo`), because a default install has no vision model: hidden beats shown-and-broken.
 * The description box never waits on the probe.
 */
@Composable
internal fun EstimateTab(
    repo: DossierMDRepository,
    familyId: String,
    memberId: String,
    day: String,
    meal: String,
    status: FoodEstimateStatusOut?,
    photoAllowed: Boolean,
    photoId: String?,
    onPhotoUploaded: (String) -> Unit,
    onDiscardPhoto: () -> Unit,
    onSaved: () -> Unit,
    retainedMemory: CreateFormMemory? = null,
    // The photo a meal was sent with, so not one to delete: the meal may be saved although its answer
    // was lost. Held next to [photoId], so it lasts as long.
    sentPhotoId: MutableState<String?> = remember { mutableStateOf(null) },
) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val memory = retainedMemory ?: rememberCreateFormMemory(repo, familyId, listOf(memberId, "food-estimate"))
    val write = rememberCreateFormWrite(repo, familyId, "food-estimate", memory = memory)
    // The plate photo is its own keyed attempt, separate from the batch's key.
    val photoWrite = rememberCreateFormWrite(repo, familyId, "meal-photo", memory = memory,
        failureMessage = { e, fallback ->
            val http = e as? retrofit2.HttpException
            if (http == null) friendlyWriteError(e, fallback)
            // Read-safe: an error body, not a read; blank falls back to the general message.
            else estimateErrorMessage(http.code(), runCatching { http.response()?.errorBody()?.string() }.getOrNull().orEmpty())
        })
    var description by memory.state("estimate-description") { "" }
    val rows by memory.state("estimate-rows") { mutableStateListOf<EstimateRow>() }
    var disclosure by memory.state("estimate-disclosure") { "" }
    var message by remember { mutableStateOf<String?>(null) }
    var busy by remember { mutableStateOf(false) }
    val locked = busy || write.editsLocked || photoWrite.editsLocked
    var consentOpen by remember { mutableStateOf(false) }
    val captured = rememberCapturedFiles()
    // Held so granting consent can re-run the request that triggered the 409.
    var retryAfterConsent by remember { mutableStateOf(false) }

    // Once the photo's estimate failed, a description is used instead: the way on that the messages offer.
    var photoFailed by remember { mutableStateOf(false) }

    /** Web and iOS delete it too. A failure is silent: the server removes an unused photo within a day or so. */
    fun discardPhoto() {
        photoFailed = false
        val id = photoId ?: return
        onDiscardPhoto()
        if (id == sentPhotoId.value) return
        // Started at once and not cancelled, so closing the dialog doesn't stop it.
        scope.launch(start = CoroutineStart.UNDISPATCHED) {
            withContext(NonCancellable) { runCatching { repo.api.deleteMealPhoto(familyId, id) } }
        }
    }

    fun estimate() {
        val text = description.trim()
        // The server takes one of the two, and the photo wins. TWIN: iOS requestEstimate.
        val photo = photoId.takeUnless { photoFailed && text.isNotEmpty() }
        scope.launch {
            busy = true
            message = null
            val res = runCatching {
                repo.api.foodEstimate(
                    familyId,
                    FoodEstimateRequest(
                        member_id = memberId,
                        description = if (photo == null) text.ifBlank { null } else null,
                        meal_photo_id = photo,
                    ),
                )
            }
            busy = false
            res.fold(
                onSuccess = { out ->
                    disclosure = out.ai_disclosure
                    rows.clear()
                    rows.addAll(out.items.map { EstimateRow(it) })
                    if (out.items.isEmpty()) {
                        message = "We couldn't pick anything out of that — try naming the foods."
                        if (photo != null) discardPhoto() // it holds no food, so the text is next
                    }
                },
                onFailure = { e ->
                    val http = e as? retrofit2.HttpException
                    // Read-safe: an error body, not a read; blank falls back to the general message.
                    val body = runCatching { http?.response()?.errorBody()?.string() }.getOrNull().orEmpty()
                    if (http?.code() == 409 && body.contains("ai_photo_consent_required")) {
                        consentOpen = true
                    } else {
                        message = estimateErrorMessage(http?.code(), body)
                        // Unreadable or no longer on the server, so of no use for the meal either.
                        if (photo != null && http?.code() in setOf(404, 422)) discardPhoto()
                        else if (photo != null) photoFailed = true
                    }
                },
            )
        }
    }

    /** The transcoded JPEG and the person/day/meal freeze once; a lost answer keeps
     *  the photo controls locked with Retry of the same bytes and key, and the server replays the
     *  stored photo rather than a second blob. A local transcode failure never starts HTTP. */
    fun upload(uri: Uri) {
        if (locked) return
        scope.launch {
            busy = true
            message = null
            val bytes = withContext(Dispatchers.IO) { transcodeMealPhoto(context, uri) }
            captured.deleteAllBut(null)
            busy = false
            if (bytes == null) {
                message = "We couldn't read that photo."
                return@launch
            }
            discardPhoto() // replacing a picture drops the one already uploaded
            val frozen = WriteSnapshot(WriteOwner(repo.tokens.formEpoch.value,
                repo.offlineScope()?.first.orEmpty(), familyId, memberId, "meal-photos"),
                AppGson.toJson(MealPhotoFields(memberId, day, meal)),
                photoWrite.snapshot?.key ?: newCreateKey(),
                photoWrite.snapshot?.capturedAtEpochMs ?: com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs(),
                WriteUpload(listOf(WriteUploadPart("file", "meal.jpg", "image/jpeg", bytes.toByteString()))))
            var uploaded: String? = null
            photoWrite.runKeyed(frozen, write = { sending ->
                if (OfflineState.offline) throw com.dossiermd.data.offline.KnownOfflineException()
                val fields = sending.decoded<MealPhotoFields>()
                val photo = try {
                    repo.uploadMealPhoto(sending.owner.familyId, fields.member_id, fields.logged_on, fields.meal,
                        requireNotNull(sending.upload).parts.single().bytes, idempotencyKey = sending.key)
                } catch (refused: retrofit2.HttpException) {
                    // A definite refusal (policy, rate limit, unreadable image) stored nothing: the tab
                    // stays editable under the same key. TWIN: iOS uploadPhoto / web EstimateTab upload.
                    if (!isDefiniteRefusal(refused)) throw refused
                    throw LocalWriteRefusal(estimateErrorMessage(refused.code(),
                        // Read-safe: an error body, not a read; blank falls back to the general message.
                        runCatching { refused.response()?.errorBody()?.string() }.getOrNull().orEmpty()))
                }
                validateFormReceipt(photo)
                uploaded = photo.id
                com.dossiermd.data.QuickLogOutcome.SYNCED
            }, onSuccess = { uploaded?.let(onPhotoUploaded) })
        }
    }

    var captureUri by remember { mutableStateOf<Uri?>(null) }
    val takePhoto = rememberLauncherForActivityResult(ActivityResultContracts.TakePicture(), afterUnlock { ok ->
        val u = captureUri
        if (ok && u != null) upload(u) else captured.deleteAllBut(null)
    })
    val pickPhoto = rememberLauncherForActivityResult(ActivityResultContracts.GetContent(), afterUnlock { uri ->
        if (uri != null) upload(uri)
    })
    // The app declares CAMERA, so the capture intent needs the runtime grant before it launches.
    val cameraPermission = rememberLauncherForActivityResult(
        ActivityResultContracts.RequestPermission(),
    ) { granted ->
        if (granted) {
            val uri = captured.newPhoto()
            captureUri = uri
            takePhoto.launch(uri)
        } else {
            message = "Camera access is off — choose a photo instead, or describe your meal."
        }
    }
    fun capture() {
        val granted = ContextCompat.checkSelfPermission(context, Manifest.permission.CAMERA) ==
            PackageManager.PERMISSION_GRANTED
        if (!granted) {
            cameraPermission.launch(Manifest.permission.CAMERA)
            return
        }
        val uri = captured.newPhoto()
        captureUri = uri
        takePhoto.launch(uri)
    }

    Column(verticalArrangement = Arrangement.spacedBy(8.dp)) {
        if (rows.isEmpty()) {
            OutlinedTextField(
                value = description,
                onValueChange = { description = it },
                enabled = !locked,
                label = { Text("Describe your meal") },
                placeholder = { Text("e.g. 2 eggs, wholemeal toast, black coffee") },
                minLines = 2,
                modifier = Modifier.fillMaxWidth(),
            )
            if (photoAllowed) {
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    OutlinedButton(
                        onClick = { capture() },
                        enabled = !locked,
                        modifier = Modifier.weight(1f),
                    ) { Text("Photograph the plate") }
                    OutlinedButton(
                        onClick = { pickPhoto.launch("image/*") },
                        enabled = !locked,
                        modifier = Modifier.weight(1f),
                    ) { Text("Choose a photo") }
                }
            }
            photoId?.let { pid ->
                Row(
                    Modifier.fillMaxWidth(),
                    verticalAlignment = Alignment.CenterVertically,
                    horizontalArrangement = Arrangement.spacedBy(12.dp),
                ) {
                    MealPhotoThumbnail(repo, familyId, pid, size = 56.dp)
                    TextButton(enabled = !locked, onClick = { discardPhoto() }) { Text("Remove photo") }
                }
            }
            Button(
                onClick = { estimate() },
                enabled = !locked && (description.isNotBlank() || photoId != null),
                modifier = Modifier.fillMaxWidth(),
            ) { Text(if (busy) "Working…" else "Estimate") }
            message?.let { MutedText(it) }
            MedicalDisclaimer(ESTIMATE_DISCLAIMER)
        } else {
            MutedText("Check and correct these — nothing is logged until you confirm.")
            rows.forEach { row ->
                EstimateRowEditor(row, locked = locked, onRemove = { rows.remove(row) })
            }
            if (disclosure.isNotBlank()) MutedText(disclosure)
            MedicalDisclaimer(ESTIMATE_DISCLAIMER)
            message?.let { MutedText(it) }
            Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                OutlinedButton(
                    onClick = { rows.clear(); message = null; discardPhoto() },
                    enabled = !locked,
                    modifier = Modifier.weight(1f),
                ) { Text("Start over") }
                Button(
                    onClick = {
                        val entries = rows.map { it.toItem() }
                        if (locked || entries.any { it == null }) return@Button
                        val captured = FoodEntryBatch(
                            member_id = memberId, logged_on = day, meal = meal, meal_photo_id = photoId,
                            entries = entries.map { requireNotNull(it) },
                        )
                        sentPhotoId.value = photoId
                        val prior = write.snapshot
                        val attempt = WriteSnapshot(WriteOwner(repo.tokens.formEpoch.value,
                            repo.offlineScope()?.first.orEmpty(), familyId, memberId, "food-entries/batch"),
                            AppGson.toJson(captured), prior?.key ?: newCreateKey(),
                            prior?.capturedAtEpochMs ?: com.dossiermd.data.offline.RetryClock.SYSTEM.wallMs())
                        write.runKeyed(attempt, write = { frozen ->
                            if (OfflineState.offline) throw com.dossiermd.data.offline.KnownOfflineException()
                            repo.api.logFoodBatch(frozen.owner.familyId, frozen.requestBody(), frozen.key)
                                .verifiedFor(frozen.owner.subjectId)
                            com.dossiermd.data.QuickLogOutcome.SYNCED
                        }, onSuccess = { onSaved() })
                    },
                    enabled = !locked && rows.all { it.toItem() != null },
                    modifier = Modifier.weight(1f),
                ) { Text(if (busy) "Saving…" else "Save ${rows.size} item(s)") }
            }
        }
    }

    // Each attempt offers Retry only while it can be retried, so the photo's and the batch's
    // recovery lines never show two Retry buttons at once.
    FormActionMessage(error = photoWrite.error, onRetry = photoWrite.replayAction,
        failureRevision = photoWrite.failureRevision, onStartNewAfterReview = photoWrite.startNewAction)
    FormActionMessage(error = write.error, onRetry = write.retryAction,
        failureRevision = write.failureRevision, onStartNewAfterReview = write.startNewAction)

    fun declineConsent() { consentOpen = false; photoFailed = true }
    if (consentOpen) {
        AlertDialog(
            onDismissRequest = ::declineConsent,
            confirmButton = {
                TextButton(onClick = {
                    consentOpen = false
                    scope.launch {
                        val ok = runCatching { repo.api.grantFoodEstimateConsent(familyId) }
                        if (ok.isSuccess) {
                            retryAfterConsent = true
                        } else {
                            message = "Couldn't record your consent — please try again."
                        }
                    }
                }) { Text("Allow and continue") }
            },
            dismissButton = { TextButton(onClick = ::declineConsent) { Text("Not now") } },
            title = { Text("Send this photo for analysis?") },
            text = {
                Text(
                    "Reading the plate uses a model hosted by " +
                        "${status?.provider_host ?: "an external provider"}. Only the photo is sent — " +
                        "none of your records go with it. You can withdraw this at any time.",
                )
            },
        )
    }

    if (retryAfterConsent) {
        retryAfterConsent = false
        estimate()
    }
}

/** The frozen non-file fields of one meal-photo upload attempt. */
internal data class MealPhotoFields(val member_id: String, val logged_on: String, val meal: String)

/** The copy is informational, never directive — an estimate is not a measurement. */
private const val ESTIMATE_DISCLAIMER =
    "These numbers are a rough estimate, not a measurement. Check them before saving."

/** One proposed row while it is being reviewed. Everything is editable, because the review IS
 *  the control that keeps what gets stored user-entered data. */
private class EstimateRow(item: EstimatedItemOut) {
    val source = item.source
    val confidence = item.confidence
    val rawText = item.raw_text
    /** No nutrients came back: the fragment wasn't resolved, so the user has to say what it was. */
    val unresolved = item.nutrients == null
    var name by mutableStateOf(item.name)
    var quantity by mutableStateOf(formatDecimalInput(item.quantity))
    var unit by mutableStateOf(item.serving_unit)
    // Seeded over EVERY nutrient key, not just the ones the editor shows, so micronutrients the
    // catalog resolved survive an edit.
    val values = mutableStateMapOf<String, String>().apply {
        item.nutrients?.byKey()?.forEach { (k, v) -> put(k, formatDecimalInput(v)) }
    }

    fun toItem(): FoodEntryItem? {
        val amount = if (quantity.isBlank()) 1.0 else parseNumber(quantity) ?: return null
        if (values.values.any { nutritionNumberError(it) != null }) return null
        return FoodEntryItem(
            name = name.trim(), quantity = amount,
            serving_unit = unit.trim().ifBlank { "serving" },
            nutrients = nutrientsFromMap(values), source = source, confidence = confidence,
        )
    }
}

@Composable
private fun EstimateRowEditor(row: EstimateRow, locked: Boolean, onRemove: () -> Unit) {
    var open by remember { mutableStateOf(row.unresolved) }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        if (row.unresolved) {
            MutedText("We heard \"${row.rawText}\" but couldn't match it — fill in what it was.")
        }
        OutlinedTextField(
            enabled = !locked,
            value = row.name,
            onValueChange = { row.name = it },
            label = { Text("Food") },
            singleLine = true,
            modifier = Modifier.fillMaxWidth(),
        )
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Column(Modifier.weight(1f)) { EstNumberField("Amount", row.quantity, enabled = !locked) { row.quantity = it } }
            Column(Modifier.weight(1f)) {
                OutlinedTextField(
                    enabled = !locked,
                    value = row.unit,
                    onValueChange = { row.unit = it },
                    label = { Text("Unit") },
                    singleLine = true,
                    modifier = Modifier.fillMaxWidth(),
                )
            }
        }
        EstNumberField(
            "${NUTRIENT_LABELS["calories"]} (${NUTRIENT_UNITS["calories"]})",
            row.values["calories"] ?: "", enabled = !locked,
        ) { row.values["calories"] = it }
        TextButton(onClick = { open = !open }) {
            Text(if (open) "Hide the rest" else "Protein, carbs, fat…")
        }
        if (open) {
            for (k in MACRO_KEYS.filter { it != "calories" }) {
                EstNumberField("${NUTRIENT_LABELS[k]} (${NUTRIENT_UNITS[k]})", row.values[k] ?: "", enabled = !locked) {
                    row.values[k] = it
                }
            }
        }
        TextButton(enabled = !locked, onClick = onRemove) { Text("Remove this item") }
    }
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant)
}

/** The "Approximate" marker on a diary row. Text, never colour alone (high-contrast mode is
 *  binding), and its accessible name is the full provenance sentence from the shared twin. */
@Composable
internal fun ApproxChip(source: String?, hasPhoto: Boolean) {
    val label = foodSourceLabel(source, hasPhoto)
    Row(Modifier.semantics(mergeDescendants = true) { contentDescription = label }) {
        Pill("Approx", Tone.MUTED)
    }
}

/**
 * The plate photo attached to a diary row, fetched through the authenticated endpoint and
 * decoded downsampled into a process-lifetime cache — the [MemberAvatar] pattern, because a
 * diary day can show several of these on every scroll.
 */
@Composable
internal fun MealPhotoThumbnail(
    repo: DossierMDRepository,
    familyId: String,
    photoId: String,
    size: Dp = 40.dp,
) {
    val bitmap by produceState<ImageBitmap?>(initialValue = mealPhotoCache.get(photoId), photoId) {
        if (value != null) return@produceState
        value = runCatching {
            withContext(Dispatchers.IO) {
                val bytes = repo.api.mealPhoto(familyId, photoId).bytes()
                if (!hasRasterSignature(bytes)) return@withContext null
                decodeSampled(bytes, MEAL_THUMB_TARGET_PX)?.asImageBitmap()
                    ?.also { mealPhotoCache.put(photoId, it) }
            }
        }.getOrNull()
    }
    bitmap?.let {
        Image(
            bitmap = it,
            contentDescription = "Photo of this meal",
            contentScale = ContentScale.Crop,
            modifier = Modifier.size(size).clip(RoundedCornerShape(8.dp)),
        )
    }
}

private const val MEAL_THUMB_TARGET_PX = 256

private val mealPhotoCache = object : android.util.LruCache<String, ImageBitmap>(32) {}

/**
 * Longest edge of an uploaded plate photo. Binding on every client: the server accepts only
 * png/jpeg/webp and carries no HEIF decoder, so the phone re-encodes before upload — which is
 * what makes an iPhone-style HEIC pick work and puts every upload far under
 * LARGE_TRANSFER_BYTES, so the mobile-data confirm can never apply here.
 */
private const val MEAL_PHOTO_MAX_EDGE = 1024

private fun transcodeMealPhoto(context: Context, uri: Uri): ByteArray? {
    val bytes = runCatching {
        context.contentResolver.openInputStream(uri)?.use { it.readBytes() }
    }.getOrNull() ?: return null
    val decoded = decodeSampled(bytes, MEAL_PHOTO_MAX_EDGE) ?: return null
    val longest = maxOf(decoded.width, decoded.height)
    val scaled = if (longest > MEAL_PHOTO_MAX_EDGE) {
        val ratio = MEAL_PHOTO_MAX_EDGE.toFloat() / longest
        Bitmap.createScaledBitmap(
            decoded,
            (decoded.width * ratio).roundToInt().coerceAtLeast(1),
            (decoded.height * ratio).roundToInt().coerceAtLeast(1),
            true,
        )
    } else {
        decoded
    }
    val out = ByteArrayOutputStream()
    scaled.compress(Bitmap.CompressFormat.JPEG, 85, out)
    return out.toByteArray()
}

/** Read the source bounds first so a 12 MP capture never fully decodes into memory. */
private fun decodeSampled(bytes: ByteArray, targetPx: Int): Bitmap? {
    val bounds = BitmapFactory.Options().apply { inJustDecodeBounds = true }
    BitmapFactory.decodeByteArray(bytes, 0, bytes.size, bounds)
    val longest = maxOf(bounds.outWidth, bounds.outHeight)
    var sample = 1
    if (longest > 0) {
        while (longest / (sample * 2) >= targetPx) sample *= 2
    }
    val opts = BitmapFactory.Options().apply { inSampleSize = sample }
    return BitmapFactory.decodeByteArray(bytes, 0, bytes.size, opts)
}

/**
 * The ONE mapping of the estimator's documented failure codes to plain language — the same
 * table on web, Android and iOS. The body is read by the caller because an HttpException's
 * error body can only be consumed once. Nothing here ends the session: per OfflinePolicy only
 * an explicit 401/403 may.
 */
internal fun estimateErrorMessage(code: Int?, body: String): String =
    // The scan answers (409 file_scan_pending / 410 file_blocked) keep their own copy, and the
    // scanner-unavailable 503 must not be buried under "Photo estimation isn't available" below.
    scanErrorMessage(code ?: 0, serverDetail(body)) ?: when {
    // The photo's uploader hasn't agreed — never the caller's consent prompt.
    code == 409 && serverDetail(body) == "ai_photo_uploader_consent_required" -> PHOTO_UPLOADER_CONSENT_REQUIRED
    body.contains("image_unreadable") -> "We couldn't read that photo. Describe your meal instead."
    body.contains("image_processing_unavailable") -> PHOTO_UNAVAILABLE
    body.contains("malware_detected") -> "That photo failed a malware scan and wasn't saved."
    body.contains("malware_scanner_unavailable") -> "Couldn't scan the file for malware — please try again shortly."
    body.contains("read-only access") -> VIEW_ONLY_MESSAGE
    code == 413 -> "That photo is too large — take a new one and try again."
    code == 415 -> "That file isn't an image we can read."
    code == 422 -> "We couldn't read that photo. Describe your meal instead."
    code == 429 -> "Too many requests just now — try again in a moment."
    code == 404 -> POLICY_DENIED_MESSAGE
    code == 503 -> PHOTO_UNAVAILABLE
    else -> "Couldn't estimate that — please try again."
}

// TWIN: web FoodEstimateDialog ↔ iOS Screens/FoodEstimateDialog.swift (same copy).
internal const val PHOTO_UPLOADER_CONSENT_REQUIRED =
    "The person who added this photo hasn't agreed to send photos to the AI service. They can turn it on in their own settings, or describe the meal instead."

private const val PHOTO_UNAVAILABLE =
    "Photo estimation isn't available here. Describe your meal instead."

@Composable
private fun EstNumberField(label: String, value: String, enabled: Boolean = true, onChange: (String) -> Unit) {
    DecimalField(value = value, label = label, enabled = enabled, error = nutritionNumberError(value),
        onChange = { raw, _ -> onChange(raw) })
}
