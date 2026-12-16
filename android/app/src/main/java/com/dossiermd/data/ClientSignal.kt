// Client version + capability signal and the minimum-version floor (ADR-0062).
// TWIN: app/services/client_signal.py ↔ web/src/lib/clientSignal.ts ↔ Android data/ClientSignal.kt
// ↔ iOS Data/ClientSignal.swift. Same rules, pinned by tests/fixtures/client_signal_v1.json
// (ClientSignalTest.kt). Pure: no Android imports.
//
// Every request to DossierMD carries three headers that are the same for every user of one build
// and hold no user, device or account data. The floor is a compatibility tool, not a security
// control.
package com.dossiermd.data

import com.google.gson.JsonParser

const val CLIENT_KIND = "android"
val CLIENT_KINDS = listOf("web", "android", "ios")
val CLIENT_CAPABILITIES = listOf("upgrade_required", "vault_key_epoch")

const val CLIENT_KIND_HEADER = "X-Client"
const val CLIENT_VERSION_HEADER = "X-Client-Version"
const val CLIENT_CAPABILITIES_HEADER = "X-Client-Capabilities"

const val UPGRADE_STATUS = 426
const val UPGRADE_CODE = "client_upgrade_required"
const val CLIENT_POLICY_PATH = "/client-policy"

/** DossierMD's 428 when a grant carried a family key at another epoch than the server holds. */
const val VAULT_KEY_EPOCH_STATUS = 428
const val VAULT_KEY_EPOCH_CODE = "vault_key_epoch_mismatch"

const val VERSION_MAX_CHARS = 32
const val VERSION_MAX_PARTS = 4
const val VERSION_PART_MAX_DIGITS = 6
const val CAPABILITY_MAX_CHARS = 32
const val CAPABILITIES_MAX_COUNT = 32
const val CAPABILITIES_HEADER_MAX_CHARS = 512

const val UPDATE_REQUIRED_TITLE = "Update required"
const val UPDATE_REQUIRED_BODY_ANDROID =
    "This version of DossierMD is no longer supported. Update the app from Google Play to continue."
const val UPDATE_REQUIRED_KEPT_NOTE =
    "Nothing saved on this device was removed. You stay signed in, and entries waiting to be sent are kept."
const val UPDATE_REQUIRED_OPEN_STORE_ANDROID = "Open Google Play"
const val UPDATE_REQUIRED_CHECK_AGAIN = "Check again"
const val UPDATE_REQUIRED_STILL = "This version is still not supported."
const val UPDATE_REQUIRED_CHECK_FAILED = "Couldn't check. Try again when you're connected."
const val UPDATE_REQUIRED_VIEW_OFFLINE = "View offline copy"
const val UPDATE_REQUIRED_OFFLINE_BANNER =
    "Update required. You're viewing the copy saved on this device. Nothing is sent until you update."
const val UPDATE_REQUIRED_OFFLINE_BACK = "Update"
const val SERVER_NEEDS_NEWER_APP = "This server needs a newer version of DossierMD."
const val VAULT_KEYS_CHANGED = "This family's keys changed and this device could not get the new ones. Try again."

/** ASCII space and tab only. Kotlin's `trim()` also strips Unicode whitespace. */
private fun trimAsciiBlank(text: String): String = text.trim { it == ' ' || it == '\t' }

/** `"v1.4.2-rc1"` → `[1, 4, 2, 0]`; null when it cannot be read. */
fun parseClientVersion(raw: String?): List<Int>? {
    var text = trimAsciiBlank(raw ?: return null)
    if (text.isEmpty() || text.length > VERSION_MAX_CHARS) return null
    if (text[0] == 'v' || text[0] == 'V') text = text.substring(1)
    for (mark in "-+") {
        val cut = text.indexOf(mark)
        if (cut != -1) text = text.substring(0, cut)
    }
    val parts = text.split(".")
    if (parts.size > VERSION_MAX_PARTS) return null
    // ASCII digits only: `Char.isDigit` accepts Arabic-Indic digits. Six digits fit an Int.
    if (!parts.all { p -> p.length in 1..VERSION_PART_MAX_DIGITS && p.all { it in '0'..'9' } }) return null
    return parts.map { it.toInt() } + List(VERSION_MAX_PARTS - parts.size) { 0 }
}

fun compareClientVersions(a: List<Int>, b: List<Int>): Int {
    for (i in 0 until VERSION_MAX_PARTS) {
        val diff = a[i].compareTo(b[i])
        if (diff != 0) return if (diff < 0) -1 else 1
    }
    return 0
}

/** Comma-separated lowercase tokens, in order, deduplicated; anything else is dropped. */
fun parseClientCapabilities(raw: String?): List<String> {
    if (raw == null || raw.length > CAPABILITIES_HEADER_MAX_CHARS) return emptyList()
    val seen = mutableListOf<String>()
    for (piece in raw.split(",")) {
        val token = trimAsciiBlank(piece)
        val valid = token.length in 1..CAPABILITY_MAX_CHARS &&
            token.all { it in 'a'..'z' || it in '0'..'9' || it == '_' }
        if (valid && token !in seen) {
            seen += token
            if (seen.size == CAPABILITIES_MAX_COUNT) break
        }
    }
    return seen
}

/** The three headers every request to DossierMD carries. Build constants only. */
fun clientSignalHeaders(version: String): Map<String, String> = mapOf(
    CLIENT_KIND_HEADER to CLIENT_KIND,
    CLIENT_VERSION_HEADER to version,
    CLIENT_CAPABILITIES_HEADER to CLIENT_CAPABILITIES.joinToString(","),
)

/** Lenient: an unknown kind, an unreadable version, or no readable floor never refuses. */
fun clientBelowFloor(kind: String, version: String?, minimumVersions: Map<String, Any?>?): Boolean {
    if (kind !in CLIENT_KINDS) return false
    val own = parseClientVersion(version) ?: return false
    val floor = parseClientVersion(minimumVersions?.get(kind) as? String) ?: return false
    return compareClientVersions(own, floor) < 0
}

/** True ONLY for DossierMD's own 426 whose `detail` is an object with the upgrade code. */
fun isClientUpgradeRequired(status: Int, body: String?): Boolean =
    status == UPGRADE_STATUS && detailCode(body) == UPGRADE_CODE

/** The `detail.code` of a JSON error body whose `detail` is an object, else null. */
private fun detailCode(body: String?): String? = runCatching {
    val detail = JsonParser.parseString(body ?: return null).takeIf { it.isJsonObject }?.asJsonObject?.get("detail")
    val code = detail?.takeIf { it.isJsonObject }?.asJsonObject?.get("code")
    code?.takeIf { it.isJsonPrimitive && it.asJsonPrimitive.isString }?.asString
}.getOrNull()

/** True ONLY for DossierMD's own 428 whose `detail` is an object with the key-epoch code. */
fun isVaultKeyEpochMismatch(status: Int, body: String?): Boolean =
    status == VAULT_KEY_EPOCH_STATUS && detailCode(body) == VAULT_KEY_EPOCH_CODE

enum class TnoMode(val wire: String) { COMPAT("compat"), ENFORCE("enforce"), UPDATE_REQUIRED("update_required") }

/** Anything but the exact strings "compat" / "enforce" is a mode this build does not know. */
fun tnoModeOf(value: Any?): TnoMode = when (value) {
    "compat" -> TnoMode.COMPAT
    "enforce" -> TnoMode.ENFORCE
    else -> TnoMode.UPDATE_REQUIRED
}
