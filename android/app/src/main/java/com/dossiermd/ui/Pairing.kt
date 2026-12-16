package com.dossiermd.ui

// Twins: web/src/lib/pairing.ts ↔ iOS Screens/Pairing.swift ↔ app/services/connection_codes.py.
// Conformance: tests/fixtures/connection_codes_v1.json. A code authorizes requesting only.
private const val PAIR_PREFIX = "dossiermd:connect:v1:"
val CONNECTION_COPY = mapOf(
    "create" to "Create code",
    "share" to "Share this code with a relative. It lets them request a connection. You still choose whether to accept.",
    "revisit" to "Create a new code to share. Earlier codes will stop working.",
    "replace" to "Replace code",
    "replaceEffect" to "Replacing this code stops the earlier code working immediately. Existing connections and requests stay in place.",
    "stop" to "Stop sharing this code",
    "stopEffect" to "This code will stop working immediately. Existing connections and requests stay in place.",
    "expires" to "Expires {date/time}",
    "invalid" to "That connection code is invalid or has expired. Ask your relative for a new one.",
    "upgrade" to "Update DossierMD, then ask your relative for a new connection code. Family IDs can no longer be used to request a connection.",
    "scanAlternative" to "You can also type or paste the connection code.",
    "unknownMint" to "The code may have been created, but could not be shown. Create a new code to share; the earlier code will stop working.",
)

fun pairingQrValue(code: String): String = PAIR_PREFIX + code

fun parsePairingCode(raw: String): String? {
    if (raw.length > 256 || raw.any { it.code > 127 }) return null
    val input = raw.trim(' ')
    val body = input.removePrefix(PAIR_PREFIX).mapNotNull { c ->
        when (val upper = if (c in 'a'..'z') c.uppercaseChar() else c) {
            '-', ' ' -> null
            'O' -> '0'
            'I', 'L' -> '1'
            else -> upper
        }
    }.joinToString("")
    if (!Regex("DC1[0123456789ABCDEFGHJKMNPQRSTVWXYZ]{20}").matches(body)) return null
    return "DC1-" + body.drop(3).chunked(4).joinToString("-")
}
