package com.dossiermd.ui

// Twins: web/src/lib/deviceIdentity.ts ↔ ios/DossierMD/UI/DeviceIdentity.swift.
// Exact copy vectors: deviceIdentity.test.ts ↔ DeviceIdentityTest.kt ↔ DeviceIdentityTests.swift.
fun deviceIpLine(ip: String?, source: String?): String {
    if (ip.isNullOrEmpty()) return "IP unavailable"
    return when (source) {
        "tailnet" -> "Tailnet IP $ip"
        "direct", "caddy", "app_platform" -> "IP $ip"
        else -> "IP unavailable"
    }
}

fun deviceReference(id: String): String = id.replace("-", "").lowercase().takeLast(8)

fun deviceSoftwareLine(os: String?, browser: String?): String {
    if (!os.isNullOrEmpty() && !browser.isNullOrEmpty()) return "$browser on $os"
    return browser?.takeIf { it.isNotEmpty() } ?: os?.takeIf { it.isNotEmpty() } ?: "OS/browser unavailable"
}

// Only successfully loaded active rows participate; labels are exact user-controlled hints.
fun deviceRowReference(device: com.dossiermd.data.DeviceOut, rows: List<com.dossiermd.data.DeviceOut>): String? {
    val peers = rows.filter { it.label == device.label }
    if (peers.size < 2) return null
    val reference = deviceReference(device.id)
    return if (peers.any { it.id != device.id && deviceReference(it.id) == reference }) device.id.lowercase() else reference
}
